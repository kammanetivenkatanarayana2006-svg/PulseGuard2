"""Predictor foundation tests (pure functions, no I/O)."""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

import pytest

from backend.predictor import (
    analyze_cpu,
    analyze_latency,
    analyze_metric,
    calculate_mean,
    calculate_standard_deviation,
    calculate_velocity,
    calculate_z_score,
    detect_consecutive_trend,
    estimate_minutes_to_threshold,
)


def test_insufficient_data():
    result = analyze_latency([100.0, 110.0, 120.0], threshold_ms=500.0)
    assert result.status == "insufficient_data"
    assert result.confidence == 0.0
    assert result.estimated_minutes_to_threshold is None
    assert result.to_dict()["status"] == "insufficient_data"


def test_missing_and_invalid_values_are_ignored():
    samples = [100.0] * 12 + [None, float("nan"), float("inf"), "bad"]
    result = analyze_metric("m", samples, threshold=1000.0)
    assert result.status == "normal"
    assert result.current_value == 100.0


def test_normal_stable_metrics():
    result = analyze_latency([100.0] * 20, threshold_ms=500.0)
    assert result.status == "normal"
    assert result.standard_deviation == 0.0
    assert result.z_score == 0.0
    assert result.velocity_per_minute == 0.0
    assert result.estimated_minutes_to_threshold is None


def test_zero_variance_helpers():
    assert calculate_mean([5, 5, 5]) == 5.0
    assert calculate_standard_deviation([5, 5, 5]) == 0.0
    assert calculate_z_score(999.0, 5.0, 0.0) == 0.0
    assert calculate_mean([]) is None


def test_sudden_anomaly():
    samples = [100.0] * 20 + [1000.0]
    result = analyze_metric("m", samples, threshold=5000.0, min_samples=10)
    assert result.status == "anomaly"
    assert abs(result.z_score) >= 3.0


def test_increasing_trend_approaches_threshold():
    samples = [float(100 + 10 * i) for i in range(20)]
    result = analyze_latency(samples, threshold_ms=500.0)
    assert result.status == "threshold_approaching"
    assert result.velocity_per_minute == pytest.approx(10.0)
    assert result.estimated_minutes_to_threshold is not None
    assert result.estimated_minutes_to_threshold > 0
    assert detect_consecutive_trend(samples) == 19


def test_decreasing_trend_never_negative_eta():
    samples = [float(500 - 10 * i) for i in range(20)]
    result = analyze_latency(samples, threshold_ms=900.0)
    assert result.velocity_per_minute < 0
    assert result.estimated_minutes_to_threshold is None
    assert result.status == "normal"


def test_zero_velocity_no_eta():
    assert estimate_minutes_to_threshold(100.0, 0.0, 500.0) is None
    assert estimate_minutes_to_threshold(100.0, -5.0, 500.0) is None
    assert estimate_minutes_to_threshold(100.0, None, 500.0) is None
    assert estimate_minutes_to_threshold(600.0, 5.0, 500.0) == 0.0


def test_threshold_already_breached_eta_zero():
    samples = [100.0] * 10 + [600.0]
    result = analyze_latency(samples, threshold_ms=500.0)
    assert result.estimated_minutes_to_threshold == 0.0
    assert result.status == "threshold_approaching"
    assert "at or above" in result.reasons[0]


def test_velocity_with_timestamps():
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    samples = [(start + timedelta(minutes=i), float(10 * i)) for i in range(11)]
    assert calculate_velocity(samples) == pytest.approx(10.0)
    assert calculate_velocity([1.0]) is None
    assert calculate_velocity([]) is None


def test_cpu_and_ram_resource_wrappers():
    cpu = analyze_cpu([float(i) for i in range(20)], threshold_percent=90.0)
    assert cpu.metric == "cpu_percent"
    assert cpu.status in {"threshold_approaching", "degrading", "normal", "anomaly"}
    with pytest.raises(ValueError):
        analyze_metric("cpu_percent", [1.0] * 20, threshold=float("inf"))


def test_confidence_is_heuristic_not_one_for_tiny_samples():
    result = analyze_latency([100.0] * 10, threshold_ms=900.0)
    assert 0.0 < result.confidence <= 0.9
    assert math.isfinite(result.confidence)
