# SPDX-FileCopyrightText: 2026 The Linux Foundation
#
# SPDX-License-Identifier: Apache-2.0

"""Extract LF AWS list-price spend directly from the FOCUS 1.0 Cost/Usage
Parquet export landing in an S3 bucket the org has read access to (bucket
name supplied via the FOCUS_BUCKET env var -- not hardcoded here since this
repo is public).

FOCUS's `ListCost` column is AWS's own computation of usage x public
on-demand list price, per line item. Reading it directly needs no
region-prefix table, no OS/license-model mapping, no per-service-code
guessing, and it prices every usage type AWS billed, including the long tail
(EBS, data transfer, CloudWatch, ...) that a hand-built Cost Explorer +
Pricing API reconstruction could only partially cover (that earlier approach
was tried first and is preserved in git history, not in this repo's tree).

Verified against the real July 2026 sheet during development: SUM(ListCost)
WHERE ChargeCategory = 'Usage' matched the sheet's "LF Spend from Ternary"
figure to the cent. ChargeCategory = 'Credit' nets to almost exactly the
same amount negated (the two AWS Open Source Promotional Credits) -- excluded
here since ListCost is list price, not post-credit cost, and the sheet's own
totals are built from the positive Usage lines only.

Runtime queries the same ChargeCategory = 'Usage' population as Financials,
just SUM(ConsumedQuantity) instead of SUM(ListCost) -- this matches the real
"LF Raw Ternary Import" tab, which includes non-instance usage (Lambda, API
Gateway, NAT, EBS, ...) under Measure = "Consumed Quantity" too. The sheet's
own Runner/Instance-Family lookup table -- not this extractor -- is what
filters those out of the Architecture pivot. The two CSVs still end up with
different row counts since each drops rows where its own measure is zero
(e.g. free-tier lines: ListCost = 0 but ConsumedQuantity > 0) -- that's a
per-measure filter, not a difference in row population.

Only covers months this FOCUS export exists for. Older months (e.g. 2026-03)
have no Parquet data here.

More than one AWS account: each PointFive FOCUS export is a *member-account*
export -- it only contains that account's own line items (one SubAccountId),
and its Credit lines only net that account's own usage. Credits a linked
account consumes from a shared pool show up in *that* account's export, not
in the sharing account's. So extra accounts need their own export bucket
(FOCUS_EXTRA_BUCKETS, comma-separated, optional) and are folded into the same
LF totals. Each extra bucket is read with its own AWS profile
(FOCUS_EXTRA_PROFILES, matched to FOCUS_EXTRA_BUCKETS by position), since the
read-only role is granted in each account rather than cross-account, and its
export folder is discovered rather than assumed: PointFive names it per
export (PointFive-FOCUS-<id>), unlike the primary bucket's FOCUS_PREFIX. Overlap is checked on every run rather than assumed: if two
buckets ever share a SubAccountId (e.g. one is later switched to a payer-wide
export), the extractor refuses to continue instead of double counting.
"""

import csv
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import duckdb

FOCUS_PREFIX = os.environ.get(
    "FOCUS_PREFIX", "pointfive-focus-export/PointFive-FOCUS-Export/data"
)
FOCUS_EXPORT_ROOT = "pointfive-focus-export/"


def _run_aws(cmd):
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd)}\n{result.stderr}")
    return result.stdout


def discover_focus_prefix(profile, bucket):
    """Find an extra bucket's FOCUS data prefix. PointFive names the export
    folder per export (`PointFive-FOCUS-<id>/`), so it differs between
    buckets. Lists the folders directly under pointfive-focus-export/ and
    requires exactly one PointFive-FOCUS-* folder -- none means the export
    isn't set up, several means it's ambiguous which one to read; both fail
    rather than guess."""
    out = _run_aws([
        "aws", "--profile", profile, "s3api", "list-objects-v2",
        "--bucket", bucket, "--prefix", FOCUS_EXPORT_ROOT, "--delimiter", "/",
        "--query", "CommonPrefixes[].Prefix", "--output", "json",
    ])
    folders = [
        f for f in (json.loads(out or "null") or [])
        if f.startswith(FOCUS_EXPORT_ROOT + "PointFive-FOCUS-")
    ]
    if len(folders) != 1:
        raise RuntimeError(
            f"Expected exactly one PointFive-FOCUS-* folder under "
            f"{FOCUS_EXPORT_ROOT} in an extra FOCUS bucket, found {len(folders)}."
        )
    return folders[0] + "data"


def download_focus_parquet(profile, bucket, year_month, dest_dir, required=True, prefix=None):
    """Sync one billing_period's Parquet files from a read-only FOCUS
    export bucket. Idempotent -- `aws s3 cp --recursive` only re-downloads
    changed/missing files.

    A failed `aws` call (e.g. AccessDenied) always raises, for every bucket --
    silently skipping an unreadable bucket would under-report. An empty
    prefix raises for the primary bucket (`required=True`), but for an extra
    bucket it only warns and returns False: an extra account (e.g. a POC
    sandbox) legitimately has no export for months before it existed.

    `prefix` defaults to FOCUS_PREFIX (the primary bucket's layout).

    Returns True if Parquet files are present in dest_dir."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    s3_prefix = f"s3://{bucket}/{prefix or FOCUS_PREFIX}/billing_period={year_month}/"
    _run_aws(["aws", "--profile", profile, "s3", "cp", s3_prefix, str(dest_dir), "--recursive"])
    if not list(dest_dir.glob("*.parquet")):
        if required:
            raise RuntimeError(
                f"No Parquet files found under {s3_prefix} -- FOCUS export may "
                "not exist for this month yet."
            )
        print(
            f"warning: an extra FOCUS bucket has no Parquet files for "
            f"{year_month} -- counted as zero for that account.",
            file=sys.stderr,
        )
        return False
    return True


def extra_bucket_dir(focus_dir, bucket):
    """Per-bucket subdirectory for an extra bucket's download. Keyed by a
    short hash so the directory name is stable across runs (reordering
    FOCUS_EXTRA_BUCKETS can't mix two buckets' files up) without writing the
    bucket name itself to disk. The primary bucket keeps downloading straight
    into focus_raw/ so already-cached months stay valid."""
    digest = hashlib.sha256(bucket.encode()).hexdigest()[:12]
    return focus_dir / f"extra-{digest}"


def parse_extra_buckets(value):
    return [b.strip() for b in (value or "").split(",") if b.strip()]


def pair_extra_profiles(extra_buckets, profiles_value, default_profile):
    """AWS profile per extra bucket, from FOCUS_EXTRA_PROFILES (comma list,
    same order as FOCUS_EXTRA_BUCKETS). Profile names are per-user (see
    README), so they come from the environment, never from shared config.
    Unset/empty means every extra bucket uses the primary profile. A count
    mismatch fails rather than pairing a bucket with the wrong account."""
    profiles = parse_extra_buckets(profiles_value)
    if not profiles:
        return [default_profile] * len(extra_buckets)
    if len(profiles) != len(extra_buckets):
        raise RuntimeError(
            f"FOCUS_EXTRA_PROFILES has {len(profiles)} entries but "
            f"FOCUS_EXTRA_BUCKETS has {len(extra_buckets)} -- they're paired "
            "by position, so the counts must match."
        )
    return profiles


def _as_list(parquet_globs):
    return [parquet_globs] if isinstance(parquet_globs, str) else list(parquet_globs)


def compute_totals(parquet_globs):
    """Group FOCUS line items by ChargeDescription -- the same key Ternary's
    feed and the sheet's lookup table already use.

    Financials and Runtime are the SAME row population (all ChargeCategory =
    'Usage' lines, any ResourceType) -- confirmed against the real July 2026
    "LF Raw Ternary Import" tab, which lists Lambda invocations, API Gateway
    requests, NAT bytes, EBS IOPS, etc. alongside EC2 instance-hours under
    Measure = "Consumed Quantity", not just instance-hours. (An earlier
    version of this function restricted Runtime to ResourceType = 'instance',
    which silently dropped all of that -- wrong; the sheet's own
    Runner/Instance-Family lookup table is what filters non-instance rows out
    of the Architecture pivot, not the raw import.)

    Financials: SUM(ListCost). Runtime: SUM(ConsumedQuantity).

    `parquet_globs` is one glob or a list of them (one per bucket). Each is
    a non-recursive glob on purpose: the primary bucket's files sit directly
    in focus_raw/ and extra buckets in subdirectories, so a recursive glob
    over focus_raw/ would read nothing twice today but would silently double
    count if the layouts ever overlapped.

    Returns (fin_totals, run_totals) dicts of description -> total.
    """
    con = duckdb.connect()
    rows = con.execute(
        """
        SELECT ChargeDescription, SUM(ListCost), SUM(ConsumedQuantity)
        FROM read_parquet(?)
        WHERE ChargeCategory = 'Usage'
        GROUP BY ChargeDescription
        """,
        [_as_list(parquet_globs)],
    ).fetchall()
    fin_totals = {desc: cost for desc, cost, qty in rows if cost}
    run_totals = {desc: qty for desc, cost, qty in rows if qty}
    return fin_totals, run_totals


def check_no_account_overlap(parquet_globs):
    """Raise if any SubAccountId appears in more than one bucket's export.

    Each bucket is expected to be a member-account export covering a
    disjoint set of accounts. If that ever stops being true (e.g. a bucket is
    reconfigured as a payer-wide export that also includes another
    configured account), summing the buckets would double count. Rows with
    no SubAccountId (unattributed charges) aren't evidence of overlap and are
    ignored here."""
    con = duckdb.connect()
    seen = {}
    for index, glob in enumerate(_as_list(parquet_globs)):
        accounts = {
            row[0]
            for row in con.execute(
                "SELECT DISTINCT SubAccountId FROM read_parquet(?) "
                "WHERE SubAccountId IS NOT NULL",
                [glob],
            ).fetchall()
        }
        for account in accounts:
            if account in seen:
                raise RuntimeError(
                    f"SubAccountId appears in FOCUS sources #{seen[account]} and "
                    f"#{index} -- refusing to sum overlapping exports (would "
                    "double count). Check whether one bucket is a payer-wide "
                    "export."
                )
            seen[account] = index


def compute_account_totals(parquet_globs):
    """Per-account subtotals of the same Usage population compute_totals()
    sums, keyed by SubAccountName. Keyed by name rather than account ID on
    purpose: the rendered report is published, and the name is enough to
    tell the accounts apart. Rows with no name are grouped as
    "(unnamed account)".

    Returns {name: {"financials": total, "runtime": total}}; the values sum to
    the same grand totals as compute_totals()."""
    con = duckdb.connect()
    rows = con.execute(
        """
        SELECT COALESCE(SubAccountName, '(unnamed account)'),
               SUM(ListCost), SUM(ConsumedQuantity)
        FROM read_parquet(?)
        WHERE ChargeCategory = 'Usage'
        GROUP BY 1
        """,
        [_as_list(parquet_globs)],
    ).fetchall()
    return {
        name: {"financials": float(cost or 0), "runtime": float(qty or 0)}
        for name, cost, qty in rows
    }


def write_csv(path, totals, measure, period):
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["Charge Description", "Measure", period, "Totals"])
        for description, total in sorted(totals.items(), key=lambda kv: -kv[1]):
            amount = f"{total:.4f}"
            w.writerow([description, measure, amount, amount])


def main():
    if len(sys.argv) != 3:
        print("usage: python -m ci_reports.focus_extract <AWS_PROFILE> <YYYY-MM>", file=sys.stderr)
        sys.exit(1)
    profile, year_month = sys.argv[1], sys.argv[2]
    period = f"{year_month.split('-')[1]}/{year_month.split('-')[0]}"

    bucket = os.environ["FOCUS_BUCKET"]
    extra_buckets = parse_extra_buckets(os.environ.get("FOCUS_EXTRA_BUCKETS"))
    extra_profiles = pair_extra_profiles(
        extra_buckets, os.environ.get("FOCUS_EXTRA_PROFILES"), profile
    )

    out_dir = Path(__file__).resolve().parent.parent / "data" / year_month
    focus_dir = out_dir / "focus_raw"
    download_focus_parquet(profile, bucket, year_month, focus_dir)
    parquet_globs = [str(focus_dir / "*.parquet")]
    for extra, extra_profile in zip(extra_buckets, extra_profiles):
        extra_dir = extra_bucket_dir(focus_dir, extra)
        try:
            extra_prefix = discover_focus_prefix(extra_profile, extra)
            found = download_focus_parquet(
                extra_profile, extra, year_month, extra_dir, required=False, prefix=extra_prefix
            )
        except RuntimeError as e:
            if extra_profile == profile:
                # Access is granted per account, so the primary account's
                # profile normally can't read another account's bucket.
                raise RuntimeError(
                    f"{e}\nAn extra FOCUS bucket was read with the primary "
                    "AWS_PROFILE. Set FOCUS_EXTRA_PROFILES to your profile(s) "
                    "for the extra account(s) -- see README."
                ) from e
            raise
        if found:
            parquet_globs.append(str(extra_dir / "*.parquet"))

    check_no_account_overlap(parquet_globs)
    fin_totals, run_totals = compute_totals(parquet_globs)
    by_account = compute_account_totals(parquet_globs)

    write_csv(out_dir / "financials.csv", fin_totals, "Billed Cost", period)
    write_csv(out_dir / "runtime.csv", run_totals, "Consumed Quantity", period)

    # Everything under data/ is gitignored, including this snapshot -- it
    # just lets the CSVs be regenerated locally without re-downloading the
    # raw Parquet if the export bucket's retention ages it out first.
    with open(out_dir / "focus_totals.json", "w") as f:
        json.dump(
            {
                "financials": fin_totals,
                "runtime": run_totals,
                "x_ByAccount": by_account,
                "x_Provenance": "focus_export",
            },
            f,
            indent=2,
        )

    fin_total = sum(fin_totals.values())
    run_total = sum(run_totals.values())
    print(
        f"{year_month}: Financials total=${fin_total:,.2f}  "
        f"Runtime total={run_total:,.2f} (mixed units: instance-hours, "
        f"GB, requests, ... -- matches the raw-import column, not a "
        f"single unit) (FOCUS)"
    )
    if len(by_account) > 1:
        for name, sub in sorted(by_account.items()):
            print(f"  {name}: Financials=${sub['financials']:,.2f}")


if __name__ == "__main__":
    main()
