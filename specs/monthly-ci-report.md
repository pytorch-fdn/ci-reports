# Spec: Automated PyTorch Foundation CI Cost Report

Status: **implemented — v1 pipeline (finalize job, static site, Trend
report) is built and running.** This file still records the design
decisions and their rationale, not just a plan; sections describe what was
built, updated in place as the system evolves rather than left to drift
from the code.

This is the single design/spec document for this project: what the system
does, why, and the decisions behind it. Rationale is folded in here rather
than kept in a separate design doc — the project is small enough that two
parallel documents would only drift apart. Verification narratives are
generalized and folded into the relevant section below (with real figures
stripped, per "Public-repo constraints"); open engineering asks and
upstream bugs stay in `TODO.md`. This file is committed and public — see
"Public-repo constraints" below before adding anything to it.

## Goal

Replace the hand-maintained "PyTorch Foundation" Google Sheets monthly CI
cost report with an automated pipeline, and give the community/stakeholders
a way to review it without a human manually running six exports and pasting
them into sheet tabs every month.

A second, previously separate spreadsheet — **"PyTorch Foundation - Trend"**
— also needs to be replicated by this tool; see "Trend report" below for
its scope and decided behavior.

## v1 scope: finalized past months only

The primary use case is full-month spend, not up-to-the-minute tracking.
**v1 covers only finalized, closed calendar months** — no month-to-date/live
data path. This simplifies both the pipeline (finalize-and-archive only, no
live query serving) and hosting (a static site over pre-computed snapshots,
no request-time compute against ClickHouse or FOCUS). Live MTD is a
possible **future addition**, not part of this spec's initial build — see
"Future addition: real-time MTD" under Hosting.

**Build order**: get the finalize job + static site generation working and
proven first — plain generated static output, not yet served through
Cloudflare. Provisioning the Cloudflare Workers Static Assets deploy (and
wiring Access/Auth0 in front of it) was a deliberately separate, later
effort, done once the data pipeline and rendering were trusted; see
"Hosting" below for what was built and why R2 doesn't serve the site.

## Data trust and caveats

Not all data in the report carries the same trust level, and the site must
say so, not just imply it structurally. Every report page (monthly and
Trend) must carry a visible caveat along these lines:

> Data from the PyTorch Foundation AWS account is billing-grade and
> trusted. Estimates from PyTorch HUD (Meta) and AMD-provided pricing are
> **estimates**, not confirmed real costs. This report does not include
> self-hosted runner costs provided directly by member companies.

Concretely: LF/FOCUS figures are trusted (real AWS billing data). Meta
figures (via ClickHouse/HUD) and AMD figures (derived from AMD-supplied
multipliers) are both estimates — we don't have ground truth for either.
This drives the "Estimated Cost" naming in the schema below, and the
caveat must appear on every page, not just a README/footnote once.

## Data sources

| Section | Source | Fidelity |
|---|---|---|
| LF Financials + LF Runtime | FOCUS Parquet export (S3) via `ci_reports/focus_extract.py` — one member-account export per LF AWS account, summed (see "More than one LF AWS account" below) | Exact match to the sheet, verified to the cent for a full month (main account) |
| Meta cost/duration by runner type | ClickHouse `misc.runner_cost`, `owning_account='meta'`, minus LF-hosted runner types (see below) | Recomputed, see below — will not byte-match old published sheets |
| AMD cost/duration by runner type | Same table, `owning_account='amd'`; cost is always 0 upstream, derived from duration × GPU count × a per-model multiplier | Recomputed, methodology-verified, not byte-matched |
| Intel-jobs breakout (LF / Meta) | Same table, filtered by job-name regex; scoped to `owning_account` `linux_foundation`/`meta` specifically (not "not LF") so AMD, whose cost is always 0 upstream, can't bleed into either side. `meta` rows on LF-hosted runner types are moved to the LF side | Recomputed; carved out of LF's/Meta's own architecture totals into an explicit "XPU" bucket rather than added on top, see `redistribute_intel_jobs_to_xpu()` in `ci_reports/render.py` |

### More than one LF AWS account

LF-hosted CI can span more than one AWS account — e.g. a Windows container
CI proof-of-concept runs in its own sandbox account, funded from the main
account's promotional credits through AWS credit sharing.

Each PointFive FOCUS export is a **member-account** export, not a payer-wide
one. Checked against several months of the main account's export: every row
carries the main account's own `SubAccountId`, no row mentions any other
account, and its `Credit` lines ("credit from account: <itself>") net to
exactly the negative of its own `Usage` lines. So the main export does
**not** show credits a linked account draws from the shared pool, nor that
account's usage. Those land in the linked account's own export. Summing the
two exports therefore doesn't double count anything, and it is the only way
to see the linked account's spend.

The sandbox account's own export confirms this from the other side. Its rows
carry only its own `SubAccountId`. Its `Credit` lines name the main account
as the credit source ("credit from account: <main account>") and net its own
`Usage`. Its schema is the same as the main export's.

How it's handled:

- `focus_extract.py` reads the primary bucket (`FOCUS_BUCKET`) plus any
  `FOCUS_EXTRA_BUCKETS` (comma-separated, optional). Bucket names are runtime
  config only, never committed. An extra bucket with no files for a month is
  counted as zero (with a warning), since a sandbox account legitimately has
  no data before it existed. An `aws` error (e.g. AccessDenied) fails the run
  rather than silently under-reporting.
- **Access is per account, not cross-account.** The `ci-reports-read-only`
  permission set is assigned in each account that has an export bucket. Each
  bucket is read with that account's own profile (`FOCUS_EXTRA_PROFILES`,
  paired with `FOCUS_EXTRA_BUCKETS` by position; profile names are per-user,
  so they come from the environment). This avoids editing the export
  buckets' policies, which PointFive's own setup manages.
- **Export folder is discovered per extra bucket.** PointFive names the
  folder per export (`pointfive-focus-export/PointFive-FOCUS-<id>/`), so the
  primary bucket's `FOCUS_PREFIX` doesn't fit other buckets. The extractor
  lists `pointfive-focus-export/` and requires exactly one
  `PointFive-FOCUS-*` folder. None or several is an error rather than a guess.
- The same `ChargeCategory = 'Usage'` / `ListCost` rule applies to every
  account. Linked-account numbers are pre-credit too, consistent with the
  main account.
- **Attribution: folded in, with a breakdown.** Every account's usage is
  summed into the single LF total and flows through the same
  architecture/OS mappings. `focus_totals.json` additionally carries
  `x_ByAccount` (subtotals keyed by `SubAccountName` — never by account ID,
  since the report is published), and the monthly report shows a per-account
  table under the LF total when more than one account contributed. Trend is
  unchanged (LF stays one series).
- **Overlap guard.** Before summing, the extractor checks that no
  `SubAccountId` appears in more than one bucket. If any bucket ever becomes
  a payer-wide export that includes another configured account, the run
  fails instead of double counting.

### ClickHouse never supplies cost or hours for LF-hosted capacity

FOCUS is the source of truth for everything that runs in LF's AWS account.
ClickHouse is only an extra source for what FOCUS can't provide: Meta- and
AMD-hosted cost, and job-level detail (the Intel-jobs/XPU breakout, CI
Metrics).

`misc.runner_cost` does not reliably attribute LF-hosted runners to
`owning_account='linux_foundation'`. The shared OSDC cluster's `lf-` labels
(and so `lf-rel-`), their `c-lf-` canaries, and the `wincanarylf.` Windows
canary fleet appear under `owning_account='meta'`; the same `wincanarylf.`
runner types have been tagged `linux_foundation` in other months. This
supersedes the earlier behaviour of taking every `meta` row at face value,
which counted that capacity twice, once in the LF total from FOCUS and again
in the Meta total from ClickHouse. The overstatement covered both cost and
Runtime hours, and grew from the first month the OSDC cluster carried
production traffic.

`split_lf_hosted()` in `ci_reports/render.py` (keyed on
`LF_HOSTED_PREFIXES`) drops these runner types from every Meta input at
render time: cost, Runtime, the OS pivot, and the XPU carve-out. Matching
Intel-jobs rows are not dropped; they move to the LF side of the carve-out,
so the XPU detail survives as a reallocation within LF's FOCUS buckets. The
raw extracts on disk are left unfiltered for auditability, so fixing this
needed no ClickHouse re-pull. Months snapshotted before the change must be
recomputed with `snapshot --force`.

CI Metrics is unaffected. Its runtime hours come only from ClickHouse,
across every `owning_account`, and are never added to FOCUS figures, so
there is nothing to count twice.

### Meta/AMD figures are intentionally recomputed, not imported from the sheet

This is a deliberate design decision, not a caveat to work around later.
Two independent, verified causes mean a fresh recompute will not byte-match
an old published figure:

1. **HUD's own dashboard drops the first day of the month for some
   viewers.** `cost_analysis.tsx` builds its date-range query with a plain,
   viewer-timezone-dependent `dayjs(dateString)` call, which silently drops
   the first day of the range for any viewer west of UTC — confirmed by
   comparing a fresh full-month recompute (minus day 1's total) against a
   previously published month's figure and finding an exact, to-the-cent
   match (see `TODO.md`'s "Upstream bugs" section for the upstream fix to
   report). Every previously published Meta/AMD figure inherits this to the
   extent it was exported by a viewer in such a timezone.
2. **The published sheet is a point-in-time export, not a stable monthly
   total.** Manual exports were taken while the final day(s) of the month
   were still landing in ClickHouse (ingestion settles to a stable state
   roughly a day after the fact). Some runner types' published values fall
   strictly between the recomputed totals for two adjacent day-cutoffs,
   which no date-boundary choice can reproduce — the sheet simply predates
   full ingestion for that month.

Recomputing Meta/AMD from ClickHouse using a UTC half-open month interval
(the same convention AWS's own CUR/FOCUS billing data uses), run well after
the month closes so ingestion has settled, addresses both causes at once —
this is the fix, not a divergence to reconcile. Consequently:

- A freshly recomputed month **will not equal** the historical sheet's
  published figure for the same month, and that's expected and correct.
- LF stays exactly reproducible because FOCUS was never subject to this bug.
- Pre-2026-07 history should be backfilled by **recomputing from ClickHouse**
  for Meta/AMD (the table holds data back to 2024-06-01, with ingestion
  settling to a stable state after about a day), not by importing the old
  sheet's numbers, to avoid baking a silent undercount into the new archive.
  LF's own pre-2026-07 history can instead be imported from the sheet, since
  FOCUS already verifies exact agreement with it for the months it covers.

## Schema: FOCUS-aligned, not FOCUS-conformant

The archive reuses FOCUS 1.0 column names and semantics where they map
naturally (`ChargePeriodStart`/`ChargePeriodEnd`, `ChargeDescription`,
`ConsumedQuantity`, `ListCost`/`BilledCost`), plus:

- A `Provider`/vendor column (LF / Meta / AMD).
- A **provenance** column: `focus_export`, `clickhouse_recompute`, or
  `legacy_sheet_import`, so every row's origin is traceable.
- An **`EstimatedCost`** column, used in place of `BilledCost`/`ListCost`
  for any row whose provenance is `clickhouse_recompute` (Meta and AMD) —
  named to make clear it is not a confirmed real cost, consistent with the
  site-wide caveat above. Only LF/FOCUS rows populate a real `BilledCost`.
- A `CostMethodology` note on AMD rows specifically, since AMD's
  `EstimatedCost` is derived (GPU-hours × a per-model multiplier) rather
  than read from any billing source at all — Meta's `EstimatedCost` is at
  least a real queried duration/cost from ClickHouse, just not verified
  against Meta's own billing.

This is called "FOCUS-aligned" rather than "FOCUS-conformant" on purpose:
several FOCUS mandatory columns won't be populated for Meta/AMD (e.g. no
natural `BillingAccountId` for Meta), and `BilledCost`/`ListCost` themselves
are intentionally left blank for `EstimatedCost` rows rather than repurposed
— that should be documented explicitly per column rather than faked to
force conformance.

### Column-by-column mapping (decided)

`EstimatedCost`, `CostMethodology`, and `Provenance` are not real FOCUS
columns — FOCUS reserves an `x_`-prefix convention for implementer
extensions, so they're written as `x_EstimatedCost`, `x_CostMethodology`,
`x_Provenance`. Everything else uses a standard FOCUS column name.

| FOCUS column | LF (FOCUS export) | Meta (recompute) | AMD (recompute) |
|---|---|---|---|
| `ProviderName` | `AWS` | `Meta` | `AMD` |
| `BillingAccountId` / `SubAccountId` | real AWS account (from FOCUS, never hardcoded — see Public-repo constraints) | left blank — no billing-account concept for a non-billed estimate | left blank |
| `ChargePeriodStart` / `ChargePeriodEnd` | from FOCUS | UTC month/day boundary used for the ClickHouse query | same |
| `ChargeDescription` | FOCUS charge description, as-is | `runner_type` (and `job_name` for the Intel-jobs breakout) | `runner_type` |
| `ServiceCategory` | FOCUS category (e.g. `Compute`) | `Compute` | `Compute` |
| `ResourceId` / `ResourceName` | FOCUS resource id | `runner_type` — no stable per-resource id exists upstream | `runner_type` |
| `ConsumedQuantity` / `ConsumedUnit` | FOCUS quantity/unit, as-is | duration, normalized to hours | GPU-hours (duration × GPU count) |
| `BilledCost` / `ListCost` / `EffectiveCost` / `ContractedCost` | populated from FOCUS | left blank — no billed/list cost exists | left blank |
| `x_EstimatedCost` | left blank (real `BilledCost` is authoritative) | recomputed dollar total from ClickHouse | GPU-hours × the resolved per-model multiplier |
| `x_CostMethodology` | left blank | `"clickhouse_recompute"` | `"gpu_hours_x_multiplier"` |
| `x_Provenance` | `focus_export` | `clickhouse_recompute` | `clickhouse_recompute` |

`ConsumedUnit` is normalized to hours across all three sources specifically
so Trend's cross-month, cross-vendor aggregation doesn't silently mix units
(e.g. seconds vs. hours) when summing.

## Architecture

- **Finalize job**: once a calendar month is closed, computes that month's
  full report (FOCUS for LF, ClickHouse recompute for Meta/AMD/Intel-jobs)
  and writes a self-contained, immutable snapshot. This is the only data
  path in v1 — there is no live/current-month query path (see "v1 scope"
  above and "Future addition: real-time MTD" under Hosting).
- **Config baked in at finalize time**: the AMD per-runner GPU cost
  multiplier and the runner→vendor/architecture mapping are resolved and
  written directly into that month's snapshot rows (GPU-hours, the
  multiplier actually used, and the resulting cost; the resolved
  architecture/vendor per row) rather than joined live at render time. If
  AMD later revises a multiplier, or the mapping table gets a correction, a
  previously finalized month must never silently change — closed snapshots
  are immutable. This also means new/unmapped runner types get caught and
  fixed via a normal PR to the in-repo mapping file *before* that month's
  finalize job runs, not discovered after the fact. `render_coverage_gaps()`
  in `ci_reports/render.py` already fails loudly on unmapped instance
  families instead of defaulting silently — that behavior must survive this
  move unchanged.

## Storage and sensitivity split

| Data | Location | Why |
|---|---|---|
| Runner → vendor/architecture mapping | In-repo, committed (e.g. `ci_reports/mappings/`) — **not** `data/`, which is gitignored | Not secret; reviewable via normal PRs; see "Mapping coverage checks" below |
| AMD per-runner GPU cost multiplier | In-repo, committed, alongside the vendor/architecture mapping | Revisited: originally scoped as confidential AMD-supplied data requiring restricted R2 storage; simplified to in-repo per explicit decision, since the resulting figures are already labeled `EstimatedCost` (not a real cost) site-wide — worth revisiting again if AMD ever objects to the raw multiplier itself being public, as distinct from the estimated dollar figures it produces |
| Architecture → hosting location / funder | In-repo, committed, `ci_reports/mappings/architecture_sources.json`, alongside the other two mapping files | Not secret; provider/site names only (`AWS`, `GCP`, `AMD lab`), no internal datacenter or lab identifiers; see "Architecture sources: Location and Funded By" below |
| Finalized monthly snapshots | Deployed as part of the Workers Static Assets site (see "Hosting" below) | Contains PyTorch Foundation financial data; access is gated by Cloudflare Access, not bucket privacy — see Access control below |
| Derived per-month data (the site build's inputs) | Private R2 bucket, written by the extraction machine and read by the deploy workflow (see "Hosting" below) | Same financial data, in more detail than the site shows. Bucket privacy and account-owned tokens scoped to that bucket gate it; raw FOCUS exports are never uploaded |

R2 was the earlier working choice for serving the site (private-by-default
posture, no egress fees, an S3-compatible API for the finalize job's own
write path). It doesn't serve the site: see "Hosting" below for why Workers
Static Assets was chosen instead. It now only stores the build's inputs.
Per "Build order" above, hosting was deliberately deferred until the
pipeline was proven with plain static output first.

## Mapping coverage checks

The runner→vendor/architecture mapping is hand-maintained and may have
gaps or mistakes. `render_coverage_gaps()` in `ci_reports/render.py`
discloses (rather than defaulting silently past) any instance family or
runner type missing from the mapping — supersedes an earlier decision to
hard-fail the render on a gap. A gap no longer blocks a month's report or
snapshot entry from being produced: cost that's known but unmapped to an
architecture is still counted, bucketed under an "N/A" row instead, so one
missing runner type doesn't take down an otherwise-usable report. In
addition, the finalize job should run this same check as a **CI gate**, not
only at
render time: given a month's raw extracted data, assert every distinct
runner_type/instance family it contains is present in the mapping before
finalizing, so a newly-introduced unmapped runner type is caught in review
(via the normal in-repo PR to the mapping file) rather than silently
producing an incomplete or miscategorized snapshot.

The same disclose-don't-default rule applies to `architecture_sources.json`
(see "Architecture sources: Location and Funded By" below): an architecture
missing a row there renders "—" for Location/Funded By rather than a guess,
and is listed under a dedicated "Architecture not in the
architecture-sources table" gap category, both in a month's own Coverage
gaps and on the Mappings page. `tests/test_architecture_sources.py` runs
the same check as a CI gate — every architecture `known_architectures()`
(plus the synthesized `Other`/`N/A` buckets) can produce must have an entry,
and every entry's `architecture` must be a real, known one (catching a
typo'd name that would otherwise sit in the file unnoticed).

**GPU label precedence.** An AMD runner_type is priced by substring-matching
it against `gpu_label_mappings.json`. Model-specific labels (`mi300`,
`mi350`, `mi355`, `rx7900`, `gfx*`, ...) are always tried before the generic
ROCm labels (`linux.rocm.gpu`, `rocm`, `rocm-docker`, `linux-rocm-gpu-1`,
the `GENERIC_LABELS` set in `ci_reports/amd_cost.py`), regardless of file
order. This supersedes an earlier first-match rule in which only
`linux.rocm.gpu` was deferred: runner_types such as `linux.rocm.gpu.mi350.1`
contain the generic `rocm` and were priced at the MI210/MI250 multiplier
instead of their own. Months computed under the old rule understate AMD
estimated cost for the affected runner_types; they must be recomputed with
`--force` (snapshots are otherwise immutable). Because generic labels match
almost everything, an unmapped *newer* model that contains `rocm` falls back
to the generic multiplier silently rather than showing up in the gap list.

The source spreadsheet itself is not always internally consistent — the
same runner_type's implied GPU model can differ between its "AMD
Financials" tab and its "Instance to Vendor Translations" tab. When
hand-maintaining `ci_reports/mappings/*.json` against the sheet, treat such
disagreements as expected slop in a hand-maintained workbook, not a bug in
this pipeline to chase down. Resolve them by tab authority for the purpose
at hand (the Financials-derived GPU multiplier for cost, the Translations
tab for architecture/vendor display) rather than trying to force the two
tabs to agree.

`x86_64 (Generic)` is a row in the legacy sheet's own architecture breakdown
with no corresponding entry in
`ci_reports/mappings/instance_vendor_translations.json` or anywhere else in
this codebase. Not reintroduced without input on what it should map to —
guessing risks silently misclassifying real instance families.

### Resolving gaps: where runner-label formats are defined

Two runner label formats seen among Meta's unmapped gaps have a known
external source of truth. Check these before treating either one as
unresolvable:

- `l-<family>-<size>-<id>` (e.g. `l-arm64g3-44-340`): an OSDC node
  definition from `pytorch/ci-infra`, which maps the label to an AWS
  instance type.
- `ephemeral.linux.<size>.<variant>` (e.g. `ephemeral.linux.10xlarge.avx2`):
  defined in `pytorch/test-infra`'s
  [`.github/scale-config.yml`](https://github.com/pytorch/test-infra/blob/main/.github/scale-config.yml),
  which maps the label to an `instance_type` (an AWS instance type). A label
  no longer in the current file may be an older, since-removed entry — check
  that file's git history for the label before concluding it has no mapping.

Either way, the AWS instance type is the bridge to
`ci_reports/mappings/instance_vendor_translations.json`'s `instance_family`
column, not something this repo can derive on its own from the label text.

In particular, don't read the silicon vendor off an OSDC label's vendor
letter. Per ci-infra's `osdc/docs/runner_naming_convention.md`, the `a`/`i`
in `x86aavx512`/`x86iavx512` is an ISA style (AMD-style vs Intel-style), not
the chip vendor. `l-x86aavx512-125-463` runs on Intel `m6i`, while
`l-x86aavx512-32-160` and `l-x86aavx512-8-64` run on AMD `m8a`/`r8a`. Always
map from the `instance_type` in the runner's definition under
`osdc/modules/arc-runners*/defs/`.

This lookup has been done once already. Two things came out of it besides
new mapping-table rows:

- `ENV_PREFIXES` in `ci_reports/render.py` gained `"ephemeral."` and bare
  `"c-"`. `ephemeral.` is test-infra's own prefix for the ephemeral variant
  of a `scale-config.yml` runner_type (same `instance_type`, just
  `is_ephemeral: true`); bare `c-` (no `mt`/`lf` provider segment) is
  ci-infra's canary marker for an OSDC label with no provider. Both strip
  down to a label the table already has a row for, the same way the
  existing `mt-`/`lf-`/`-rel-` prefixes do — no new data needed, just wider
  stripping.
- A dozen rows were added where `runner` equals `instance_family` (e.g.
  `c5a`, `c5ad`, `m7gd`) purely so `family_to_arch` recognizes a bare AWS
  instance-family code that shows up in the LF cost data with no
  corresponding runner label at all. This mirrors the one precedent that
  already existed (`B200`) and is now the established pattern for that
  situation — it is not a malformed or redundant row when you see one.

Not every unmapped Meta label has a source in either repo. Labels already
searched (via `git log -S`/`-G` across test-infra's and pytorch/pytorch's
full `scale-config.yml`/`lf-scale-config.yml` history) and confirmed absent
include the `linux.20_04.*` family and a long tail of ad-hoc/personal/test labels (bare
`cpu`/`gpu`/`linux`, `raspberry-pi`, `bm-runner`, one-off names like
`jean.test.gpu`) that were clearly never meant to be centrally defined.
Don't re-run the same clone-and-pickaxe search for these without new
evidence they've since been added somewhere.

`ubuntu-20.04`, `ubuntu-20.04-16x`, `ubuntu-20.04-xl`, and `ubuntu-22.04-arm`
are absent from `scale-config.yml` for a different reason: they're
GitHub-hosted runners (standard and org-configured "larger runner" size
tiers, plus a GitHub-hosted Arm64 image), not self-hosted fleet instances,
so they were never going to be in that file. GitHub runs its hosted Linux
runners on Microsoft Azure VMs but does not publicly disclose the physical
CPU vendor or model for either the x86 or Arm64 hosted images, so these map
to the same `"x86_64 (Unknown)"` / `"ARM64 (Unknown)"` generic buckets
already used for `4-core-ubuntu`, `16-core-ubuntu`, and `ubuntu-24.04-arm`
— not a guessed chip name.

A further batch (`a100-runner`, `awsa100.linux.*`, `linux.gcp.a100*`,
`linux-mi300-gpu-*`, `linux-mi355-1gpu-pytorch`, `macos-12*`,
`m1-pro-32-macos15`, `m2-24-macos15`, `m2-max-96-macos15`,
`canary.linux.2xlarge`, `rtx-40x0-*`, `rtx-50x0-*`) was resolved directly
from known hardware identity rather than a repo lookup — these labels
self-describe the GPU/chip/instance family in the name (`a100`, `mi300`,
`mi355`, `m1-pro`, `m2`, `rtx-40x0`) or are an old naming-scheme variant of
an already-mapped label (`canary.` is a retired Meta canary prefix,
stripped by `ENV_PREFIXES` the same way `c-`/`c-mt-` are). The RTX and
GCP-hosted A100 labels aren't real AWS/GCP instance types, so their
`instance_family` is `"N/A"` (RTX) or a placeholder GPU-family key like
`"A100"` (same convention as the existing OSDC-derived A100/H100/B200
rows) — not something derivable from `pytorch/ci-infra` or
`pytorch/test-infra`.

### Mappings page

The legacy spreadsheet had a tab listing every runner-type mapping for
manual review; `render_mappings_page()` in `ci_reports/render.py`
reproduces that as a standalone site page (`data/site/mappings/index.html`,
built by `publish.py` alongside the per-month reports and linked from both
the Trend landing page and each month's "Coverage gaps" section). It lists
every row of `instance_vendor_translations.json` and
`gpu_label_mappings.json` in full (each with a client-side text filter), and
a "Coverage gaps" table above them highlighting every runner_type/instance
family any month's data has hit that the lookup tables don't recognize —
the same categories `compute_month_totals()` already reports per month
(see above), unioned via `collect_all_gaps()` across every month found
under `data/` rather than only the latest one, so a gap that only occurred
in an older month still surfaces for resolution. Each gap row's "Seen in"
column lists the affected months directly when there are three or fewer,
or collapses to a count and first/last-seen range otherwise, so a
long-running gap doesn't turn the row into an unreadable wall of dates.

The `instance_vendor_translations.json` table also carries a **Last seen**
column, from `collect_label_last_seen()`: the most recent month (across
every month found under `data/`) that row's runner or instance family
actually appeared in that month's raw FOCUS/ClickHouse extract, "—" if
never observed there. This is a "last active" signal for a lookup row that
already resolves cleanly, distinct from "Coverage gaps" (which tracks
labels the lookup tables don't recognize at all).

Meta/AMD rows match on the literal `runner_type` string, via the same
`ENV_PREFIXES`-stripping order `resolve_arch()` uses (a sibling helper,
`resolve_runner_key()`, returns the matched table key instead of an
architecture). LF rows have no `runner_type` — FOCUS only carries a
`ChargeDescription` that resolves to an instance family (see `bucket_lf()`)
— so those match on `instance_family` instead, split by the same
Windows/non-Windows branch `bucket_lf()` uses (a `windows.*` row's
`instance_family` names the same family as its non-Windows counterpart,
e.g. `windows.g5.4xlarge.nvidia.gpu` → `g5`, so without that branch a
Linux g5 FOCUS line would also mark the Windows row seen, and vice versa).
Rows with `instance_family: "N/A"` are excluded from the family-match path,
same as `family_to_arch`.

Because several labels can share one `instance_family` (e.g. every
`linux.g5.*` size maps to `g5`), a single FOCUS line marks all of them
"seen" together — FOCUS resolves to a family, not a specific label, so this
coarseness is inherent to the data rather than a bug in the matching. The
page also states the window explicitly (`data/`'s first → last discovered
month): since `data/` is gitignored and per-machine, "last seen" is
relative to whichever months happen to be present wherever the page was
published from, not a global record — a reader should not treat a blank
cell as proof a label is retired.

### Architecture sources: Location and Funded By

The monthly report's and trend page's Combined architecture table also
carry a **Location** (hosting provider/site, e.g. `AWS`, `GCP`,
`AMD lab`) and **Funded By** (e.g. `Amazon`, `Meta`, `AMD`, `Intel`,
`Nvidia`) column per
architecture, from `ci_reports/mappings/architecture_sources.json` — a
new, hand-maintained mapping file, same convention as the other two mapping
files. Only the Combined table carries these columns: the per-vendor
(LF/Meta/AMD) tables and the OS pivots are unchanged, since "Funded By" is
degenerate on a table already titled by vendor and four side-by-side
4-column tables don't fit.

**This is deliberately hand-maintained, not derived**, and static per
architecture rather than a per-location hour/cost split (a harder follow-on
explicitly out of scope for now):

- Neither extractor retains a column that would let this be computed.
  `focus_extract.py`'s `compute_totals()` collapses the FOCUS Parquet to
  `ChargeDescription → SUM(...)`, discarding columns that could hint at
  location (`RegionId`, `RegionName`, `SubAccountId`, ...); ClickHouse's
  extract carries no region/host column at all.
- **Location means hosting provider/site, not cloud region.** Region data
  does exist in the FOCUS Parquet, but is collapsed away as above, and
  ClickHouse has no region column, so a region-based column would be
  half-blank (LF/Meta rows populated, AMD rows never). Left as a possible
  future addition if the FOCUS extract is ever widened to retain it.
- `owning_account` (ClickHouse's Meta/AMD/LF query filter) only has 3
  values and is not a retained column, so it can't express member-donated
  capacity where a third party funds hardware but the job is attributed
  elsewhere (Intel XPU, Google TPU, IBM s390x) — Funded By needs a richer,
  hand-maintained model instead.
- `instance_vendor_translations.json`'s `vendor` column is the chip maker
  (AMD/Intel/Nvidia/...), not the host or funder, so it can't be reused for
  this.

**Evidence and known caveats**, recorded here so a future agent neither
re-derives this from scratch nor contradicts it. The values were drafted
from runner-label text, which often names its host directly — information
`resolve_arch()` currently strips or ignores: `doks`/`do-`/`.dotest` →
DigitalOcean, `amd-vtr-*`/`*.vultr.test` → Vultr, `linux.gcp.*` → GCP,
`linux.dgx.*` → Nvidia lab, `linux.aws.*` → AWS, `linux.google.tpu*` →
Google Cloud, `linux.s390x`/`ibm-s390x` → IBM.

`rtx-40x0/50x0-*` → Nvidia lab is a separate, **confirmed** fact rather
than a label-text inference, so it's listed outside this chain -- see the
Nvidia bullet below. NVIDIA's Windows-on-Arm CI pool (label `woa-arm64`)
would map to `Nvidia lab` the same way if it ever appears in the data; it
currently has no row in `instance_vendor_translations.json` and would
surface as a coverage gap first.

- **ROCM's Funded By is `AMD` uniformly**, not per-label. Every ROCM row
  arrives via `owning_account = 'amd'` with ClickHouse's own `cost` column
  always 0 (see `amd_cost.py`); the dollar figure is derived from a
  GPU-hours × per-GPU multiplier formula regardless of which sub-fleet the
  label names. Labels like `*.meta-pytorch`/`*.ecosystem.*` say who
  *schedules* work on this AMD-donated hardware, not who funded it — that
  distinction is recorded in the file's `note` field, not in `funded_by`.
- **AWS capacity is funded by Amazon, not LF.** LF holds the AWS account
  that most x86_64/ARM64/CUDA/Windows/XPU capacity runs in, but the
  underlying spend is donated Amazon credits, not LF's own money — so
  `Amazon` is the funder recorded for every AWS-hosted row, never `LF`.
  Likewise, **GitHub-hosted runners (on Azure) are funded by Meta only**;
  LF has no current involvement in that spend. As a result `LF` does not
  appear as a `funded_by` value anywhere in the file.
- **XPU's Funded By is intentionally `Amazon, Meta, Intel` together, not
  just `Intel`.** `redistribute_intel_jobs_to_xpu()` in `render.py` builds
  most of the XPU bucket by carving job-name-regex-matched rows *out of*
  LF's and Meta's own AWS totals — that capacity is AWS, funded by
  Amazon (donated credits, for LF's portion) or Meta (for Meta's own
  usage), not Intel hardware. A smaller portion is genuinely Intel-hosted
  (`linux.client.xpu`, `linux.ril.xpu`, `linux.hpu.gaudi3.8`). Listing XPU
  as "Funded By: Intel" alone would misattribute the bulk of it.
- **CUDA's `Nvidia lab` location covers both the B200 DGX runners
  (`linux.dgx.b200`) and the `rtx-40x0/50x0-*` RTX runners**, both funded
  by Nvidia, not LF/Meta/AWS. Unlike the DGX mapping, the RTX one is
  confirmed rather than inferred: `rtx-40x0-test`/`rtx-50x0-test` are the
  runner labels used by
  [`NVIDIA/pytorch-windows-ci`](https://github.com/NVIDIA/pytorch-windows-ci),
  which runs out-of-tree Windows + RTX CI on NVIDIA's own self-hosted
  runners, triggered from pytorch/pytorch via Cross-Repository CI Relay
  (CRCR, RFC-0050). These are Windows jobs but land in the **CUDA**
  architecture bucket (the translations table maps the RTX labels to
  `CUDA`, not `Windows`) -- the OS pivot and the architecture pivot
  disagreeing here is by design, not a bug.
- A handful of values are recorded as `Unknown` rather than guessed
  (`linux.gcp.*`/`gcp-h100-runner`'s funder, a `macOS` self-hosted label
  group, and a few bare CUDA labels with no identifiable host at all --
  `a100-runner`, `B200`, `a.linux.b200.2`) — resolve these with input from
  whoever set up that capacity rather than inferring further from the
  label text alone.

## Hosting

**Cloudflare Workers Static Assets** is the working direction. This
supersedes the earlier "Workers + R2" direction recorded in prior versions
of this section: at the site's actual size (a self-contained static
directory, well under a megabyte), a separate object store, an API token
for it, and a bucket-privacy control (see Access control below) add
operational surface without buying anything — Workers Static Assets
deploys the directory the finalize job already produces, with no Worker
script and no bucket serving the site. R2 remains an option worth
revisiting if the site grows a genuine need to update data independently
of a code deploy, or for "Future addition: real-time MTD" below.

**Deploys run from GitHub Actions** (`.github/workflows/deploy.yml`). This
supersedes the first deploys, which were run by hand from a laptop with a
user-owned Cloudflare token. A user-owned token stops working, and nobody
else can rotate it, once its owner leaves or loses access. The deploy now
uses an account-owned token. The workflow runs on pushes to `main` that
change the site, and on demand after a new month's data is uploaded. It
builds the site with `make publish STRICT=1`, which fails instead of
skipping a month, deploys it, then checks that an unauthenticated request is
still redirected to Cloudflare Access.

CI and manual deploys use Wrangler from the same committed npm lockfile.
CI installs it with `npm ci` and lifecycle scripts disabled before
downloading private data. The deploy step invokes the installed binary
directly instead of resolving or installing packages with the deploy token
in its environment. CI also pins uv and Python and installs the runtime
wheels from `uv.lock` before downloading private data. A stale lockfile
fails the install. Tests and the build run from the checkout without
dependency sync or an isolated build of the project. R2 sync uses a
versioned, checksum-verified AWS CLI rather than the runner's copy.
The [AWS CLI update procedure](../README.md#updating-the-aws-cli-pin)
verifies the release signature before changing the version and checksum.
The runner stays on Ubuntu 24.04, but GitHub still updates that image
and its system tools.

**The deploy token is limited to this one Worker plus the routes on its
zone.** It has two policies:
- **Workers → Editor**, scoped to the `ci-reports` Worker.
- **Zone → Workers Routes → Edit** on `pytorch.org`.

The deploy runs a full `wrangler deploy`, which re-applies the custom
domain, `workers_dev: false` and `preview_urls: false` on every run. That
keeps `wrangler.jsonc` the source of truth for how the site can be
reached, and the zone permission is what that re-apply needs. Checked
against the real Worker: without the zone permission the custom-domain
step fails, and the per-Worker Editor role is enough once it's added.

A deploy that skips triggers (`wrangler versions upload/deploy`) would
work without the zone permission. It was rejected because nothing would
then stop a dashboard change, such as turning on the `workers.dev` URL,
from staying in place.

**Report data lives in a private R2 bucket.** This partly supersedes "R2
wasn't needed" above: R2 still doesn't serve the site, but it now holds the
pipeline's *inputs*. The repo is public and `data/` is gitignored, so CI
needs the data from somewhere else.

- **What's stored:** what the build reads (each month's
  `focus_totals.json` and ClickHouse slices, and the two snapshot files),
  plus backup copies of each month's `financials.csv`/`runtime.csv` and
  the pre-FOCUS sheet CSVs. Raw FOCUS exports stay on the machine that ran
  the extraction.
- **Uploads:** an allowlist sync from the extraction machine. It rebuilds
  the snapshots first, so a new month is frozen before upload, and it
  never deletes.
- **Access:** account-owned R2 tokens scoped to that one bucket, read-only
  for CI. The bucket has no public access.
- **Why not a private GitHub repo:** tokens scoped to one bucket allow a
  smaller, explicitly chosen audience than a private repo would.
- **No version history:** R2 has no object versioning. The pre-FOCUS sheet
  CSVs can't be recreated, so a bucket lock protects them from being
  overwritten or deleted.
- **The trend snapshot is uploaded with the data.** Its finalized months are
  immutable, so a CI rebuild matches what the extraction machine published
  and doesn't recompute past months.

The extraction itself (which needs Python/duckdb for FOCUS Parquet, not
runnable inside a V8 isolate) still runs by hand on a machine with the
extraction credentials, which then uploads the derived data. Moving
extraction into GitHub Actions too is the next phase, below.

**Finalize trigger**: a monthly-scheduled **GitHub Actions workflow**
(`cron`), not a Cloudflare Worker/Cron Trigger — Cron Triggers only invoke
Workers, which can't run the Python/duckdb finalize job either, so that
would just add indirection without solving the runtime problem. The
workflow authenticates to AWS via an OIDC role to read ClickHouse/FOCUS
(the same OIDC-role need already flagged in `TODO.md`'s follow-ups), runs
the finalize job, writes the new month's derived data to the R2 bucket,
then triggers the deploy workflow above. The Cloudflare tokens it uses are
unrelated to the AWS OIDC auth and to any SSO concern (same non-SSO write
path already noted under Access control below). Still deferred: today only
the deploy is automated, and the extraction runs by hand.

Cloudflare Access gates the route behind Auth0 (see Access control below),
via the Auth0 client already registered for this Cloudflare Zero Trust
team (`linuxfoundation/auth0-terraform`'s `pytorch_cloudflare` client) —
not the `lf-fyi-shortener` pattern, which handles its own OIDC login
in-Worker rather than using Cloudflare Access at all; an earlier version of
this section named that pattern by mistake.

### Future addition: real-time MTD

Deferred, not part of v1. If added later, the two data sources need
different mechanisms rather than one uniform live path:

- **Meta/AMD MTD** (ClickHouse) can be queried live from inside the Worker
  itself — a plain HTTPS+SQL call, same shape as `clickhouse_extract.py`,
  ported to JS `fetch()`, with a short cache (Workers Cache API or KV) to
  avoid hitting ClickHouse on every page view.
- **LF MTD** (FOCUS Parquet in S3) is a poor fit for in-Worker computation —
  aggregating Parquet needs duckdb-style processing, which exceeds what a
  V8 isolate should do at request time. Better handled by running the
  existing Python extraction on a frequent schedule (e.g. hourly) and
  writing a small "MTD-so-far" cache object into R2 for the Worker to read,
  rather than true request-time computation.

## Access control

Two separate controls, not to be conflated:

1. **No unprotected route to the deployed site.** Risk to guard against is
   *accidental* exposure, not a targeted attack — e.g. a `*.workers.dev`
   URL or a per-version preview URL left reachable, or a custom domain
   attached with no Access policy in front of it yet. `wrangler.jsonc` sets
   `workers_dev: false` and `preview_urls: false` so the custom domain,
   which always sits behind Access, is the only route in. (This is the
   Workers Static Assets analogue of the accidental-`r2.dev`-exposure risk
   an earlier R2-based version of this section warned about — see
   "Hosting" above for why R2 doesn't serve the site. The R2 bucket that
   holds the build's inputs has public access and the `r2.dev` URL turned
   off.)
2. **Website/report access**: gated by LFID SSO, via **Auth0**, using the
   Auth0 client already registered for this Cloudflare Zero Trust team
   (`linuxfoundation/auth0-terraform`'s `pytorch_cloudflare` client) as the
   Access application's identity provider. This is unrelated to the
   deploy's own write path, which authenticates to Cloudflare's API via a
   token and never goes through SSO.

**Audience scope — resolved**: this is not LF-staff-only. The intended
audience is the broader PyTorch community/Foundation stakeholders (board,
TAC, member-company representatives), consistent with the original "give
the community a snapshot to review" goal.

**Access model — resolved: binary, no tiers.** Auth0/LFID handles
*authentication* only (who is this?); it should not be relied on for
*authorization* (are they allowed in?) — the `pytorch_cloudflare` client
receives no group/org-membership claims. Authorization is enforced one
layer up, as **Cloudflare Access policy rules**:

- LF staff get access for free via an email-domain rule (e.g. `@linuxfoundation.org`) —
  no per-person maintenance.
- Everyone else (board/TAC/member-company representatives) is a second
  Allow policy. To keep it short, most people are covered by an email rule
  (member-company domains or exact emails), since most use company
  addresses. The exception is people who work with us from a personal
  address: they are listed by **LFID username**, matched with Access's OIDC
  Claim selector against the `https://sso.linuxfoundation.org/claims/username`
  claim. Never add a rule for a shared domain such as `gmail.com`. A domain
  rule admits everyone with a verified LFID on that domain, not only the
  intended representatives. The username claim is added to every LFID
  login's ID token regardless of client, so no Auth0-side change is needed;
  it only has to be listed under the identity provider's **OIDC Claims**
  field in Cloudflare. Usernames are preferred over exact emails when a
  person needs an individual entry, because LFID users can change their
  primary email while the username is stable. Unverified-email accounts
  cannot log in to this client, so both claims are trustworthy. Claims
  refresh only when the user re-authenticates.

The explicit allowlist must **not** live in this public repo — it's a list
of real people's identities/affiliations, not app config, and doesn't
belong in `ci-reports` even though it isn't cost data. It should live in
the Cloudflare Access policy configuration itself (dashboard or a private
infra-as-code repo), maintained separately from this codebase.

## Trend report

Scoped (via a direct read of the actual "PyTorch Foundation - Trend"
sheet) and now also has decided behavior:

- It is a pure rendering view over the same monthly report data, not a new
  data source: a pivot of Cost and Runtime by architecture/vendor bucket,
  one column per month. Buckets match the monthly report's existing
  architecture breakdown (ARM64/Graviton, x86 by CPU vendor, CUDA, ROCM,
  TPU, XPU, MacOS, Windows) plus a `Total` row/column. It also contains a
  tab marked "(Deprecated)" using an older vendor grouping (by hardware
  vendor rather than architecture), which appears superseded and does not
  need to be replicated.
- Implemented as `ci_reports/site/index.html`, a client-side chart reading
  `data/trend_snapshot.json` (built by `ci_reports/snapshot.py`). Each
  snapshot entry carries `combined_arch` and `combined_runtime_arch` (cost
  and duration per architecture bucket, from
  `render.compute_month_totals()`), so this did end up extending the
  snapshot schema after all, superseding the "does not require extending
  the snapshot schema" note above — the transpose/aggregation still happens
  entirely client-side over pre-computed per-month totals, not a new
  extraction pipeline.
- `combined_runtime_arch` covers instance-hours only, matching the sheet's
  own Architecture pivot: LF's non-"Instance Hour" FOCUS charge lines (S3,
  data transfer, EBS, ...) carry GB/requests/etc, not instance-hours, so
  they're dropped from this bucket rather than lumped into an "Other"
  category that would dwarf every real architecture segment (lumping them
  in was tried and rejected during implementation once the rendered chart
  showed why). This means the stack does not sum to `runtime_total`, which still covers
  every usage type; the trend page shows a caveat note under the Runtime
  view explaining the scope difference.
- Both metrics (Financials and Runtime) render as a stacked bar chart per
  month, broken down by architecture bucket, with a dollar/count-formatted
  Y-axis (rounded to nice gridline steps), a color-coded legend, and a hover
  tooltip on each bar segment. Segments within a bar sit on a 2px surface gap
  so adjacent bands stay visually separable. Clicking a bar opens that
  month's detailed report.
- **Stack order is fixed** (one canonical bottom-to-top order, shared by
  every bar in the current view) — supersedes an earlier decision to sort
  each bar independently by that month's descending value (largest segment
  at the bottom). The 7 real architecture buckets are ranked by descending
  value in the *latest month in view* (biggest at the bottom), recomputed
  each render so the order tracks whatever is actually biggest right now;
  the 4 "not attributable to an architecture" buckets always sit on top of
  those 7 regardless of their value, in a fixed relative order among
  themselves. Still one order for every bar, not a per-bar re-sort, which
  lets a given architecture's band line up across months instead of jumping
  position, and lets the categorical palette below be validated against one
  known adjacency list instead of every possible pairing (an independent
  per-bar sort makes any two colors potentially adjacent). The bar's
  x-position is also a band scale, not a point scale — an earlier
  point-scale implementation centered the first bar directly on the Y axis,
  which visually covered the axis's own labels.
- **Colors are the `dataviz` skill's validated 8-hue categorical palette**,
  assigned to the 7 real architecture buckets that appear most often in
  `combined_arch`/`combined_runtime_arch` (x86_64 Intel/AMD, ARM64 Graviton,
  CUDA, ROCM, Windows, macOS); TPU, XPU, and s390x are real architectures
  too but arrived after the 8-hue palette was fixed, so they render in the
  same neutral gray as the "not attributable to an architecture" buckets
  (`x86_64 (Unknown)`, `ARM64 (Unknown)`, `Other`, `N/A`) rather than a
  generated hue — the palette's colorblind-safety validation only holds for
  the fixed set. `ci_reports/render.py`'s own `ARCH_COLORS`/`color_for()`
  follow the same rule for the monthly report's pivots and pies.
- **Every architecture the vendor/architecture mapping table can produce is
  always shown, even at $0/0 for a given month or window** — both in the
  monthly report's "Spend by architecture" pivot (`render.py`'s
  `known_architectures()`, read from
  `ci_reports/mappings/instance_vendor_translations.json`) and on the trend
  page's legend and data table (`index.html`'s `KNOWN_ARCHITECTURES`, a
  by-hand copy of the same set — keep the two in sync). This replaced an
  earlier implementation where each pivot/legend/table only showed
  architectures that actually had nonzero data in view, which silently
  dropped a bucket like TPU or s390x entirely for any month/window where it
  happened to be zero, rather than showing it at zero like the legacy
  sheet's fixed row set did. The bars themselves are unaffected — a
  zero-value segment contributes no visible height either way — only the
  legend and the row sets (pivot tables, trend data table) changed.
  `x86_64 (Generic)`, a row in the legacy sheet's own architecture
  breakdown, has no corresponding entry anywhere in the current mapping
  table or codebase and is intentionally not reintroduced without further
  input on what it should represent (see "Mapping coverage checks" above).
- **The legend is split into labeled sections — CPU, GPU, OS, Other** —
  independently of the bars' fixed stack order: x86_64/ARM64 buckets plus
  s390x (CPU), then CUDA/ROCM/TPU/XPU (GPU compute platform), then
  Windows/macOS (the two OS-exception buckets — the default OS, Linux,
  isn't a separate bucket), then Other/N/A. Each section renders as its own
  row with a small caps group label and a divider above it, rather than a
  single flat re-ordered list, so the categories read as visually distinct
  groups, not just a sort order. Every group is always shown in full (see
  above) — a group is omitted only if it would be empty even at $0/0, which
  cannot currently happen since every group has at least one known
  architecture.
- **A data table sits below the chart**, listing the exact per-architecture,
  per-month figure (plus a bold Total row/column) for whichever metric and
  window is currently selected — added so a reader can read an exact number
  without hovering every bar segment, matching the legacy sheet's own
  table-plus-chart layout. The Runtime view's table carries a caption
  noting its figures are instance-hours, for the same reason as the
  Runtime-view caveat note above the chart. The table also carries
  **Location** and **Funded By** columns right after Architecture (blank in
  the Total row), matching the monthly report's Combined architecture
  table. These are fetched at runtime from
  `architecture_sources.json` (copied alongside `trend_snapshot.json` by
  `publish.py`) rather than folded into the snapshot itself or transcribed
  into `index.html` as a third hand-copied duplicate of the mapping data —
  see "Architecture sources: Location and Funded By" above. A missing file
  or a missing architecture key (e.g. one from `collectExtraArchKeys()`
  that the mapping table doesn't recognize at all) both degrade to "—"
  rather than breaking the chart.
- **Default view is a 12-month sliding window**, not all-time — supersedes
  an earlier decision to default to all-time, revised after the rendered
  chart got hard to read once enough months accumulated. A "Show all
  history" toggle switches to the full archive; there is no separate
  query-string-driven range picker for screenshots beyond this toggle.
- **The trend page carries the same "Data trust"/"Reproduction fidelity"
  disclaimer banner as each monthly report** (see "Data trust and caveats"
  above), so a reader landing on the trend page first sees the same
  estimate/ground-truth caveats before looking at any number. Report-page
  text (both the trend page and each monthly report) is written to stand on
  its own for a reader with no prior context on this project's legacy
  spreadsheet workflow — it should not assume familiarity with "the sheet,"
  "HUD's dashboard exports," or similar internal-only terms; that context
  belongs in this spec and in code comments, not in reader-facing copy.

## CI Metrics tab

A third tab, **CI Metrics**, sits next to Financials and Runtime on both the
trend page and each monthly report. It answers *what is contributing to the
increase in CI cost/runtime*: more work (PRs, contributors, jobs), more CI per
unit of work (hours or jobs per PR), outcomes and reruns (failed, cancelled and rerun jobs),
or a shift in mix (workflow, repo, trigger). The trend page shows the same
12-month window / "Show all history" as the other tabs; the monthly report
shows one month against the prior month. `#ci-metrics` on the trend page and
`?view=ci-metrics` on a monthly report select the tab directly.

**Sources** (all ClickHouse, `ReplacingMergeTree`, so every query uses
`FINAL` and the same UTC half-open month bound as the Runtime extract):

- `default.pull_request`: PRs opened/merged and distinct authors per repo.
  "Merged" is PRs opened in the month that were merged as of capture, so a
  month captured soon after it closes can show fewer merges than one
  captured later (months are immutable once snapshotted).
  `created_at` is a String there, so it is parsed before the month bound.
- `default.workflow_job`: jobs, runs, reruns (`run_attempt > 1`) and
  job-hours per repo and trigger event.
- `misc.runner_cost`: runtime hours per repo, workflow and job outcome. It
  starts a couple of months after the oldest report month; earlier months
  show **no hours** (null, drawn as a gap), never zero.

**Definitions.**

- *Contributors* are distinct PR authors, deduplicated across repos. Bots are
  excluded by `user.type = 'Bot'` plus a denylist of automation accounts that
  appear as ordinary users (`BOT_LOGINS` in `ci_metrics_extract.py`).
- *Aligned repos*: the default scope uses only repos present in every source
  that has rows for the month, so a ratio like hours-per-PR divides numbers
  describing the same repos. A source with no rows for the month (e.g.
  runtime before it begins) drops out of the intersection instead of emptying
  it. The page states the aligned repo count. Runtime from non-aligned repos
  appears only as an "Other repos" bar in the repo mix. A `pytorch/pytorch`
  filter narrows scope further, on both the trend page and the monthly
  report's tab (a "Repos" selector; `?scope=pytorch/pytorch` preselects it on
  the monthly report, whose "See this trend" link carries the selected scope and the month as
  `#ci-metrics?scope=<repo>&month=<YYYY-MM>`; the trend page selects that
  month, widening to all history if it is older than the 12-month window). This supersedes an earlier decision to offer the
  filter on the trend page only. The per-repo runtime table is not split by
  the filter, so the monthly report shows it only for all aligned repos.
  Because the aligned set shifts month to month (a repo enters or leaves
  one source's data), PR and contributor counts can move partly from scope
  change rather than activity; the growth chart indexes every series to one
  shared base month, and the appendix table shows a "Repos in scope" row.
- The trend page's "Outcomes & reruns" section (renamed from "Waste", which
  read as a judgment on the work) charts hours by outcome (with a "Hide success" checkbox to
  show only failed, cancelled, skipped and other hours) and the rerun
  rate. Conclusions `timed_out` and `startup_failure` count as failed; any other
  unrecognized conclusion goes to an explicit *other* bucket rather than
  being folded into skipped. *Failed + cancelled share* is failed + cancelled share of runtime hours; *rerun share* is
  rerun job-hours over job-hours.
- *Top movers* rank workflows by hours added versus the prior month. Only the
  top 100 workflows per scope per month are stored (the rest are summed as
  "other"), so a workflow that ranked below the cutoff last month can read as
  NEW.

**Chart interaction.** On all three trend-page tabs each month is a whole
column hit area: hovering anywhere in the column highlights it and shows a
tooltip (the stacked segment under the pointer, or every series for line
charts); clicking anywhere in it selects the month (CI Metrics) or opens that
month's report (Financials, Runtime). This supersedes click targets limited to
the bar segment or point itself.

**Hours, not dollars.** `runner_cost` records AMD cost as 0 and the FOCUS
billing export has no workflow dimension, so a per-workflow dollar view
could not reconcile with the Financials total. Hours are the one unit
comparable across owning accounts. They describe CI job records and will not
equal the Runtime tab's billed instance-hours. Trigger hours are summed from
job start/end timestamps (jobs without a valid pair are ignored), so they are
a little below the runtime-hour totals; the pages say so.

**Storage.** `data/ci_metrics_snapshot.json` is a sibling of
`trend_snapshot.json` (so neither schema churns the other), written by
`ci_reports/ci_metrics.py` with the same rules: each month captured once and
immutable, `schema_version` backfill, `--force` to recompute. The trend page
fetches it lazily on first opening the tab and shows "CI metrics not yet
published" if it is absent. `publish.py` copies it next to the trend
snapshot. Aggregation (`aggregate_month`) is a pure function covered by
synthetic-fixture tests in `tests/test_ci_metrics.py`.

**Not in v1.** Queue time and fleet size (`misc.queue_times_24h_stats`,
`misc.runner_fleet_count`) and pre-aggregated external-contributor counts
(`misc.external_contribution_stats`) are possible later additions.

## Open questions

- **Windows POC bucket access (IOIT-33).** Granting `ci-reports-read-only`
  in the Windows sandbox account is pending. Until it's applied, the first
  real extractor run with that bucket hasn't happened, so the per-account
  table hasn't been seen with real data. Once the `FOCUS_EXTRA_BUCKETS` field
  exists in 1Password, remove the Makefile's `2>/dev/null || true` fallback
  on its `op read`. The fallback only exists so `make focus` works before the
  field is created. After that it would turn a failed read into a silently
  missing account.

## Public-repo constraints

This file is committed and this repo is public. Per `AGENTS.md`: no real
cost figures, usage quantities, account IDs, bucket names, hostnames, or
credentials in this document, ever — including in future edits. Use
structural descriptions instead (as done above for the AMD multiplier
formula and the recomputation causes above). If a verification claim needs
a concrete number to be checkable, use a synthetic fixture (see
`tests/test_focus_extract.py`) rather than a real one — don't reach for an
uncommitted scratch file as a place to park real figures instead.
