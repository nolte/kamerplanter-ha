"""Tank alerts and due maintenance, from HTTP answer to entity state."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.kamerplanter.const import DOMAIN
from custom_components.kamerplanter.helpers import normalize_maintenance

from .test_backend_contract import UNKNOWN_ROUTE, Backend, _entry

FAILED = (500, {})
MISSING = (404, UNKNOWN_ROUTE)
DUE_ROUTE = "tanks/maintenance/due"


def _alert(severity: str, **values: Any) -> dict[str, Any]:
    """Return an alert as the backend sends it, with its empty fields."""
    return {
        "type": "ph_out_of_range",
        "severity": severity,
        "message": "pH 4.0 below range",
        "value": 4.0,
        "limit": None,
        **values,
    }


def _due(tank: str, kind: str, days: float | None, **values: Any) -> dict[str, Any]:
    """Return a due maintenance as the backend sends it."""
    due = None
    if days is not None:
        due = (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()
    return {
        "tank_key": tank,
        "tank_name": "Tank",
        "schedule_key": f"{tank}-{kind}",
        "maintenance_type": kind,
        "next_due": due,
        "days_until": days,
        "status": "ok",
        "priority": "medium",
        **values,
    }


def _backend(**answers: Any) -> Backend:
    """Return a backend with one tank at a location and one without."""
    backend = Backend(
        sites=[{"key": "s1", "name": "Site"}],
        tanks=[
            {"key": "t1", "name": "Tank", "location_key": "l1", "volume_liters": 50},
            {"key": "t2", "name": "Spare", "volume_liters": 10},
        ],
    )
    backend.answers |= {
        "sites/s1/location-tree": (200, [{"key": "l1", "name": "Tent"}]),
        # A new object per request: the coordinator adds its data to it.
        "locations": lambda _params: (200, [{"key": "l1", "name": "Tent"}]),
        "tanks/t1/alerts": (200, []),
        "tanks/t2/alerts": (200, []),
        DUE_ROUTE: (200, []),
        **answers,
    }
    return backend


async def _setup(hass: HomeAssistant, backend: Backend) -> MockConfigEntry:
    entry = _entry()
    entry.add_to_hass(hass)
    hass.http = MagicMock(async_register_static_paths=AsyncMock())
    with (
        patch(
            "custom_components.kamerplanter.async_get_clientsession",
            return_value=backend,
        ),
        patch("homeassistant.setup.async_process_deps_reqs"),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


def _state(hass: HomeAssistant, entry: MockConfigEntry, name: str) -> State | None:
    """Return the state of ``<tank>_problem`` or ``<tank>_next_maintenance``."""
    platform, suffix = (
        ("binary_sensor", f"tank_{name}")
        if name.endswith("_problem")
        else ("sensor", name)
    )
    entity_id = er.async_get(hass).async_get_entity_id(
        platform, DOMAIN, f"{entry.entry_id}_kp_{suffix}"
    )
    return hass.states.get(entity_id) if entity_id else None


async def _poll(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await entry.runtime_data.coordinators["locations"].async_refresh()
    await hass.async_block_till_done()


async def test_alerts_right_after_setup(hass: HomeAssistant) -> None:
    alerts = [_alert("medium"), _alert("critical", limit=5.5), _alert("high")]
    backend = _backend(**{"tanks/t1/alerts": (200, alerts)})
    entry = await _setup(hass, backend)

    problem = _state(hass, entry, "t1_problem")
    assert problem.state == "on"
    assert problem.attributes["device_class"] == "problem"
    assert problem.attributes["highest_severity"] == "critical"
    assert len(problem.attributes["alerts"]) == 3
    assert problem.attributes["alerts"][1]["limit"] == 5.5
    assert "limit" not in problem.attributes["alerts"][0]

    calm = _state(hass, entry, "t2_problem")
    assert calm.state == "off"
    assert calm.attributes["highest_severity"] is None
    assert calm.attributes["alerts"] == []
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_alerts_follow_the_backend(hass: HomeAssistant, caplog: Any) -> None:
    """Changed alerts reach the entity, and a failed read is never "no problem"."""
    backend = _backend()
    entry = await _setup(hass, backend)
    assert _state(hass, entry, "t1_problem").state == "off"

    backend.answers["tanks/t1/alerts"] = (200, [_alert("high")])
    await _poll(hass, entry)
    assert _state(hass, entry, "t1_problem").state == "on"

    for answer in (FAILED, (200, None)):
        backend.answers["tanks/t1/alerts"] = answer
        await _poll(hass, entry)
        assert _state(hass, entry, "t1_problem").state == "unavailable"
        assert _state(hass, entry, "t2_problem").state == "off"
    assert caplog.text.count("Could not read the alerts of tank t1") == 1

    backend.answers["tanks/t1/alerts"] = (200, [])
    await _poll(hass, entry)
    assert _state(hass, entry, "t1_problem").state == "off"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_next_maintenance_is_the_earliest_date(hass: HomeAssistant) -> None:
    dues = [
        _due("t1", "cleaning", 20),
        _due("t1", "water_change", -3, status="overdue", priority="high"),
        _due("t1", "calibration", None, status="never_performed"),
        _due("t2", "cleaning", 5),
    ]
    backend = _backend(**{DUE_ROUTE: (200, dues)})
    entry = await _setup(hass, backend)

    overdue = _state(hass, entry, "t1_next_maintenance")
    due = datetime.fromisoformat(dues[1]["next_due"])
    assert datetime.fromisoformat(overdue.state) == due.replace(microsecond=0)
    assert overdue.attributes["device_class"] == "timestamp"
    assert overdue.attributes["maintenance_type"] == "water_change"
    assert overdue.attributes["status"] == "overdue"
    assert overdue.attributes["days_until"] == -3
    assert overdue.attributes["priority"] == "high"
    assert overdue.attributes["never_performed"] == ["calibration"]
    other = _state(hass, entry, "t2_next_maintenance")
    assert other.attributes["maintenance_type"] == "cleaning"
    # One request for all tanks.
    assert [path for path, _ in backend.requests].count(DUE_ROUTE) == 1

    backend.answers[DUE_ROUTE] = FAILED
    await _poll(hass, entry)
    assert _state(hass, entry, "t1_next_maintenance").state == "unavailable"
    assert _state(hass, entry, "t1_problem").state == "off"
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("days", [None, 0])
async def test_maintenance_never_performed_has_no_date(
    hass: HomeAssistant, days: int | None
) -> None:
    """Backends up to 0.6.1 send the time of the request as its date."""
    status = "never_performed" if days is None else "due_soon"

    def answer(_params: Any) -> Any:
        return 200, [_due("t1", "cleaning", days, status=status)]

    entry = await _setup(hass, _backend(**{DUE_ROUTE: answer}))

    never = _state(hass, entry, "t1_next_maintenance")
    assert never.state == "unknown"
    assert never.attributes["maintenance_type"] == "cleaning"
    assert never.attributes["status"] == "never_performed"
    assert never.attributes["days_until"] is None
    # A tank without a schedule.
    assert _state(hass, entry, "t2_next_maintenance").state == "unknown"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_date_without_offset_is_utc(hass: HomeAssistant) -> None:
    due = _due("t1", "cleaning", 1, next_due="2026-03-01T08:00:00")
    entry = await _setup(hass, _backend(**{DUE_ROUTE: (200, [due])}))
    state = _state(hass, entry, "t1_next_maintenance")
    assert state.state == "2026-03-01T08:00:00+00:00"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_backend_without_the_routes(hass: HomeAssistant, caplog: Any) -> None:
    """No entities, no log entry, and no request with every update."""
    routes = ("tanks/t1/alerts", "tanks/t2/alerts", DUE_ROUTE)
    backend = _backend(**dict.fromkeys(routes, MISSING))
    entry = await _setup(hass, backend)
    await _poll(hass, entry)

    for key in ("t1", "t2"):
        assert _state(hass, entry, f"{key}_problem") is None
        assert _state(hass, entry, f"{key}_next_maintenance") is None
    assert _state(hass, entry, "t1_volume").state == "50"
    requested = [path for path, _ in backend.requests]
    # The second tank is not asked for once the first proved the route missing.
    assert [requested.count(route) for route in routes] == [1, 0, 1]
    assert "Could not read the alerts" not in caplog.text
    assert "Could not read the due" not in caplog.text
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_unpublished_tanks_cost_no_request(hass: HomeAssistant) -> None:
    backend = _backend(
        **{"ha-publish/enabled-keys/tank": (200, {"entity_keys": ["t2"]})}
    )
    entry = await _setup(hass, backend)
    requested = [path for path, _ in backend.requests]
    assert "tanks/t1/alerts" not in requested
    assert "tanks/t2/alerts" in requested

    backend.answers["ha-publish/enabled-keys/tank"] = (200, {"entity_keys": []})
    backend.requests.clear()
    await _poll(hass, entry)
    assert DUE_ROUTE not in [path for path, _ in backend.requests]
    assert _state(hass, entry, "t2_problem") is None
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_measured_values_keep_their_precision(hass: HomeAssistant) -> None:
    """Rounded like an age, pH 5.47 would sit on its own limit."""
    alert = _alert("medium", value=5.47, limit=5.5)
    entry = await _setup(hass, _backend(**{"tanks/t1/alerts": (200, [alert])}))

    [shown] = _state(hass, entry, "t1_problem").attributes["alerts"]
    assert shown["value"] == 5.47
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_growing_values_are_no_change(hass: HomeAssistant) -> None:
    """The age of the solution and the days until a date move with every read."""
    reads = 0

    def alerts(_params: Any) -> Any:
        nonlocal reads
        reads += 1
        age = 12.31 + reads * 0.0035  # 5 minutes
        message = f"Solution age {age:.1f}d exceeds mineral limit 10.0d"
        return 200, [_alert("medium", type="solution_age", value=age, message=message)]

    def due(_params: Any) -> Any:
        # Only the later step crosses a rounding boundary.
        return 200, [
            _due("t1", "cleaning", 3, next_due="2099-01-01T00:00:00+00:00"),
            _due(
                "t1", "filter_change", 9 - reads / 10, next_due="2099-02-01T00:00:00Z"
            ),
        ]

    backend = _backend(**{"tanks/t1/alerts": alerts, DUE_ROUTE: due})
    entry = await _setup(hass, backend)
    before = _state(hass, entry, "t1_problem")
    assert before.attributes["alerts"][0]["value"] == 12.3
    notified = MagicMock()
    entry.runtime_data.coordinators["locations"].async_add_listener(notified)

    for _ in range(3):
        await _poll(hass, entry)

    assert reads == 4
    notified.assert_not_called()
    assert _state(hass, entry, "t1_problem").last_reported == before.last_reported
    assert await hass.config_entries.async_unload(entry.entry_id)


NOW = datetime(2026, 5, 5, 9, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    ("offset", "values", "never"),
    [
        (timedelta(minutes=-4), {}, True),
        (timedelta(minutes=4), {}, True),
        (timedelta(minutes=-6), {}, False),
        (timedelta(minutes=6), {}, False),
        (timedelta(0), {"status": "overdue"}, False),
        (timedelta(0), {"days_until": 0.1}, False),
        (timedelta(days=2), {"days_until": 2.0}, False),
    ],
)
def test_time_of_the_request_is_no_date(
    offset: timedelta, values: dict[str, Any], never: bool
) -> None:
    """Also when the clocks differ, and without touching a real date."""
    sent = {"next_due": (NOW + offset).isoformat(), "days_until": 0.0}
    step = {"tank_key": "t1", "schedule_key": "s", "status": "due_soon", **sent}
    step |= values
    original = dict(step)
    normalize_maintenance([step], NOW, set())
    assert (step["status"] == "never_performed") is never
    if never:
        assert step["next_due"] is None
        assert step["days_until"] is None
    else:
        assert step == original


async def test_real_date_stays_when_it_comes_due(hass: HomeAssistant) -> None:
    """It was in the previous answer already, unlike the time of a request."""
    due = _due("t1", "cleaning", 0.04, days_until=0.1, status="due_soon")
    backend = _backend(**{DUE_ROUTE: lambda _params: (200, [dict(due)])})
    entry = await _setup(hass, backend)
    due["next_due"] = (datetime.now(timezone.utc) + timedelta(minutes=2)).isoformat()
    due["days_until"] = 0.1
    await _poll(hass, entry)
    due["days_until"] = 0.0
    for _ in range(2):
        await _poll(hass, entry)
        state = _state(hass, entry, "t1_next_maintenance")
        assert state.state != "unknown"
        assert state.attributes["status"] == "due_soon"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_hanging_alerts_leave_the_locations_available(
    hass: HomeAssistant,
) -> None:
    """Even when giving up takes longer than the budget of the other reads."""
    entry = await _setup(hass, _backend())
    coordinator = entry.runtime_data.coordinators["locations"]

    async def hang(_key: str) -> Any:
        await asyncio.Event().wait()

    short = SimpleNamespace(
        gather=asyncio.gather,
        timeout=lambda seconds: asyncio.timeout({30: 0.2, 10: 0.4}[seconds]),
    )
    with (
        patch("custom_components.kamerplanter.coordinator.asyncio", short),
        patch.object(coordinator.api, "async_get_tank_alerts", hang),
    ):
        await _poll(hass, entry)

    assert coordinator.last_update_success
    assert _state(hass, entry, "l1_location_type").state != "unavailable"
    assert _state(hass, entry, "t1_volume").state == "50"
    assert _state(hass, entry, "t1_problem").state == "unavailable"
    assert await hass.config_entries.async_unload(entry.entry_id)
