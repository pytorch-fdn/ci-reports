# SPDX-FileCopyrightText: 2026 The Linux Foundation
#
# SPDX-License-Identifier: Apache-2.0

"""Offline regression test for focus_extract.compute_totals().

No committed Parquet fixture (the real export is ~230MB/month) -- instead
duckdb writes a tiny synthetic Parquet file covering the risk surface: a
priced EC2 instance-hour row, a non-instance usage row (must still count,
unlike the old ResourceType='instance'-filtered version of this query), a
Credit row (must be excluded), and a row with a NULL ResourceType (observed
in the real export -- must not be dropped by the WHERE clause).

The multi-account tests below use two synthetic member-account exports
(made-up account IDs/names, never real ones) to check that extra buckets are
summed into the same totals, broken down per account, and that overlapping
exports are refused rather than double counted.
"""

import subprocess
import sys
import tempfile
from pathlib import Path

import duckdb

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ci_reports import focus_extract
from ci_reports.focus_extract import (
    check_no_account_overlap,
    compute_account_totals,
    compute_totals,
    discover_focus_prefix,
    download_focus_parquet,
    extra_bucket_dir,
    pair_extra_profiles,
    parse_extra_buckets,
)
from ci_reports.render import render_lf_account_breakdown


def build_fixture_parquet(path):
    con = duckdb.connect()
    con.execute(
        f"""
        COPY (
            SELECT * FROM (VALUES
                ('$14.6064 per On Demand Linux r7a.48xlarge Instance Hour', 'Usage', 'instance', 146.064, 10.0),
                ('$0.045 per GB Data Processed by NAT Gateways', 'Usage', 'bucket', 45.0, 1000.0),
                ('$0.005 per In-use public IPv4 address per hour', 'Usage', NULL, 5.0, 1000.0),
                ('AWS Open Source Promotional Credits, credit id: 123', 'Credit', 'instance', -196.064, 0.0)
            ) t(ChargeDescription, ChargeCategory, ResourceType, ListCost, ConsumedQuantity)
        ) TO '{path}' (FORMAT PARQUET)
        """
    )


def test_compute_totals_includes_non_instance_and_excludes_credits(tmp_path=None):
    path = Path("/tmp/focus_extract_test_fixture.parquet")
    build_fixture_parquet(path)
    try:
        fin_totals, run_totals = compute_totals(str(path))
        fin_totals = {k: float(v) for k, v in fin_totals.items()}
        run_totals = {k: float(v) for k, v in run_totals.items()}

        assert fin_totals["$14.6064 per On Demand Linux r7a.48xlarge Instance Hour"] == 146.064
        assert fin_totals["$0.045 per GB Data Processed by NAT Gateways"] == 45.0
        assert fin_totals["$0.005 per In-use public IPv4 address per hour"] == 5.0
        assert "AWS Open Source Promotional Credits, credit id: 123" not in fin_totals

        assert run_totals["$14.6064 per On Demand Linux r7a.48xlarge Instance Hour"] == 10.0
        assert run_totals["$0.045 per GB Data Processed by NAT Gateways"] == 1000.0
        assert run_totals["$0.005 per In-use public IPv4 address per hour"] == 1000.0
        assert "AWS Open Source Promotional Credits, credit id: 123" not in run_totals
    finally:
        path.unlink(missing_ok=True)


def build_account_parquet(path, account_id, account_name, rows):
    """rows: (ChargeDescription, ChargeCategory, ListCost, ConsumedQuantity)."""
    con = duckdb.connect()
    values = ", ".join(
        f"('{desc}', '{cat}', {cost}, {qty}, '{account_id}', '{account_name}')"
        for desc, cat, cost, qty in rows
    )
    con.execute(
        f"""
        COPY (
            SELECT * FROM (VALUES {values})
            t(ChargeDescription, ChargeCategory, ListCost, ConsumedQuantity,
              SubAccountId, SubAccountName)
        ) TO '{path}' (FORMAT PARQUET)
        """
    )


LINUX_HOUR = "$1.00 per On Demand Linux m7i.large Instance Hour"
WINDOWS_HOUR = "$2.00 per On Demand Windows m7i.large Instance Hour"


def _two_account_fixture(root):
    main_dir = root / "focus_raw"
    extra_dir = main_dir / "extra-test"
    extra_dir.mkdir(parents=True)
    build_account_parquet(
        main_dir / "a.parquet",
        "111111111111",
        "Main Account",
        [
            (LINUX_HOUR, "Usage", 100.0, 100.0),
            ("Shared credit, credit from account: 111111111111", "Credit", -100.0, 0.0),
        ],
    )
    build_account_parquet(
        extra_dir / "b.parquet",
        "222222222222",
        "Sandbox Account",
        [
            (LINUX_HOUR, "Usage", 5.0, 5.0),
            (WINDOWS_HOUR, "Usage", 40.0, 20.0),
            ("Shared credit, credit from account: 111111111111", "Credit", -45.0, 0.0),
        ],
    )
    return [str(main_dir / "*.parquet"), str(extra_dir / "*.parquet")]


def test_multiple_buckets_are_summed_and_broken_down_by_account():
    with tempfile.TemporaryDirectory() as tmp:
        globs = _two_account_fixture(Path(tmp))

        check_no_account_overlap(globs)  # disjoint accounts: must not raise

        fin_totals, run_totals = compute_totals(globs)
        assert float(fin_totals[LINUX_HOUR]) == 105.0
        assert float(fin_totals[WINDOWS_HOUR]) == 40.0
        assert float(run_totals[WINDOWS_HOUR]) == 20.0
        assert not any("credit" in d.lower() for d in fin_totals)

        # The main folder's non-recursive glob must not pick up the extra
        # bucket's subdirectory -- that would double count it.
        main_only, _ = compute_totals(globs[0])
        assert float(main_only[LINUX_HOUR]) == 100.0
        assert WINDOWS_HOUR not in main_only

        by_account = compute_account_totals(globs)
        assert by_account == {
            "Main Account": {"financials": 100.0, "runtime": 100.0},
            "Sandbox Account": {"financials": 45.0, "runtime": 25.0},
        }
        assert sum(a["financials"] for a in by_account.values()) == sum(
            float(v) for v in fin_totals.values()
        )


def test_overlapping_exports_are_refused():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for name in ("a", "b"):
            (root / name).mkdir()
            build_account_parquet(
                root / name / "x.parquet",
                "111111111111",
                "Main Account",
                [(LINUX_HOUR, "Usage", 1.0, 1.0)],
            )
        try:
            check_no_account_overlap([str(root / "a" / "*.parquet"), str(root / "b" / "*.parquet")])
        except RuntimeError as e:
            assert "111111111111" not in str(e), "error must not echo the account ID"
        else:
            raise AssertionError("overlapping SubAccountId was not refused")


def test_extra_bucket_dir_is_stable_and_hides_bucket_name():
    base = Path("/x/focus_raw")
    a = extra_bucket_dir(base, "example-bucket-one")
    assert a == extra_bucket_dir(base, "example-bucket-one")
    assert a != extra_bucket_dir(base, "example-bucket-two")
    assert a.parent == base
    assert "example" not in a.name


def test_parse_extra_buckets():
    assert parse_extra_buckets(None) == []
    assert parse_extra_buckets("") == []
    assert parse_extra_buckets(" b1 , ,b2,") == ["b1", "b2"]


def test_download_missing_vs_denied():
    """An extra bucket with no files for the month is skipped (warns, returns
    False); an aws failure (e.g. AccessDenied) raises for every bucket."""
    original_run = focus_extract.subprocess.run
    try:
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "extra"

            focus_extract.subprocess.run = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "", "")
            assert download_focus_parquet("p", "b", "2026-01", dest, required=False) is False
            try:
                download_focus_parquet("p", "b", "2026-01", dest, required=True)
            except RuntimeError:
                pass
            else:
                raise AssertionError("empty primary bucket must raise")

            focus_extract.subprocess.run = lambda cmd, **kw: subprocess.CompletedProcess(
                cmd, 1, "", "AccessDenied"
            )
            try:
                download_focus_parquet("p", "b", "2026-01", dest, required=False)
            except RuntimeError:
                pass
            else:
                raise AssertionError("an unreadable extra bucket must raise, not be skipped")
    finally:
        focus_extract.subprocess.run = original_run


def _stub_aws(stdout, returncode=0):
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, returncode, stdout, "AccessDenied" if returncode else "")

    focus_extract.subprocess.run = fake_run
    return calls


def test_discover_focus_prefix():
    """An extra bucket's export folder is per-export (PointFive-FOCUS-<id>),
    so it's discovered -- and exactly one match is required."""
    original_run = focus_extract.subprocess.run
    try:
        calls = _stub_aws(
            '["pointfive-focus-export/PointFive-CUR-x/", '
            '"pointfive-focus-export/PointFive-FOCUS-abc123/"]'
        )
        assert discover_focus_prefix("prof", "b") == "pointfive-focus-export/PointFive-FOCUS-abc123/data"
        assert calls[0][:3] == ["aws", "--profile", "prof"]

        for stdout in ("null", "[]", '["pointfive-focus-export/PointFive-CUR-x/"]',
                       '["pointfive-focus-export/PointFive-FOCUS-a/", "pointfive-focus-export/PointFive-FOCUS-b/"]'):
            _stub_aws(stdout)
            try:
                discover_focus_prefix("prof", "b")
            except RuntimeError:
                pass
            else:
                raise AssertionError(f"expected failure for {stdout}")

        _stub_aws("", returncode=1)
        try:
            discover_focus_prefix("prof", "b")
        except RuntimeError:
            pass
        else:
            raise AssertionError("an aws error must raise")
    finally:
        focus_extract.subprocess.run = original_run


def test_download_uses_given_prefix():
    original_run = focus_extract.subprocess.run
    try:
        with tempfile.TemporaryDirectory() as tmp:
            calls = _stub_aws("")
            download_focus_parquet("p", "b", "2026-01", Path(tmp), required=False, prefix="x/PointFive-FOCUS-1/data")
            assert "s3://b/x/PointFive-FOCUS-1/data/billing_period=2026-01/" in calls[0]
    finally:
        focus_extract.subprocess.run = original_run


def test_pair_extra_profiles():
    assert pair_extra_profiles([], None, "main") == []
    assert pair_extra_profiles(["b1", "b2"], None, "main") == ["main", "main"]
    assert pair_extra_profiles(["b1", "b2"], "", "main") == ["main", "main"]
    assert pair_extra_profiles(["b1", "b2"], "p1, p2", "main") == ["p1", "p2"]
    try:
        pair_extra_profiles(["b1", "b2"], "p1", "main")
    except RuntimeError:
        pass
    else:
        raise AssertionError("count mismatch must raise")


def test_account_breakdown_rendering():
    assert render_lf_account_breakdown({}, 0.0) == ""
    assert render_lf_account_breakdown({"Only": {"financials": 10.0, "runtime": 1.0}}, 10.0) == ""
    out = render_lf_account_breakdown(
        {
            "Main Account": {"financials": 75.0, "runtime": 1.0},
            "Sandbox <Account>": {"financials": 25.0, "runtime": 1.0},
        },
        100.0,
    )
    assert "Main Account" in out and "75.0%" in out and "25.0%" in out
    assert "Sandbox &lt;Account&gt;" in out
    assert out.index("Main Account") < out.index("Sandbox")


if __name__ == "__main__":
    test_compute_totals_includes_non_instance_and_excludes_credits()
    test_multiple_buckets_are_summed_and_broken_down_by_account()
    test_overlapping_exports_are_refused()
    test_extra_bucket_dir_is_stable_and_hides_bucket_name()
    test_parse_extra_buckets()
    test_download_missing_vs_denied()
    test_discover_focus_prefix()
    test_download_uses_given_prefix()
    test_pair_extra_profiles()
    test_account_breakdown_rendering()
    print("OK")
