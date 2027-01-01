"""The nutrient plan week: which entry it selects and what the backend is asked for."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.kamerplanter.const import DOMAIN
from custom_components.kamerplanter.coordinator import (
    KamerplanterLocationCoordinator,
    KamerplanterPlantCoordinator,
    KamerplanterRunCoordinator,
)
from custom_components.kamerplanter.helpers import (
    phase_entry_for_week,
    phase_entry_weeks,
    resolve_plan_volume,
)
from custom_components.kamerplanter.sensor import (
    PlantChannelSensor,
    PlantPhaseTimelineSensor,
    RunChannelSensor,
)

from .test_backend_contract import UNKNOWN_ROUTE, Backend, _api, _entry


def _phase(order: int, name: str, start: int, end: int) -> dict[str, Any]:
    return {
        "key": f"e{order}",
        "phase_name": name,
        "sequence_order": order,
        "week_start": start,
        "week_end": end,
        "delivery_channels": [
            {
                "channel_id": "drench",
                "method_params": {"volume_per_feeding_liters": float(order)},
            }
        ],
    }


# Week 8 lies in a gap, germination is a single week.
PLAN = [
    _phase(1, "germination", 1, 1),
    _phase(2, "seedling", 2, 4),
    _phase(3, "vegetative", 5, 7),
    _phase(4, "flowering", 9, 12),
]
# Neighbouring phases share their boundary week, as in part of the seed data.
SHARED = [_phase(1, "seedling", 1, 4), _phase(2, "vegetative", 4, 8)]


DOSAGES = [{"product_name": "CalMag", "ml_per_liter": 0.5}]


def _days_ago(days: int) -> str:
    return (datetime.now(tz=timezone.utc) - timedelta(days=days)).isoformat()


# --- helpers -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("week", "expected"),
    [
        (1, "e1"),  # single-week entry
        (2, "e2"),  # first week of an entry
        (4, "e2"),  # last week of an entry
        (5, "e3"),
        (8, None),  # gap
        (12, "e4"),
        (13, None),  # past the end of the plan
    ],
)
def test_phase_entry_for_week(week: int, expected: str | None) -> None:
    entry = phase_entry_for_week(PLAN, week, None)
    assert (entry and entry["key"]) == expected


@pytest.mark.parametrize(
    ("phase", "expected"),
    [("seedling", "e1"), ("Vegetative", "e2"), ("flowering", "e1"), (None, "e1")],
)
def test_shared_week_goes_to_current_phase_then_first(
    phase: str | None, expected: str
) -> None:
    """Same order as the backend's resolve_effective_entry."""
    for entries in (SHARED, SHARED[::-1]):
        entry = phase_entry_for_week(entries, 4, phase)
        assert entry is not None
        assert entry["key"] == expected


def test_phase_entry_weeks() -> None:
    assert [phase_entry_weeks(entry) for entry in PLAN] == [1, 3, 3, 4]
    assert phase_entry_weeks({"phase_name": "seedling"}) == 0


# --- plant path, backend up to 0.6.1 -----------------------------------------


def _week_required(body: Any) -> Any:
    """Answer a dosage route as backend 0.6.1: no week, no answer."""

    def answer(params: dict[str, Any]) -> tuple[int, Any]:
        if "current_week" in params:
            return 200, body
        return 422, {
            "error_code": "VALIDATION_ERROR",
            "message": "The input data is invalid.",
        }

    return answer


def _plant_backend(entries: list[dict[str, Any]], **plant: Any) -> Backend:
    backend = Backend(plant_instances=[{"key": "p1", **plant}])
    prefix = "plant-instances/p1"
    backend.answers = {
        f"{prefix}/nutrient-plan": (200, {"key": "plan"}),
        "nutrient-plans/plan/entries": (200, entries),
        f"{prefix}/current-dosages": _week_required(
            {"entry_key": "e3", "channels": []}
        ),
        f"{prefix}/active-channels": _week_required([]),
    }
    return backend


def _sent_weeks(backend: Backend, resource: str) -> dict[str, Any]:
    return {
        name.removeprefix(f"{resource}/"): params.get("current_week")
        for name, params in backend.requests
        if name.startswith(resource)
        and name.endswith(("current-dosages", "active-channels"))
    }


@pytest.mark.parametrize(
    ("phase", "days", "week"),
    [
        ("germination", 0, 1),  # first phase, first week
        ("seedling", 0, 2),
        ("vegetative", 6, 5),
        ("vegetative", 14, 7),  # last planned week of the phase
        ("vegetative", 28, 9),  # overdue: the plan goes on
        ("flowering", 7, 10),
    ],
)
async def test_plant_sends_plan_week(
    hass: HomeAssistant, phase: str, days: int, week: int
) -> None:
    backend = _plant_backend(
        PLAN,
        current_phase=phase,
        current_phase_started_at=_days_ago(days),
        planted_on=_days_ago(300)[:10],
    )

    await KamerplanterPlantCoordinator(
        hass, _entry(), _api(backend)
    )._async_update_data()

    assert _sent_weeks(backend, "plant-instances/p1") == {
        "current-dosages": week,
        "active-channels": week,
    }


@pytest.mark.parametrize(
    ("plant", "week"),
    [
        # Phase start unknown: first week of the phase.
        ({"current_phase": "vegetative", "planted_on": "2026-01-01"}, 5),
        # Phase not in the plan or unknown: weeks since planting.
        (
            {
                "current_phase": "juvenile",
                "current_phase_started_at": "2026-05-18T00:00:00Z",
                "planted_on": "2026-05-01",
            },
            3,
        ),
        ({"current_phase": "", "planted_on": "2026-05-01"}, 3),
        ({}, 1),
    ],
)
async def test_plant_week_without_phase_match(
    hass: HomeAssistant, freezer: Any, plant: dict[str, Any], week: int
) -> None:
    freezer.move_to("2026-05-20T12:00:00Z")
    backend = _plant_backend(PLAN, **plant)

    await KamerplanterPlantCoordinator(
        hass, _entry(), _api(backend)
    )._async_update_data()

    assert (
        _sent_weeks(backend, "plant-instances/p1")["current-dosages"],
        _sent_weeks(backend, "plant-instances/p1")["active-channels"],
    ) == (week, week)


async def test_seasonal_plan_counts_from_the_phase_too(
    hass: HomeAssistant, freezer: Any
) -> None:
    """The backend does not know calendar weeks; the ISO week was wrong there."""
    freezer.move_to("2026-05-20T12:00:00Z")  # ISO week 21
    backend = _plant_backend(
        PLAN,
        current_phase="vegetative",
        current_phase_started_at="2026-05-18T00:00:00Z",
    )
    backend.answers["plant-instances/p1/nutrient-plan"] = (
        200,
        {"key": "plan", "cycle_restart_from_sequence": 1},
    )

    await KamerplanterPlantCoordinator(
        hass, _entry(), _api(backend)
    )._async_update_data()

    assert _sent_weeks(backend, "plant-instances/p1")["current-dosages"] == 5


async def test_old_backend_is_asked_for_the_week_only_once(
    hass: HomeAssistant,
) -> None:
    """Until an update fails, as it does while the backend is being upgraded."""
    backend = _plant_backend(PLAN, current_phase="vegetative")
    coordinator = KamerplanterPlantCoordinator(hass, _entry(), _api(backend))

    def asked() -> list[Any]:
        weeks = [
            params.get("current_week")
            for name, params in backend.requests
            if name.endswith("current-dosages")
        ]
        backend.requests.clear()
        return weeks

    await coordinator._async_update_data()
    assert asked() == [None, 5]
    await coordinator._async_update_data()
    assert asked() == [5]

    backend.refuse = (503, {})
    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()
    backend.refuse = None
    backend.answers["plant-instances/p1/current-dosages"] = (200, _server(3, 7))
    [plant] = await coordinator._async_update_data()
    assert asked() == [None]
    assert plant["_current_week"] == 7


async def test_plant_without_plan_asks_for_no_dosages(hass: HomeAssistant) -> None:
    backend = Backend(plant_instances=[{"key": "p1", "current_phase": "seedling"}])

    [plant] = await KamerplanterPlantCoordinator(
        hass, _entry(), _api(backend)
    )._async_update_data()

    assert _sent_weeks(backend, "plant-instances/p1") == {}
    assert plant["_current_dosages"] is None


async def test_plant_sensor_and_volume_use_the_plan_entry(hass: HomeAssistant) -> None:
    """Durations count the last week; the default volume is the phase's own."""
    backend = _plant_backend(
        PLAN, current_phase="vegetative", current_phase_started_at=_days_ago(8)
    )
    coordinator = KamerplanterPlantCoordinator(hass, _entry(), _api(backend))
    coordinator.data = await coordinator._async_update_data()

    sensor = PlantPhaseTimelineSensor(coordinator, _entry(), "p1", MagicMock())

    attrs = sensor.extra_state_attributes
    assert attrs["typical_duration_days"] == 21
    assert attrs["phase_planned_weeks"] == 3
    assert attrs["phase_week"] == 2
    assert attrs["phase_remaining_weeks"] == 1
    assert attrs["remaining_days"] == 13
    assert attrs["next_plan_phase"] == "flowering"
    assert attrs["next_plan_phase_weeks"] == 4
    assert resolve_plan_volume(coordinator.data[0], "drench") == 3.0


async def _channel_attrs(
    hass: HomeAssistant, channel: dict[str, Any], **plant: Any
) -> dict[str, Any]:
    """Attributes of a plant's channel sensor for a current-dosages channel."""
    backend = _plant_backend(PLAN, **plant)
    backend.answers["plant-instances/p1/current-dosages"] = _week_required(
        {"entry_key": "e3", "channels": [channel]}
    )
    coordinator = KamerplanterPlantCoordinator(hass, _entry(), _api(backend))
    coordinator.data = await coordinator._async_update_data()
    sensor = PlantChannelSensor(
        coordinator, _entry(), "p1", MagicMock(), channel["channel_id"], "Label"
    )
    initial = sensor.extra_state_attributes
    sensor.async_write_ha_state = MagicMock()
    sensor._handle_coordinator_update()
    # Unchanged data notifies nobody, so the first state must be complete.
    assert sensor.extra_state_attributes == initial
    return initial


async def test_plant_channel_exposes_week_and_volume(hass: HomeAssistant) -> None:
    attrs = await _channel_attrs(
        hass,
        {"channel_id": "drench", "label": "Can", "dosages": DOSAGES},
        current_phase="vegetative",
        current_phase_started_at=_days_ago(8),
    )

    assert attrs == {
        "plant_key": "p1",
        "channel_id": "drench",
        "CalMag (ml/L)": 0.5,
        "current_week": 6,
        "volume_liters": 3.0,
    }


async def test_plant_channel_volume_from_label(hass: HomeAssistant) -> None:
    """Without a plan volume the label counts, as on the run sensor."""
    attrs = await _channel_attrs(
        hass,
        {"channel_id": "tank", "label": "60L tank", "dosages": DOSAGES},
        current_phase="vegetative",
    )

    assert attrs["volume_liters"] == 60.0


async def test_plant_channel_omits_unknown_week_and_volume(
    hass: HomeAssistant,
) -> None:
    """The weeks since planting are no plan week and are not shown as one."""
    attrs = await _channel_attrs(
        hass,
        {"channel_id": "other", "label": "Other", "dosages": DOSAGES},
        current_phase="juvenile",
        planted_on="2026-01-01",
    )

    assert "current_week" not in attrs
    assert "volume_liters" not in attrs


async def test_inactive_plant_channel_has_no_dosages(hass: HomeAssistant) -> None:
    backend = _plant_backend(
        PLAN, current_phase="vegetative", current_phase_started_at=_days_ago(0)
    )
    coordinator = KamerplanterPlantCoordinator(hass, _entry(), _api(backend))
    coordinator.data = await coordinator._async_update_data()

    sensor = PlantChannelSensor(
        coordinator, _entry(), "p1", MagicMock(), "drench", "Can"
    )

    assert sensor.native_value == 0
    assert sensor.extra_state_attributes == {
        "plant_key": "p1",
        "channel_id": "drench",
        "current_week": 5,
    }


# --- plant path, backend that derives the week -------------------------------


def _server(order: int, week: int, **values: Any) -> dict[str, Any]:
    """A current-dosages answer for an entry of PLAN."""
    entry = PLAN[order - 1]
    return {
        "plan_key": "plan",
        "plan_name": "Plan",
        "entry_key": entry["key"],
        "phase_name": entry["phase_name"],
        "week_start": entry["week_start"],
        "week_end": entry["week_end"],
        "plan_week": week,
        "time_base": "from_planting",
        "matched_by": "phase",
        "phase_overrun": False,
        "overrun_weeks": 0,
        "channels": [
            {"channel_id": "drench", "label": "Can", "dosages": DOSAGES},
        ],
        **values,
    }


NO_ENTRY = {"message": "No plan or matching entry found", "reason": "no_matching_entry"}


@pytest.mark.parametrize(
    "answer",
    [
        # An overrun keeps the entry; the local rule would be at week 9, flowering.
        _server(3, 9, phase_overrun=True, overrun_weeks=2),
        # The calendar decides, not the phase the plant is in.
        _server(2, 21, time_base="calendar_year", matched_by="week"),
    ],
)
async def test_plant_takes_week_and_entry_from_the_backend(
    hass: HomeAssistant, answer: dict[str, Any]
) -> None:
    backend = _plant_backend(
        PLAN, current_phase="vegetative", current_phase_started_at=_days_ago(28)
    )
    backend.answers["plant-instances/p1/current-dosages"] = (200, answer)
    backend.answers["plant-instances/p1/active-channels"] = (200, answer["channels"])
    coordinator = KamerplanterPlantCoordinator(hass, _entry(), _api(backend))
    coordinator.data = await coordinator._async_update_data()

    assert _sent_weeks(backend, "plant-instances/p1") == {
        "current-dosages": None,
        "active-channels": None,
    }
    assert len(coordinator.data[0]["_active_channels"]) == 1
    sensor = PlantChannelSensor(
        coordinator, _entry(), "p1", MagicMock(), "drench", "Can"
    )
    assert sensor.extra_state_attributes["current_week"] == answer["plan_week"]
    # The volume is the one of the entry the backend named.
    volume = float(answer["entry_key"].removeprefix("e"))
    assert sensor.extra_state_attributes["volume_liters"] == volume


@pytest.mark.parametrize(
    ("status", "body", "logged"),
    [
        (200, NO_ENTRY, False),
        (200, {**NO_ENTRY, "reason": "no_plan"}, False),
        (500, {}, True),
        (401, {}, True),
        (404, {"error_code": "ENTITY_NOT_FOUND", "message": "not found"}, True),
        (200, None, True),
    ],
)
async def test_no_local_guess_without_an_entry_from_the_backend(
    hass: HomeAssistant, caplog: Any, status: int, body: Any, logged: bool
) -> None:
    """Neither "nothing applies" nor a failure means that the backend is too old."""
    plant_backend = _plant_backend(PLAN, current_phase="vegetative")
    plant_backend.answers["plant-instances/p1/current-dosages"] = (status, body)
    run_backend = _run_backend(PLAN, "vegetative", _days_ago(7))
    run_backend.answers["planting-runs/r1/current-dosages"] = (status, body)

    for cls, backend in (
        (KamerplanterPlantCoordinator, plant_backend),
        (KamerplanterRunCoordinator, run_backend),
    ):
        caplog.clear()
        coordinator = cls(hass, _entry(), _api(backend))
        for _ in range(2):
            [resource] = await coordinator._async_update_data()
            assert "_current_week" not in resource
            # Not unset for a run, which would stand for all entries.
            assert not resource.get("_current_dosages")
            assert resource.get("_current_phase_entries", []) == []
        asked = [p for n, p in backend.requests if n.endswith("current-dosages")]
        assert asked == [{}, {}]
        assert caplog.text.count("Could not read the current dosages") == logged
    assert "_current_phase_entries" in resource


# --- run path ----------------------------------------------------------------


def _run_backend(
    entries: list[dict[str, Any]], phase: str, entered: str | None
) -> Backend:
    backend = Backend(planting_runs=[{"key": "r1", "status": "active"}])
    backend.answers = {
        "planting-runs/r1/nutrient-plan": (200, {"plan": {"key": "plan"}}),
        "nutrient-plans/plan/entries": (200, entries),
        "planting-runs/r1/phase-timeline": (
            200,
            [
                {
                    "phases": [
                        {"phase_name": "germination", "status": "completed"},
                        {
                            "phase_name": phase,
                            "status": "current",
                            "actual_entered_at": entered,
                        },
                    ]
                }
            ],
        ),
        "planting-runs/r1/current-dosages": (404, UNKNOWN_ROUTE),
    }
    return backend


@pytest.mark.parametrize(
    ("entries", "phase", "days", "week", "entry"),
    [
        (PLAN, "seedling", 0, 2, "e2"),
        (PLAN, "seedling", 14, 4, "e2"),  # last week keeps the entry
        (PLAN, "vegetative", 7, 6, "e3"),
        (PLAN, "vegetative", 21, 8, "e4"),  # gap: last entry of the plan
        (PLAN, "flowering", 70, 19, "e4"),  # past the end: last entry
        (SHARED, "seedling", 21, 4, "e1"),
        (SHARED, "vegetative", 0, 4, "e2"),
    ],
)
async def test_run_week_and_entry(
    hass: HomeAssistant,
    entries: list[dict[str, Any]],
    phase: str,
    days: int,
    week: int,
    entry: str,
) -> None:
    backend = _run_backend(entries, phase, _days_ago(days))

    [run] = await KamerplanterRunCoordinator(
        hass, _entry(), _api(backend)
    )._async_update_data()

    assert run["_current_week"] == week
    assert [e["key"] for e in run["_current_phase_entries"]] == [entry]


async def test_run_without_phase_start_is_in_the_first_week_of_the_phase(
    hass: HomeAssistant,
) -> None:
    """As for a plant."""
    backend = _run_backend(PLAN, "seedling", None)

    [run] = await KamerplanterRunCoordinator(
        hass, _entry(), _api(backend)
    )._async_update_data()

    assert run["_current_week"] == 2
    assert [e["key"] for e in run["_current_phase_entries"]] == ["e2"]


async def test_old_backend_counts_from_the_dominant_phase(hass: HomeAssistant) -> None:
    """The phase the run's sensor shows, not the one of the timeline's plant."""
    backend = _run_backend(PLAN, "seedling", _days_ago(14))
    backend.rows["planting-runs"][0]["phase_summary"] = {"dominant_phase": "flowering"}

    [run] = await KamerplanterRunCoordinator(
        hass, _entry(), _api(backend)
    )._async_update_data()

    assert run["_current_week"] == 9
    assert [e["key"] for e in run["_current_phase_entries"]] == ["e4"]


async def test_run_takes_week_and_entry_from_the_backend(hass: HomeAssistant) -> None:
    backend = _run_backend(PLAN, "vegetative", _days_ago(28))
    backend.answers["planting-runs/r1/current-dosages"] = (
        200,
        _server(2, 21, time_base="calendar_year", matched_by="week"),
    )

    [run] = await KamerplanterRunCoordinator(
        hass, _entry(), _api(backend)
    )._async_update_data()

    assert _sent_weeks(backend, "planting-runs/r1") == {"current-dosages": None}
    assert run["_current_week"] == 21
    assert [e["key"] for e in run["_current_phase_entries"]] == ["e2"]


@pytest.mark.parametrize(
    "answer", [(404, UNKNOWN_ROUTE), (200, _server(2, 4))], ids=["0.6.1", "current"]
)
async def test_location_run_shows_the_same_entry(
    hass: HomeAssistant, answer: tuple[int, Any]
) -> None:
    """The primary run of a location follows the same rule as the run itself."""
    backend = _run_backend(PLAN, "seedling", _days_ago(14))
    backend.answers["planting-runs/r1/current-dosages"] = answer
    api = _api(backend)

    async def locations() -> list[dict[str, Any]]:
        return [{"key": "l1"}]

    async def runs(_location_key: str) -> list[dict[str, Any]]:
        return [{"key": "r1", "status": "active"}]

    api.async_get_all_locations = locations
    api.async_get_runs_by_location = runs

    [location] = await KamerplanterLocationCoordinator(
        hass, _entry(), api
    )._async_update_data()

    run = location["_primary_run"]
    assert run["_current_week"] == 4
    assert [e["key"] for e in run["_current_phase_entries"]] == ["e2"]


@pytest.mark.parametrize(
    ("text", "volume"),
    [
        ("60L tank", 60.0),
        ("Giesskanne 10 l", 10.0),
        ("2.5 Liter", 2.5),
        ("Kanal 2 links", None),
        ("drip1line", None),
        ("Phase 3 Light", None),
    ],
)
def test_channel_volume_needs_a_volume_unit(text: str, volume: float | None) -> None:
    """A digit before any "l" is not a volume."""
    from custom_components.kamerplanter.sensor import _extract_channel_volume

    assert _extract_channel_volume({"channel_id": "c", "label": text}) == volume


# --- backend upgrade ---------------------------------------------------------


def _asked(backend: Backend) -> list[Any]:
    """Return the weeks the dosages were asked for since the last call."""
    weeks = [
        params.get("current_week")
        for name, params in backend.requests
        if name.endswith("current-dosages")
    ]
    backend.requests.clear()
    return weeks


async def test_old_run_backend_is_asked_again_after_a_day(
    hass: HomeAssistant, freezer: Any
) -> None:
    """Runs never see an answer that proves the upgrade, so time has to."""
    backend = _run_backend(PLAN, "vegetative", _days_ago(7))
    coordinator = KamerplanterRunCoordinator(hass, _entry(), _api(backend))
    await coordinator._async_update_data()
    assert _asked(backend) == [None]

    backend.answers["planting-runs/r1/current-dosages"] = (200, _server(2, 4))
    freezer.tick(timedelta(hours=23))
    await coordinator._async_update_data()
    assert _asked(backend) == []

    freezer.tick(timedelta(hours=2))
    [run] = await coordinator._async_update_data()
    assert _asked(backend) == [None]
    assert run["_current_week"] == 4


async def test_timed_out_update_asks_an_old_backend_again(hass: HomeAssistant) -> None:
    backend = _run_backend(PLAN, "vegetative", _days_ago(7))
    api = _api(backend)
    coordinator = KamerplanterRunCoordinator(hass, _entry(), api)
    await coordinator._async_update_data()
    _asked(backend)

    with (
        patch.object(
            api, "async_get_planting_runs", AsyncMock(side_effect=TimeoutError)
        ),
        pytest.raises(UpdateFailed),
    ):
        await coordinator._async_update_data()
    await coordinator._async_update_data()
    assert _asked(backend) == [None]


async def test_plan_week_in_an_answer_proves_the_upgrade(hass: HomeAssistant) -> None:
    backend = _plant_backend(PLAN, current_phase="vegetative")
    coordinator = KamerplanterPlantCoordinator(hass, _entry(), _api(backend))
    await coordinator._async_update_data()
    _asked(backend)

    backend.answers["plant-instances/p1/current-dosages"] = (200, _server(3, 7))
    await coordinator._async_update_data()
    assert _asked(backend) == [5]
    [plant] = await coordinator._async_update_data()
    assert _asked(backend) == [None]
    assert plant["_current_week"] == 7


async def test_answer_without_plan_week_or_reason_is_an_old_backend(
    hass: HomeAssistant,
) -> None:
    """A build that made the week optional but does not name the one it used."""
    old = (200, {"entry_key": "e1", "channels": []})
    plants = _plant_backend(PLAN, current_phase="vegetative")
    plants.answers["plant-instances/p1/current-dosages"] = old
    runs = _run_backend(PLAN, "vegetative", _days_ago(7))
    runs.answers["planting-runs/r1/current-dosages"] = old

    [plant] = await KamerplanterPlantCoordinator(
        hass, _entry(), _api(plants)
    )._async_update_data()
    [run] = await KamerplanterRunCoordinator(
        hass, _entry(), _api(runs)
    )._async_update_data()

    assert _asked(plants) == [None, 5]
    assert plant["_current_week"] == 5
    assert run["_current_week"] == 6
    assert [e["key"] for e in run["_current_phase_entries"]] == ["e3"]


# --- failed reads ------------------------------------------------------------

FAILED = (500, {})


def _location_api(backend: Backend) -> Any:
    """Return an API whose only location has the run of ``_run_backend``."""
    api = _api(backend)
    api.async_get_all_locations = AsyncMock(side_effect=lambda: [{"key": "l1"}])
    api.async_get_runs_by_location = AsyncMock(
        side_effect=lambda _key: [{"key": "r1", "status": "active"}]
    )
    return api


@pytest.mark.parametrize("failing", ["planting-runs/r1/current-dosages", "entries"])
@pytest.mark.parametrize("at_location", [False, True])
async def test_failed_read_keeps_the_runs_previous_entry(
    hass: HomeAssistant, at_location: bool, failing: str
) -> None:
    """Also when only the plan's entries cannot be read."""
    backend = _run_backend(PLAN, "vegetative", _days_ago(7))
    backend.answers["planting-runs/r1/current-dosages"] = (200, _server(2, 4))
    if at_location:
        coordinator: Any = KamerplanterLocationCoordinator(
            hass, _entry(), _location_api(backend)
        )
    else:
        coordinator = KamerplanterRunCoordinator(hass, _entry(), _api(backend))

    async def poll() -> dict[str, Any]:
        coordinator.data = await coordinator._async_update_data()
        return (
            coordinator.data[0]["_primary_run"] if at_location else coordinator.data[0]
        )

    await poll()
    path = "nutrient-plans/plan/entries" if failing == "entries" else failing
    backend.answers[path] = FAILED
    for _ in range(2):
        run = await poll()
        assert run["_current_week"] == 4
        assert [e["key"] for e in run["_current_phase_entries"]] == ["e2"]
        assert "_phase_entry_unread" not in run

    # The entry of another plan is of no use.
    backend.answers["planting-runs/r1/nutrient-plan"] = (200, {"plan": {"key": "new"}})
    backend.answers["nutrient-plans/new/entries"] = FAILED
    run = await poll()
    assert run["_phase_entry_unread"] is True
    assert run["_current_phase_entries"] == []


async def test_failed_read_keeps_the_answer_that_no_entry_applies(
    hass: HomeAssistant,
) -> None:
    backend = _run_backend(PLAN, "vegetative", _days_ago(7))
    backend.answers["planting-runs/r1/current-dosages"] = (200, NO_ENTRY)
    coordinator = KamerplanterRunCoordinator(hass, _entry(), _api(backend))
    coordinator.data = await coordinator._async_update_data()

    backend.answers["planting-runs/r1/current-dosages"] = FAILED
    [run] = await coordinator._async_update_data()

    assert run["_current_phase_entries"] == []
    assert "_phase_entry_unread" not in run


async def test_failed_read_keeps_the_plants_previous_dosages(
    hass: HomeAssistant,
) -> None:
    backend = _plant_backend(PLAN, current_phase="vegetative")
    backend.answers["plant-instances/p1/current-dosages"] = (200, _server(2, 4))
    coordinator = KamerplanterPlantCoordinator(hass, _entry(), _api(backend))
    coordinator.data = await coordinator._async_update_data()

    backend.answers["plant-instances/p1/current-dosages"] = FAILED
    [plant] = await coordinator._async_update_data()

    assert plant["_current_week"] == 4
    assert plant["_current_dosages"]["entry_key"] == "e2"


@pytest.mark.parametrize(("answer", "state"), [(FAILED, None), ((200, NO_ENTRY), 0)])
async def test_run_channel_tells_unread_from_no_entry(
    hass: HomeAssistant, answer: Any, state: int | None
) -> None:
    backend = _run_backend(PLAN, "vegetative", _days_ago(7))
    backend.answers["planting-runs/r1/current-dosages"] = answer
    coordinator = KamerplanterRunCoordinator(hass, _entry(), _api(backend))
    coordinator.data = await coordinator._async_update_data()
    sensor = RunChannelSensor(
        coordinator, _entry(), "r1", MagicMock(), "drench", "Can", {"A": 1.0}
    )
    sensor.async_write_ha_state = MagicMock()
    sensor._handle_coordinator_update()

    assert sensor.native_value == state
    assert sensor.extra_state_attributes == {}


# --- entity setup ------------------------------------------------------------


async def test_states_are_complete_right_after_setup(hass: HomeAssistant) -> None:
    """Unchanged data notifies nobody, so no later update would complete them."""
    entries = [
        {
            **entry,
            "delivery_channels": [
                {
                    **entry["delivery_channels"][0],
                    "label": "Can",
                    "fertilizer_dosages": [
                        {
                            "fertilizer_key": "f1",
                            "product_name": "CalMag",
                            "ml_per_liter": float(entry["sequence_order"]),
                        }
                    ],
                }
            ],
        }
        for entry in PLAN
    ]
    backend = _run_backend(entries, "vegetative", _days_ago(7))
    backend.rows["sites"] = [{"key": "s1", "name": "Site"}]
    backend.rows["tanks"] = [
        {"key": "t1", "name": "Tank", "location_key": "l1", "volume_liters": 50}
    ]
    beds = [{"key": "l1", "name": "Tent"}]
    backend.answers |= {
        "sites/s1/location-tree": (200, beds),
        "locations": (200, beds),
        "planting-runs/r1/current-dosages": (200, _server(3, 6)),
    }
    timeline = backend.answers["planting-runs/r1/phase-timeline"][1]
    timeline[0]["phases"].append({"phase_name": "flowering", "status": "projected"})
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

    registry = er.async_get(hass)

    def state(suffix: str) -> Any:
        unique_id = f"{entry.entry_id}_kp_{suffix}"
        entity_id = registry.async_get_entity_id("sensor", DOMAIN, unique_id)
        assert entity_id, suffix
        return hass.states.get(entity_id)

    for key in ("r1", "l1"):
        channel = state(f"{key}_drench_mix")
        assert channel.state == "1"
        assert channel.attributes["CalMag (ml/L)"] == 3.0
        assert channel.attributes["current_week"] == 6
        assert channel.attributes["volume_liters"] == 3.0
        assert state(f"{key}_next_phase").state == "flowering"
        assert state(f"{key}_phase_timeline").state == "vegetative"
    assert state("l1_tank_t1_volume").state == "50"
    assert await hass.config_entries.async_unload(entry.entry_id)
