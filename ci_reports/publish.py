# SPDX-FileCopyrightText: 2026 The Linux Foundation
#
# SPDX-License-Identifier: Apache-2.0

"""Assembles the Cloudflare Workers Static Assets deploy directory: the
committable site shell (ci_reports/site/) plus the generated, gitignored
data (trend snapshot + one rendered report per month) it reads at runtime.

Kept as a separate build step rather than writing straight into
ci_reports/site/ so the shell's own source never gets mixed with generated
output that contains real cost figures -- ci_reports/site/ stays
committable code; data/site/ (this script's output) stays gitignored, same
as everything else under data/."""

import shutil
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SITE_SRC = REPO_ROOT / "ci_reports" / "site"
MAPPINGS_ROOT = REPO_ROOT / "ci_reports" / "mappings"
DATA_ROOT = REPO_ROOT / "data"
SITE_BUILD = DATA_ROOT / "site"


def publish(strict=False):
    """With strict=True (the GitHub Actions deploy), anything that would
    otherwise be skipped with a warning -- a month without report.html, or a
    missing CI metrics snapshot -- fails the publish, so an incomplete site
    is never deployed."""
    problems = []
    if SITE_BUILD.exists():
        shutil.rmtree(SITE_BUILD)
    shutil.copytree(SITE_SRC, SITE_BUILD)

    snapshot_path = DATA_ROOT / "trend_snapshot.json"
    if not snapshot_path.exists():
        print(
            "data/trend_snapshot.json not found -- run "
            "`python -m ci_reports.snapshot` first",
            file=sys.stderr,
        )
        sys.exit(1)
    shutil.copy(snapshot_path, SITE_BUILD / "trend_snapshot.json")

    # Fetched separately by the trend page's JS (not folded into
    # trend_snapshot.json, whose top-level keys are all treated as months) so
    # the Location/Funded By columns come from one source instead of a
    # second hand-copied duplicate of ci_reports/mappings/architecture_sources.json.
    shutil.copy(
        MAPPINGS_ROOT / "architecture_sources.json",
        SITE_BUILD / "architecture_sources.json",
    )

    # The CI Metrics tab's data, fetched lazily by the trend page the first
    # time that tab opens. Optional: without it the tab shows "not yet
    # published" instead of failing the whole publish.
    ci_metrics_path = DATA_ROOT / "ci_metrics_snapshot.json"
    if ci_metrics_path.exists():
        shutil.copy(ci_metrics_path, SITE_BUILD / "ci_metrics_snapshot.json")
    else:
        print(
            "data/ci_metrics_snapshot.json not found -- CI Metrics tab will "
            "show as unpublished (run `make ci-metrics-snapshot`)",
            file=sys.stderr,
        )
        problems.append("ci_metrics_snapshot.json missing")

    import json

    with open(snapshot_path) as f:
        snapshot = json.load(f)

    reports_dir = SITE_BUILD / "reports"
    reports_dir.mkdir()
    copied = 0
    for year_month in snapshot:
        report_path = DATA_ROOT / year_month / "report.html"
        if not report_path.exists():
            print(f"{year_month}: in snapshot but no report.html -- skipping", file=sys.stderr)
            problems.append(f"{year_month}: no report.html")
            continue
        month_dir = reports_dir / year_month
        month_dir.mkdir(parents=True)
        shutil.copy(report_path, month_dir / "index.html")
        copied += 1

    print(f"Published {copied} month report(s) to {SITE_BUILD}")

    from ci_reports.render import render_mappings_page

    mappings_dir = SITE_BUILD / "mappings"
    mappings_dir.mkdir()
    (mappings_dir / "index.html").write_text(render_mappings_page())
    print(f"Published mappings page to {mappings_dir}")

    if strict and problems:
        print(
            f"--strict: {len(problems)} problem(s), refusing to publish an incomplete site:",
            file=sys.stderr,
        )
        for problem in problems:
            print(f"  {problem}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    publish(strict="--strict" in sys.argv[1:])
