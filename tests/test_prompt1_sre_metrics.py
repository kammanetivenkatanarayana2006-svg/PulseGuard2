"""SRE metrics foundation tests: Apdex, error budget, MTTR."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from backend.sre_metrics import (
    apdex_from_check_samples,
    calculate_apdex,
    calculate_error_budget,
    calculate_mttr,
    downtime_from_daily_stats,
    error_budget_from_daily_stats,
    utc_month_bounds,
)


def test_apdex_boundaries():
    # T=200: 200 satisfied, 800 tolerating (<=4T), 801 frustrated.
    result = calculate_apdex([200, 800, 801, 50], target_ms=200)
    assert (result.satisfied, result.tolerating, result.frustrated) == (2, 1, 1)
    assert result.score == pytest.approx((2 + 0.5) / 4)


def test_apdex_empty_is_none():
    result = calculate_apdex([], target_ms=200)
    assert result.score is None
    assert result.total == 0
    assert calculate_apdex([None, float("nan")], target_ms=200).score is None


def test_apdex_invalid_target():
    with pytest.raises(ValueError):
        calculate_apdex([1], target_ms=0)


def test_apdex_failed_checks_count_frustrated():
    result = apdex_from_check_samples(
        [
            {"latency_ms": 50, "is_failure": False},
            {"latency_ms": None, "is_failure": True},
            (100, False),
        ],
        target_ms=200,
    )
    assert result.total == 3
    assert result.frustrated == 1
    assert result.score == pytest.approx(2 / 3)


def test_error_budget_999_february_2026():
    result = calculate_error_budget(
        sla_percent=99.9, measured_downtime_seconds=100, year=2026, month=2
    )
    assert result.period_seconds == 28 * 86400
    assert result.allowed_downtime_seconds == pytest.approx(2419.2)
    assert result.remaining_seconds == pytest.approx(2319.2)
    assert result.status == "within_budget"
    assert result.period_start.isoformat().startswith("2026-02-01")


def test_error_budget_exceeded_and_exhausted():
    exceeded = calculate_error_budget(
        measured_downtime_seconds=3000, year=2026, month=2
    )
    assert exceeded.status == "exceeded"
    assert exceeded.remaining_seconds < 0
    exact = calculate_error_budget(
        measured_downtime_seconds=exceeded.allowed_downtime_seconds,
        year=2026,
        month=2,
    )
    assert exact.remaining_seconds == pytest.approx(0.0)
    assert exact.status == "exhausted"


def test_error_budget_no_data_is_insufficient_not_zero():
    result = calculate_error_budget(year=2026, month=1)
    assert result.status == "insufficient_data"
    assert result.measured_downtime_seconds is None
    assert result.remaining_seconds is None
    assert result.downtime_basis == "none"


def test_utc_month_bounds():
    start, end = utc_month_bounds(2026, 1)
    assert start == datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert end == datetime(2026, 2, 1, tzinfo=timezone.utc)
    leap_start, leap_end = utc_month_bounds(2024, 2)
    assert (leap_end - leap_start).days == 29
    with pytest.raises(ValueError):
        utc_month_bounds(2026, 13)


def test_daily_stats_downtime_and_basis():
    rows = [
        {"date": datetime(2026, 2, 1, tzinfo=timezone.utc), "downtime_seconds": 60},
        {"date": datetime(2026, 2, 15, tzinfo=timezone.utc), "downtime_seconds": 40},
        {"date": datetime(2026, 3, 1, tzinfo=timezone.utc), "downtime_seconds": 999},
    ]
    start, end = utc_month_bounds(2026, 2)
    assert downtime_from_daily_stats(rows, period_start=start, period_end=end) == 100
    assert downtime_from_daily_stats([], period_start=start, period_end=end) is None
    budget = error_budget_from_daily_stats(rows, year=2026, month=2)
    assert budget.measured_downtime_seconds == 100
    assert budget.downtime_basis == "daily_aggregates"


def test_mttr_empty_and_nonempty():
    assert calculate_mttr([]).mean_seconds is None
    assert calculate_mttr([]).count == 0
    result = calculate_mttr(
        [
            {"status": "RESOLVED", "downtime_seconds": 60},
            {"status": "RESOLVED", "downtime_seconds": 120},
            {"status": "OPEN", "downtime_seconds": 9999},
            {"status": "RESOLVED", "downtime_seconds": None},
        ]
    )
    assert result.count == 2
    assert result.mean_seconds == pytest.approx(90.0)


def test_mttr_window_filters_on_resolved_at():
    incidents = [
        {
            "status": "RESOLVED",
            "downtime_seconds": 10,
            "resolved_at": datetime(2026, 1, 5, tzinfo=timezone.utc),
        },
        {
            "status": "RESOLVED",
            "downtime_seconds": 1000,
            "resolved_at": datetime(2026, 3, 5, tzinfo=timezone.utc),
        },
    ]
    result = calculate_mttr(
        incidents,
        window_start=datetime(2026, 1, 1, tzinfo=timezone.utc),
        window_end=datetime(2026, 2, 1, tzinfo=timezone.utc),
    )
    assert result.count == 1
    assert result.mean_seconds == pytest.approx(10.0)
