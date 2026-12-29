# SPDX-FileCopyrightText: 2026 The Linux Foundation
#
# SPDX-License-Identifier: Apache-2.0

"""Checks publish()'s --strict gate, which the GitHub Actions deploy relies
on: a month in the trend snapshot without a rendered report, or a missing
CI metrics snapshot, only warns by default but fails the publish under
strict, so an incomplete site is never deployed.

Uses a temporary data/ directory with placeholder files; no real cost or
usage data is involved."""

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ci_reports import publish, render

MONTHS = ("2099-01", "2099-02")


def build_data_root(root, with_reports, with_ci_metrics):
    (root / "trend_snapshot.json").write_text(json.dumps({m: {} for m in MONTHS}))
    if with_ci_metrics:
        (root / "ci_metrics_snapshot.json").write_text("{}")
    for month in with_reports:
        (root / month).mkdir()
        (root / month / "report.html").write_text("<html></html>")


def run_publish(with_reports, with_ci_metrics, strict):
    """Runs publish() against a throwaway data/ and returns its exit code
    (0 when it returns normally)."""
    originals = (publish.DATA_ROOT, publish.SITE_BUILD, render.DATA_ROOT)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        build_data_root(root, with_reports, with_ci_metrics)
        publish.DATA_ROOT = root
        publish.SITE_BUILD = root / "site"
        # The mappings page scans data/ for months; point it at the same
        # throwaway directory (no focus_totals.json, so no months found).
        render.DATA_ROOT = root
        try:
            publish.publish(strict=strict)
            return 0
        except SystemExit as e:
            return e.code
        finally:
            publish.DATA_ROOT, publish.SITE_BUILD, render.DATA_ROOT = originals


def test_complete_site_passes_strict():
    assert run_publish(MONTHS, with_ci_metrics=True, strict=True) == 0


def test_missing_report_fails_only_under_strict():
    assert run_publish(MONTHS[:1], with_ci_metrics=True, strict=False) == 0
    assert run_publish(MONTHS[:1], with_ci_metrics=True, strict=True) == 1


def test_missing_ci_metrics_fails_only_under_strict():
    assert run_publish(MONTHS, with_ci_metrics=False, strict=False) == 0
    assert run_publish(MONTHS, with_ci_metrics=False, strict=True) == 1


if __name__ == "__main__":
    test_complete_site_passes_strict()
    test_missing_report_fails_only_under_strict()
    test_missing_ci_metrics_fails_only_under_strict()
    print("test_publish_strict: all checks passed")
