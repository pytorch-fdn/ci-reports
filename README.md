<!--
SPDX-FileCopyrightText: 2026 The Linux Foundation

SPDX-License-Identifier: Apache-2.0
-->

# ci-reports

Replaces the Ternary feed for the LF-AWS portion of the PyTorch Foundation
Monthly CI Reports (Financials and Runtime workbooks) with data pulled
directly from AWS. See the repo's issue tracker for open follow-ups.

## What this produces, and what it does not

These numbers are the **pre-credit billed cost of CI usage** — what the
resources actually cost, before any account-level credit is applied. This
was a deliberate decision, not an oversight:

- On this AWS account (a linked member account under LF Strategic), for the
  one month checked (2026-07), FOCUS's `ListCost`,
  `BilledCost`, `EffectiveCost`, and `ContractedCost` are identical for
  every `Usage` line item — consistent with an on-demand-only account with
  no negotiated/contracted discount, though the export tooling could in
  principle be duplicating one column into the others rather than this
  being a general guarantee. Don't assume it holds for other accounts or
  months without checking.
- A separate `ChargeCategory = 'Credit'` line (AWS Open Source Promotional
  Credits) sums to almost exactly the negative of the Usage total, so the
  account's *net* invoiced amount is ~$0 — this is why every Cost Explorer
  cost metric (`UnblendedCost`, `BlendedCost`, `AmortizedCost`, `Net*`)
  returns ~$0 too. The credit is what LF pays out of pocket (nothing); the
  Usage total is what the CI infrastructure actually cost.
- `usage_hours x on-demand list price` reproduces the Ternary-era sheet
  numbers exactly (to the cent, verified during development), so Ternary
  itself was reporting this same pre-credit figure, not the post-credit net.
- Reproducing the same metric keeps the new numbers continuous with every
  previously published month rather than creating a discontinuity.

## How it works

### `ci_reports/focus_extract.py`

An AWS FOCUS 1.0 (FinOps Open Cost and Usage Spec) Parquet export already
lands in an S3 bucket the org has read access to (bucket name kept out of
this public repo — see `FOCUS_BUCKET` in Running below), partitioned by
`billing_period=YYYY-MM`. FOCUS's `ListCost` column is AWS's
own precomputed usage × public-on-demand-list-price per line item, so reading
it directly needs no region-prefix table, no OS/license-model mapping, and no
per-service-code guessing, and it prices every usage type AWS billed (the
long tail: EBS, data transfer, CloudWatch, Lambda, ... included).

1. `aws s3 cp --recursive` the month's Parquet files locally (idempotent).
2. Query with `duckdb` (`read_parquet()`), grouped by `ChargeDescription`:
   - Financials: `SUM(ListCost) WHERE ChargeCategory = 'Usage'`
   - Runtime: `SUM(ConsumedQuantity) WHERE ChargeCategory = 'Usage'` — the
     **same underlying query** as Financials (all Usage lines, any
     `ResourceType`), confirmed against the real "LF Raw Ternary Import" tab,
     which lists Lambda/API-Gateway/NAT/EBS quantities alongside EC2
     instance-hours under `Consumed Quantity` too. The sheet's own
     Runner/Instance-Family lookup table — not this extractor — is what
     filters non-instance rows out of the Architecture pivot. The two CSVs
     end up with different row counts because each output drops rows whose
     own measure is zero (e.g. free-tier lines have `ListCost = 0` but
     nonzero `ConsumedQuantity`), not because the row population differs.
   - `ChargeCategory = 'Credit'` rows (the two AWS Open Source Promotional
     Credits) are excluded — `ListCost` is list price, not post-credit cost,
     and the sheet's own totals are built from the positive Usage lines only.
3. Emit the same two-column shape Ternary always supplied, and also write a
   small `data/<month>/focus_totals.json` snapshot (grouped totals only, not
   the raw Parquet) so the CSVs stay reproducible if the bucket's retention
   ever ages the raw files out.

Requires `duckdb` (+ its `pytz` dependency), managed via
[`uv`](https://docs.astral.sh/uv/) (see Running below) — not system Python,
which is externally managed (PEP 668). Everything under
`data/` (raw Parquet, snapshots, and CSVs alike) is gitignored — nothing in
`data/` is committed; see "Running" below for what to keep locally.

Verified against the real July 2026 sheets during development: Financials
matched every charge-description line exactly to the cent
(`SUM(ListCost)` = the sheet's "LF Spend from Ternary" total); Runtime
matched essentially every raw-import line (a couple of differences turned out
to be markdown-escaping artifacts in the manual comparison, not real gaps).
Note the Runtime sum is **not a dollar figure** — `ConsumedQuantity` mixes
instance-hours, GB, requests, etc. in one column (the sheet's raw import does
the same), so it's a same-units-only sanity check, not a spendable total; a
sub-cent-equivalent gap across that many mixed-unit rows is rounding noise,
not a real discrepancy. (Actual dollar/hour figures are deliberately not
reproduced in this public repo.)

The extractor emits the same two-column shape Ternary always supplied:
`Charge Description | Measure | MM/YYYY | Totals`. The sheets' existing
pivots and the hand-maintained Runner/Instance-Family/Vendor/Model/
Architecture lookup table need no changes.

## Coverage

Complete for any month the FOCUS export covers (2026-07 onward) — every
usage type AWS billed is priced, verified line-by-line against the real July
2026 sheets (see above). No `unpriced.json` equivalent needed; nothing is
dropped.

Older months (before 2026-07, e.g. 2026-03) have no FOCUS Parquet data and
are out of scope for this extractor.

Known pre-existing quirk in the source sheets (inherited from Ternary, not
introduced here — confirmed intentional, not a bug, while validating the
FOCUS Runtime path): the Runtime workbook's raw import mixes Lambda
provisioned-concurrency GB-seconds, API Gateway requests, NAT bytes, EBS
IOPS, etc. into the same `Consumed Quantity` column as EC2 instance-hours.
The sheet's own Runner/Instance-Family lookup table filters these out of the
Architecture pivot; both extractors now reproduce this same raw-import row
population rather than pre-filtering it.

Known quirk: `c6a.large` usage falls outside the sheet's `x86_64 (AMD)`
architecture bucket per its existing lookup table. This is not a defect in
either extractor — they emit the raw two-column feed and leave all
classification to the sheet's existing lookup table, so `c6a.large` is
classified exactly as it always was.

## Running

```
uv sync
FOCUS_BUCKET=$(op read "op://Engineering/ci-reports-config/FOCUS_BUCKET" \
  --account pytorch.1password.com) \
  uv run python -m ci_reports.focus_extract "$AWS_PROFILE" 2026-07
```

`uv sync` installs `duckdb`/`pytz` into `.venv/` from `pyproject.toml`/`uv.lock`
— run it once, and again after either file changes.

`AWS_PROFILE` above should target the **`ci-reports-read-only`** permission
set on the PyTorch AWS account — a dedicated role scoped to just
`s3:ListBucket`/`s3:GetObject` on the FOCUS export bucket, nothing else. This
org uses AWS SSO, not long-lived IAM credentials. Set one up with
[`aws-sso-cli`](https://github.com/synfinatic/aws-sso-cli); with its default
profile naming (`<AccountName>:<RoleName>`) this looks like
`PyTorchFoundation:ci-reports-read-only`, though the account-name half depends
on your own `aws-sso-cli` config — export `AWS_PROFILE` to whatever that
resolves to locally.

`FOCUS_BUCKET` is required and deliberately not committed anywhere in this
public repo. The real value is stored in the `pytorch.1password.com`
"Engineering" vault, item `ci-reports-config` (a general config item for this
repo — add more custom fields to it as this extractor grows rather than
creating new items) — requires the
[1Password CLI](https://developer.1password.com/docs/cli/) (`op`) signed in
to that account. Without `op`, ask whoever set up the FOCUS export for the
value and export it directly.

`FOCUS_EXTRA_BUCKETS` is optional: a comma-separated list of additional
PointFive FOCUS export buckets, one per extra LF AWS account (e.g. a sandbox
account that draws on the main account's shared credits). Each export only
covers its own account, so they're summed into the same LF totals, with a
per-account breakdown in `focus_totals.json` (`x_ByAccount`) and the report.
Store it in the same `ci-reports-config` item as a `FOCUS_EXTRA_BUCKETS`
field. See "More than one LF AWS account" in `specs/monthly-ci-report.md`.

Each extra bucket is read with the `ci-reports-read-only` role **in that
bucket's own account**. Set `FOCUS_EXTRA_PROFILES` to your local profile
names for those accounts, comma-separated, in the same order as
`FOCUS_EXTRA_BUCKETS`. Like `AWS_PROFILE`, this is per-user, so it isn't in
1Password. If unset, every extra bucket uses `AWS_PROFILE`. With
`aws-sso-cli`, run `aws-sso setup profiles` after a new account assignment so
the profile exists in `~/.aws/config`. For example:

```
FOCUS_EXTRA_PROFILES="<WindowsPoCAccountName>:ci-reports-read-only" \
  make focus YEAR_MONTH=2026-11
```

The export folder inside each extra bucket (`PointFive-FOCUS-<id>`) is found
automatically; `FOCUS_PREFIX` only applies to the primary bucket.

Note that the account's blanket `AWSReadOnlyAccess` permission set does
**not** work for this — it denies `s3:GetObject` on the FOCUS bucket, which
is why `ci-reports-read-only` exists as a separate, narrowly scoped role
rather than reusing it.

Output lands in `data/<YYYY-MM>/` (gitignored — nothing under `data/` is
committed):

- `financials.csv`, `runtime.csv` — sheet-ready, Ternary-shaped output.
- `focus_totals.json` — grouped-totals snapshot. Not committed; regenerate by
  re-running the extractor. If the PointFive bucket's retention ever ages a
  past month's raw Parquet out before this snapshot is captured, that month
  cannot be regenerated — re-run promptly after each month closes.
- `focus_raw/` — the raw Parquet download (~230MB/month), re-downloadable
  from the bucket at any time. Extra buckets download into
  `focus_raw/extra-<hash>/` subdirectories (a short hash of the bucket name,
  so the name itself isn't written to disk).

## Running the full pipeline locally

Three steps, each writing into gitignored `data/<YYYY-MM>/` — nothing under
`data/` is ever committed. This produces a static `report.html` with no
Cloudflare/hosting component; hosting is a later, separate effort.

```
uv sync

# 1. LF (from the AWS FOCUS export)
FOCUS_BUCKET=$(op read "op://Engineering/ci-reports-config/FOCUS_BUCKET" \
  --account pytorch.1password.com) \
  uv run python -m ci_reports.focus_extract "$AWS_PROFILE" 2026-07

# 2. Meta / AMD / Intel-jobs slices (from ClickHouse)
CH_HOST=$(op read "op://Engineering/ci-reports-config/CH_HOST" \
  --account pytorch.1password.com) \
CH_USER=$(op read "op://Engineering/ci-reports-config/CH_USER" \
  --account pytorch.1password.com) \
CH_PASS=$(op read "op://Engineering/ci-reports-config/CH_PASS" \
  --account pytorch.1password.com) \
  uv run python -m ci_reports.clickhouse_extract 2026-07

# 3. CI Metrics slices (PRs, jobs, runtime by workflow; same CH_* vars as
#    step 2), then fold all extracted months into the CI Metrics snapshot
uv run python -m ci_reports.ci_metrics_extract 2026-07   # accepts several months
uv run python -m ci_reports.ci_metrics                   # --force to recompute

# 4. Render the combined static HTML report
uv run python -m ci_reports.render 2026-07
```

Step 3 feeds the **CI Metrics** tab (`make ci-metrics` / `make
ci-metrics-snapshot`); `make publish` builds the snapshots, re-renders every month's report (so the
monthly CI Metrics tab matches the snapshot), and copies
`data/ci_metrics_snapshot.json` next to the trend snapshot. Without it the tab says it isn't published yet.

`CH_HOST`, `CH_USER`, and `CH_PASS` are all required and deliberately not
committed anywhere in this public repo, same rule as `FOCUS_BUCKET` above.
Set `EXPORT_TZ` (e.g.
`America/Toronto`) only when deliberately reproducing a past manual HUD
export's timezone-dependent date math for comparison — leave it unset for
normal runs, which use UTC month boundaries.

Step 4 reads the outputs of steps 1 to 3 plus the committed lookup tables in
`ci_reports/mappings/` (vendor/architecture mapping and AMD GPU-label
multipliers). A runner type or instance family not covered by those tables
never blocks the report — its cost, when known, is bucketed under an
explicit "N/A" architecture row instead of a real one, and the gap is also
listed under the report's "Coverage gaps" section. Add a row to the
relevant `ci_reports/mappings/*.json` file and re-run to reclassify it,
rather than treating the N/A bucket itself as a bug in `render.py`. The one
case where cost is genuinely unknown, not just unclassified, is an AMD
runner type missing from the GPU label multiplier table — there's no
duration x multiplier to compute, so those rows are excluded from the AMD
total (which the report discloses) rather than counted as $0.

Output lands in `data/<YYYY-MM>/report.html`; open it directly in a browser.

## Tests

```
uv run python tests/test_focus_extract.py  # synthetic duckdb fixture
uv run python tests/test_amd_cost.py       # synthetic AMD multiplier fixture
uv run python tests/test_ci_metrics.py     # synthetic CI Metrics aggregation fixture
uv run python tests/test_lf_hosted_exclusion.py  # synthetic LF-hosted-runner exclusion fixture
```

(`pytest` is not currently a dependency; the test file also runs directly.)

## Linting

[`prek`](https://github.com/j178/prek) (a drop-in, dependency-free
`pre-commit` replacement) runs whitespace/line-ending checks and
[`aislop`](https://github.com/scanaislop/aislop) (a static scanner for
AI-generated code issues — dead code, swallowed errors, unsafe casts, etc.)
on every commit:

```
prek install   # one-time, installs the git hook
prek run --all-files   # run manually against everything
```

See `.pre-commit-config.yaml` for the hook list and `.editorconfig` for the
whitespace/line-ending rules editors should follow automatically.

## Deploying

`make publish` assembles the site into `data/site/` (see `ci_reports/publish.py`),
which is deployed with
[`wrangler`](https://developers.cloudflare.com/workers/wrangler/) to
Cloudflare Workers Static Assets, per `wrangler.jsonc` and
`specs/monthly-ci-report.md`'s "Hosting" section.

### GitHub Actions (normal path)

`.github/workflows/deploy.yml` builds and deploys the site from `main`. It
runs on every push to `main` that touches the site's code, and on demand
(**Run workflow** in the Actions tab). This repo has no report data, so the
workflow downloads the derived per-month files from a private Cloudflare R2
bucket. Before downloading, it installs Wrangler and its transitive
dependencies from `package-lock.json` with `npm ci` and skips npm lifecycle
scripts. It also installs Python dependencies as wheels from `uv.lock`
and fails if the lock is stale. Tests and the site build run from the
checkout without installing the project or resyncing dependencies.
The R2 sync uses the [checksum-pinned AWS CLI](#updating-the-aws-cli-pin).
After downloading, it runs `make publish STRICT=1` and `make deploy-site`, and
checks that an unauthenticated request still gets redirected to Cloudflare
Access.

Monthly flow, from a laptop with the extraction credentials:

```
make report YEAR_MONTH=2026-12        # focus + clickhouse + render
make ci-metrics YEAR_MONTH=2026-12
make upload-data DRYRUN=1             # review what would be copied
make upload-data
```

Then run the workflow by hand.

`make upload-data` first rebuilds both snapshots, so the new month is frozen
into them before it's uploaded. It then copies an allowlist of files:
- **What the build reads:** each month's `focus_totals.json` and
  `clickhouse/`, plus the two snapshot files.
- **Backup copies:** each month's `financials.csv` and `runtime.csv`, and
  `ternary/` (the pre-FOCUS sheet CSVs, which can't be recreated).

It never copies raw FOCUS exports (`focus_raw/`) or rendered HTML, and it
never deletes anything. R2 has no object versioning, so a deleted object
can't be recovered.
`make download-data` does the reverse, which is also a quick way to set up
`data/` on a new machine.

Both targets read `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_BUCKET`
and `CLOUDFLARE_ACCOUNT_ID` from the environment if they're set. Otherwise
they read them from [`pass`](https://www.passwordstore.org/) under
`PASS_PREFIX` (default `sysadmin/services/cloudflare/pytorch`). The entries
are `ci_reports_data_rw_access_key_id`,
`ci_reports_data_rw_secret_access_key`, `ci_reports_data_bucket` and
`account_id`. The R2 tokens are account-owned and limited to that one
bucket: a read/write token for uploads and a read-only one for the
workflow.

The workflow's secrets are environment secrets on the `production`
environment, which only `main` can use: `CLOUDFLARE_API_TOKEN`,
`CLOUDFLARE_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY` and
`R2_BUCKET`. The deploy token is an account-owned token with two policies:
- **Workers → Editor**, scoped to the `ci-reports` Worker only.
- **Zone → Workers Routes → Edit** on `pytorch.org`.

`wrangler deploy` needs the zone policy because it re-applies the custom
domain on every run, even when nothing changed. Re-applying also keeps
`workers_dev: false` and `preview_urls: false` in force. The token can't
change any other Worker. The workflow's logs are public, so keep anything
it prints free of figures.

`STRICT=1` makes `make publish` fail when a month would otherwise be
skipped with a warning: no `report.html`, a month the trend or CI metrics
snapshot can't compute, or a missing CI metrics snapshot. That way a
partial site is never deployed.

### Updating the AWS CLI pin

Update the `Install pinned AWS CLI for R2` step in
[`.github/workflows/deploy.yml`](.github/workflows/deploy.yml). No AWS or
Cloudflare credentials are needed to prepare the update.

1. Choose an exact AWS CLI v2 release. Follow
   [AWS's versioned install instructions](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-version.html)
   to import the AWS CLI Team signing key and confirm its full fingerprint.
2. In a scratch directory, download the versioned Linux x86-64 ZIP (the CI
   runner's platform) and its matching signature. Replace `<new-v2-version>`
   with the release number, without a `v` prefix:

   ```bash
   version='<new-v2-version>'
   archive="awscli-exe-linux-x86_64-${version}.zip"
   url="https://awscli.amazonaws.com/$archive"
   curl -fsSLo "$archive" "$url" &&
     curl -fsSLo "$archive.sig" "$url.sig" &&
     gpg --verify "$archive.sig" "$archive" &&
     sha256sum "$archive"
   ```

3. Use the SHA-256 of the ZIP only if GPG verifies the signature and the
   signing fingerprint matches the one AWS publishes. Commit the release
   number as `AWS_CLI_VERSION` and the digest as `AWS_CLI_SHA256` together.
   To check the update before merging, run only the install step on Linux
   x86-64, without credentials. It should verify the digest before
   unpacking and print the new release with `aws --version`.

### Manual deploy (fallback)

```
npm ci --include=dev --ignore-scripts --no-audit --no-fund
export CLOUDFLARE_ACCOUNT_ID=...
export CLOUDFLARE_API_TOKEN=...
make deploy        # publish + deploy-site
```

Use the Node.js version pinned in the workflow and install dependencies before
exporting deploy credentials. Use the same deploy token as CI (in `pass` at
`sysadmin/services/cloudflare/pytorch/ci_reports_deploy_token`). `make
deploy` doesn't read the token itself. It only checks that both variables
are set and fails with a clear message otherwise. CI and manual deploys use
the local Wrangler binary from the same lockfile. To update Wrangler, change
its exact version in `package.json` and commit the regenerated
`package-lock.json` with it.

The route is a custom domain only — `wrangler.jsonc` disables the
`*.workers.dev` URL and per-version preview URLs — and must sit behind a
Cloudflare Access application (Auth0 as the identity provider) *before*
the domain is attached, so the site is never reachable unauthenticated.
The Access policy and allowlist are maintained in the Cloudflare dashboard,
not in this repo (they're not app config; see "Access control" in the
spec).

To roll back a bad deploy, run `./node_modules/.bin/wrangler rollback` with the same
`CLOUDFLARE_ACCOUNT_ID`/`CLOUDFLARE_API_TOKEN` env vars set.

## A note on Drive

Any evaluation sheet published from this data to the Monthly CI Reports Drive
folder is prefixed `DRAFT -` and is never used to overwrite the existing
Financials/Runtime/Trend workbooks. This tooling only reads from AWS and
writes local files; it has no write access to the existing sheets.
