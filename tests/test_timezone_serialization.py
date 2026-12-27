"""UTC storage / timezone-aware API serialization regressions.

MongoDB (through PyMongo's default settings) returns BSON datetimes as
naive UTC values. API response models must therefore emit an explicit
UTC designator rather than a bare ISO string, which browsers would
otherwise interpret as local time.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional

import pytest

from backend.agent import AgentKeyResponse
from backend.analytics import CheckHistoryItem
from backend.api_utils import ApiModel, as_utc
from backend.dashboard import DashboardMonitor, DashboardResponse, LatencyBucket, RecentIncident
from backend.incidents import IncidentResponse
from backend.intelligence import AgentMetricsItem
from backend.status import PublicIncident, PublicMonitor, PublicRecovery, PublicStatusResponse

IST = timezone(timedelta(hours=5, minutes=30))
NAIVE_UTC = datetime(2026, 1, 1, 0, 0, 0)
AWARE_UTC = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
EXPECTED_UTC_ISO = "2026-01-01T00:00:00Z"


class _Sample(ApiModel):
    at: Optional[datetime] = None
    label: str = "sample"


def _json(model: ApiModel) -> dict:
    return model.model_dump(mode="json")


def test_naive_utc_values_get_an_explicit_utc_suffix() -> None:
    assert _json(_Sample(at=NAIVE_UTC))["at"] == EXPECTED_UTC_ISO


def test_aware_utc_values_are_not_double_converted() -> None:
    assert _json(_Sample(at=AWARE_UTC))["at"] == EXPECTED_UTC_ISO


def test_explicit_zero_offset_and_z_strings_round_trip() -> None:
    assert _json(_Sample(at="2026-01-01T00:00:00+00:00"))["at"] == EXPECTED_UTC_ISO
    assert _json(_Sample(at="2026-01-01T00:00:00Z"))["at"] == EXPECTED_UTC_ISO


def test_non_utc_offsets_preserve_the_instant() -> None:
    value = datetime(2026, 1, 1, 5, 30, tzinfo=IST)
    assert _json(_Sample(at=value))["at"] == EXPECTED_UTC_ISO


def test_none_and_non_datetime_fields_are_unchanged() -> None:
    payload = _json(_Sample(at=None))
    assert payload["at"] is None
    assert payload["label"] == "sample"


def test_as_utc_legacy_convention_is_utc() -> None:
    assert as_utc(NAIVE_UTC) == AWARE_UTC
    assert as_utc(AWARE_UTC) == AWARE_UTC
    assert as_utc(datetime(2026, 1, 1, 5, 30, tzinfo=IST)) == AWARE_UTC
    assert as_utc("2026-01-01") is None


def test_incident_response_serializes_naive_mongo_values_as_utc() -> None:
    response = IncidentResponse(
        id="i1",
        monitor_id="m1",
        status="OPEN",
        start_time=NAIVE_UTC,
        created_at=NAIVE_UTC,
    )
    payload = _json(response)
    assert payload["start_time"] == EXPECTED_UTC_ISO
    assert payload["created_at"] == EXPECTED_UTC_ISO
    assert payload["end_time"] is None


def test_dashboard_nested_timestamps_are_utc() -> None:
    response = DashboardResponse(
        total_monitors=1,
        operational_monitors=1,
        down_monitors=0,
        paused_monitors=0,
        average_response_latency_ms=None,
        overall_uptime_percentage=None,
        recent_incidents=[RecentIncident(id="i1", monitor_id="m1", status="OPEN", start_time=NAIVE_UTC)],
        monitors=[DashboardMonitor(id="m1", name="API", url="https://example.com", status="UP", last_checked_at=NAIVE_UTC)],
        latency_chart=[LatencyBucket(bucket=AWARE_UTC)],
    )
    payload = _json(response)
    assert payload["recent_incidents"][0]["start_time"] == EXPECTED_UTC_ISO
    assert payload["monitors"][0]["last_checked_at"] == EXPECTED_UTC_ISO
    assert payload["latency_chart"][0]["bucket"] == EXPECTED_UTC_ISO


def test_public_status_nested_timestamps_are_utc() -> None:
    response = PublicStatusResponse(
        username="alice",
        window="24h",
        monitors=[
            PublicMonitor(
                id="m1",
                name="API",
                url="https://example.com",
                status="DOWN",
                uptime_percentage=None,
                active_incidents=[PublicIncident(id="i1", start_time=NAIVE_UTC)],
                latest_recovery=PublicRecovery(incident_id="i0", end_time=NAIVE_UTC),
            )
        ],
    )
    payload = _json(response)
    assert payload["monitors"][0]["active_incidents"][0]["start_time"] == EXPECTED_UTC_ISO
    assert payload["monitors"][0]["latest_recovery"]["end_time"] == EXPECTED_UTC_ISO


def test_check_history_and_agent_metrics_are_utc() -> None:
    check = CheckHistoryItem(id="c1", monitor_id="m1", checked_at=NAIVE_UTC, is_failure=False)
    metric = AgentMetricsItem(recorded_at=NAIVE_UTC)
    key = AgentKeyResponse(monitor_id="m1", agent_key="pgagent_x", key_created_at=NAIVE_UTC)
    assert _json(check)["checked_at"] == EXPECTED_UTC_ISO
    assert _json(metric)["recorded_at"] == EXPECTED_UTC_ISO
    assert _json(key)["key_created_at"] == EXPECTED_UTC_ISO


@pytest.mark.parametrize(
    "value",
    [
        datetime(2026, 1, 1, 0, 0, 0),
        datetime(2026, 1, 1, 5, 30, 0, tzinfo=IST),
        datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc),
    ],
)
def test_every_input_form_serializes_to_the_same_instant(value: datetime) -> None:
    assert _json(_Sample(at=value))["at"] == EXPECTED_UTC_ISO
