"""Unit tests for the individual forecasting primitives in ``_forecast``."""

import numpy as np
import pytest

from eurodata._forecast import (
    _drift,
    _holt,
    _holt_winters,
    _linear,
    _log_linear,
    _seasonal_naive,
    _usable,
)


def test_drift_extends_the_average_step():
    y = np.array([1.0, 3.0, 5.0, 7.0])
    np.testing.assert_allclose(_drift(y, 3), [9.0, 11.0, 13.0])


def test_drift_single_point_is_flat():
    np.testing.assert_allclose(_drift(np.array([4.0]), 2), [4.0, 4.0])


def test_linear_recovers_an_exact_line():
    y = 2.0 * np.arange(6) + 1.0
    np.testing.assert_allclose(_linear(y, 2), [13.0, 15.0], atol=1e-9)


def test_log_linear_recovers_exponential_growth():
    y = 100.0 * 1.1 ** np.arange(8)
    expected = 100.0 * 1.1 ** np.arange(8, 11)
    np.testing.assert_allclose(_log_linear(y, 3), expected, rtol=1e-9)


def test_holt_follows_a_perfect_trend():
    y = 5.0 + 2.0 * np.arange(10)
    np.testing.assert_allclose(_holt(y, 3), [25.0, 27.0, 29.0], atol=1e-9)


def test_holt_constant_series_stays_constant():
    np.testing.assert_allclose(_holt(np.full(6, 3.5), 4), np.full(4, 3.5))


def test_seasonal_naive_repeats_the_last_season_without_history_for_drift():
    y = np.array([1.0, 2.0, 3.0, 4.0])
    np.testing.assert_allclose(_seasonal_naive(y, 6, 4), [1, 2, 3, 4, 1, 2])


def test_seasonal_naive_adds_drift_between_the_last_two_seasons():
    y = np.array([1.0, 2.0, 3.0, 4.0, 3.0, 4.0, 5.0, 6.0])  # season mean rises by 2
    out = _seasonal_naive(y, 8, 4)
    np.testing.assert_allclose(out, [5, 6, 7, 8, 7, 8, 9, 10])


def test_holt_winters_reproduces_a_pure_seasonal_pattern():
    pattern = np.array([10.0, 14.0, 8.0, 12.0])
    y = np.tile(pattern, 5)
    np.testing.assert_allclose(_holt_winters(y, 4, 4), pattern, atol=1e-9)


def test_holt_winters_forecast_length_and_phase():
    y = np.tile([1.0, 5.0, 2.0], 4)
    out = _holt_winters(y, 7, 3)
    assert out.shape == (7,)
    np.testing.assert_allclose(out[:3], out[3:6], atol=1e-9)


@pytest.mark.parametrize(
    ("values", "expected"),
    [([1.0, 2.0, 3.0], True), ([1.0, 0.0, 3.0], False), ([1.0, -2.0, 3.0], False)],
)
def test_log_linear_requires_strictly_positive_values(values, expected):
    assert _usable("log_linear", np.array(values), 1) is expected
