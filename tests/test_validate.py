from __future__ import annotations

import numpy as np
import pytest

from chm3dep.validate import best_shift, edge_distance, metrics, sample_index


def test_metrics_sign_and_values() -> None:
    ours = np.array([10.0, 20.0, 30.0, np.nan])
    ref = np.array([12.0, 22.0, 32.0, 5.0])  # reference 2 m taller everywhere
    m = metrics(ours, ref)
    assert m.n == 3
    assert m.bias == pytest.approx(2.0)  # bias is reference minus ours
    assert m.mae == pytest.approx(2.0) and m.rmse == pytest.approx(2.0)
    assert m.r == pytest.approx(1.0)


def test_metrics_with_too_few_pairs() -> None:
    m = metrics(np.array([1.0, np.nan]), np.array([np.nan, 2.0]))
    assert m.n == 0 and np.isnan(m.rmse)


def test_edge_distance() -> None:
    chm = np.zeros((1, 11), dtype="float32")
    chm[0, 5:] = 20.0  # canopy starts at column 5
    d = edge_distance(chm, threshold=2.0)
    assert d[0, 5] == 1 and d[0, 10] > 0  # inside canopy: positive
    assert d[0, 4] == -1 and d[0, 0] == -5  # open ground: negative distance to canopy


def test_sample_index_is_reproducible() -> None:
    valid = np.ones((50, 50), dtype=bool)
    valid[:, :25] = False
    r1, c1 = sample_index(valid, 100, seed=1)
    r2, c2 = sample_index(valid, 100, seed=1)
    assert (r1 == r2).all() and (c1 == c2).all() and (c1 >= 25).all()
    r3, _ = sample_index(valid, 10_000, seed=1)
    assert r3.size == valid.sum()  # never more than the valid cells


def test_best_shift_finds_an_offset() -> None:
    rng = np.random.default_rng(0)
    ours = rng.uniform(0, 30, (60, 60)).astype("float32")
    ref = np.roll(ours, 2, axis=1)  # reference shifted 2 cells east
    dy, dx, rmse = best_shift(ours, ref, max_shift=3)
    assert (dy, dx) == (0, -2) and rmse == pytest.approx(0.0)
