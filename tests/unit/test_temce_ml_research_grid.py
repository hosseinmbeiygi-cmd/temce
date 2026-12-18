"""Regression tests for the offline TEMCE research gate."""
import runpy
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def grid():
    import sys

    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        return runpy.run_path(str(ROOT / "scripts/temce_ml_research_grid_20261208.py"))
    finally:
        sys.path.pop(0)


def test_grid_has_2304_distinct_cases(grid):
    assert len(grid["HORIZONS"]) * len(grid["SETS"]) * len(grid["MODELS"]) * len(grid["POLICIES"]) == 2304
    assert all(leave <= enter for enter, leave in grid["POLICIES"])


def test_partitions_purge_labels_hitting_both_boundaries(grid):
    frame = pd.DataFrame({"x": [1., 1., 1., 1., 1., float("nan")],
                          "date": ["2026-05-01", "2026-06-30", "2026-07-01",
                                   "2026-12-04", "2026-12-05", "2026-07-05"],
                          "outcome5": ["2026-05-08", "2026-07-01", "2026-07-08",
                                       "2026-12-08", None, "2026-07-12"]})
    train, score = grid["partitions"](frame, ["x"], 5, "2026-07-01", "2026-12-08")
    assert train.tolist() == [True, False, False, False, False, False]
    assert score.tolist() == [False, False, True, False, False, False]


def test_hysteresis_holds_on_missing_signal_without_looking_forward(grid):
    p = np.array([.4, .59, .51, np.nan, .46, .53, .61])
    expected = [False, True, True, True, False, False, True]
    assert grid["positions"](p, .56, .48).tolist() == expected
    assert grid["positions"](p[:4], .56, .48).tolist() == expected[:4]


def test_proxy_next_open_excludes_signal_day_gap_and_charges_costs(grid):
    frame = pd.DataFrame({"open": [100., 200., 202., 204.], "execution_status": ["tradable"] * 4})
    signal = np.array([True, False, False, False])
    assert grid["proxy"](frame, signal, (0., 0., 0., 1)) == pytest.approx(.7)
    assert grid["proxy"](frame, signal, (.01, .01, 15., 1)) < .7
    assert grid["proxy"](frame, signal, (0., 0., 0., 2)) == pytest.approx(100 * .7 * (204 / 202 - 1))
    frame.loc[1, "execution_status"] = "unknown"
    assert grid["proxy"](frame, signal, (0., 0., 0., 1)) == 0



def test_numpy_proxy_counts_are_json_serializable(grid, tmp_path):
    base, stress = grid["BASE"], grid["STRESS"]
    fold = {"auc": .51, "balanced_accuracy": .51, "scores": {
        s: {"ml": np.float64(.8), "hold": np.float64(.6), "momentum": np.float64(.5)}
        for s in (base, stress)}}
    report = grid["aggregate"]([fold], False)
    assert type(report[base]["beat_hold"]) is int
    output = tmp_path / "grid.json"
    grid["dump"](output, report)
    assert output.stat().st_size > 0
    with pytest.raises(FileExistsError):
        grid["dump"](output, report)
