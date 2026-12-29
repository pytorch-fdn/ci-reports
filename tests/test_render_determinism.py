# SPDX-FileCopyrightText: 2026 The Linux Foundation
#
# SPDX-License-Identifier: Apache-2.0

"""Checks that render_pivot_table() orders rows the same way on every run:
by value, highest first, with ties broken by name. Row keys often come from
a set, whose iteration order changes between Python processes, so without
the tie-break two builds from the same data produced different HTML.

Uses synthetic round numbers only."""

import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ci_reports.render import render_pivot_table

TOTALS = {"CUDA": 30.0, "ROCM": 10.0, "TPU": 0.0, "s390x": 0.0, "macOS": 0.0, "ARM64": 0.0}
EXPECTED_ORDER = ["CUDA", "ROCM", "ARM64", "TPU", "macOS", "s390x"]


def row_order(html):
    """The table's row keys in the order they appear in the HTML."""
    return sorted(TOTALS, key=lambda key: html.index(f"<td>{key}</td>"))


def test_ties_break_by_name_regardless_of_input_order():
    keys = list(TOTALS)
    for seed in range(20):
        random.Random(seed).shuffle(keys)
        html = render_pivot_table("T", "Architecture", TOTALS, sum(TOTALS.values()), set(keys))
        assert row_order(html) == EXPECTED_ORDER, (seed, row_order(html))


if __name__ == "__main__":
    test_ties_break_by_name_regardless_of_input_order()
    print("test_render_determinism: all checks passed")
