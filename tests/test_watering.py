"""Tests for the watering sensors: dates and deferrals as the backend decides them."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.kamerplanter.api import (
    KamerplanterApi,
    KamerplanterConnectionError,
)
from custom_components.kamerplanter.coordinator import KamerplanterTaskCoordinator
from custom_components.kamerplanter.helpers import (
    annotate_tasks_with_names,
    normalize_tasks,
)
from custom_components.kamerplanter.sensor import (
    NextWateringSensor,
    PlantDaysInPhaseSensor,
    PlantDaysUntilWateringSensor,
    RunDaysUntilWateringSensor,
    TasksDueTodaySensor,
    async_setup_entry,
)

# 00:30 on 11 June in Berlin, still 10 June in UTC.
NOW = "2026-06-10T22:30:00+00:00"

PLANT = {
    "key": "p1",
    "plant_name": "Basil",
    "_watering_interval_days": 7,
    "_watering_last_date": "2026-06-06",
}
DEFERRAL = {
    "original_due_date": "2026-06-11T00:00:00Z",
    "rain_mm": 12.0,
    "rain_day": "2026-06-10",
}
NOT_DEFERRED = {
    "watering_deferred": False,
    "watering_original_due_date": None,
    "watering_rain_mm": None,
    "watering_rain_day": None,
}


@pytest.fixture(autouse=True)
async def _berlin_after_midnight(hass, freezer) -> None:
    await hass.config.async_set_time_zone("Europe/Berlin")
    freezer.move_to(NOW)


def _entry() -> MagicMock:
    entry = MagicMock()
    entry.options = {}
    entry.entry_id = "test"
    return entry


def _coord(data: Any) -> MagicMock:
    coord = MagicMock()
    coord.data = data
    coord.last_update_success = True
    return coord


def _care_task(day: int, activity: str = "watering", **extra: Any) -> dict[str, Any]:
    return {
        "key": f"{activity}-{day}",
        "name": f"Basil — {activity}",
        "category": "care_reminder",
        "entity_type": "plant_instance",
        "entity_key": "p1",
        "status": "pending",
        "due_date": f"2026-06-{day:02}T00:00:00Z",
        **extra,
    }


def _tasks(*tasks: dict[str, Any]) -> MagicMock:
    normalize_tasks(tasks)
    annotate_tasks_with_names(tasks, [PLANT])
    return _coord(list(tasks))


def _update(entity: Any) -> Any:
    """Run the coordinator callback without the HA state machine."""
    entity.async_write_ha_state = MagicMock()
    entity._handle_coordinator_update()
    return entity


def _plant_sensor(
    tasks: Any, plant: dict[str, Any] = PLANT, runs: Any | None = None
) -> Any:
    return PlantDaysUntilWateringSensor(
        _coord([plant]), tasks, runs, _entry(), "p1", MagicMock()
    )


# --- Plant: next watering date ---


@pytest.mark.parametrize(
    ("tasks", "day", "days"),
    [
        ([_care_task(14)], 14, 3),
        ([_care_task(11, status="in_progress")], 11, 0),
        ([_care_task(9)], 9, -2),
        # Another reminder of the plant, and the watering of another plant.
        (
            [
                _care_task(12, "pest_check"),
                _care_task(13, entity_key="p2"),
                _care_task(14),
            ],
            14,
            3,
        ),
        # A user task that merely looks like the reminder.
        ([_care_task(12, category="maintenance"), _care_task(14)], 14, 3),
    ],
)
def test_next_watering_is_the_due_day_of_the_open_task(
    tasks: list[dict[str, Any]], day: int, days: int
) -> None:
    sensor = _update(_plant_sensor(_tasks(*tasks)))

    assert sensor.native_value == days
    assert sensor.extra_state_attributes == {
        "next_watering_date": f"2026-06-{day:02}",
        "last_watered": "2026-06-06",
        "interval_days": 7,
        "source": "care_task",
        **NOT_DEFERRED,
    }


@pytest.mark.parametrize(
    "tasks", [[], [_care_task(12, "pest_check")], [_care_task(12, due_date=None)]]
)
def test_no_dated_watering_task_means_unknown(tasks: list[dict[str, Any]]) -> None:
    """The date is not guessed from the interval."""
    sensor = _update(_plant_sensor(_tasks(*tasks)))

    assert sensor.native_value is None
    assert sensor.extra_state_attributes == {
        "next_watering_date": None,
        "last_watered": "2026-06-06",
        "interval_days": 7,
        "source": None,
        **NOT_DEFERRED,
    }


def test_deferred_watering_names_the_rain() -> None:
    tasks = _tasks(
        _care_task(13, watering_deferral=DEFERRAL), _care_task(13, "pest_check")
    )
    expected = {
        "watering_deferred": True,
        "watering_original_due_date": "2026-06-11",
        "watering_rain_mm": 12.0,
        "watering_rain_day": "2026-06-10",
    }

    plant = _update(_plant_sensor(tasks))
    assert plant.native_value == 2
    assert plant.extra_state_attributes["next_watering_date"] == "2026-06-13"
    assert plant.extra_state_attributes.items() >= expected.items()

    upcoming = _update(NextWateringSensor(tasks, _entry(), MagicMock()))
    assert upcoming.extra_state_attributes.items() >= expected.items()

    listed = _update(TasksDueTodaySensor(tasks, _entry(), MagicMock()))
    deferred, plain = listed.extra_state_attributes["upcoming"]
    assert deferred.items() >= expected.items()
    assert not expected.keys() & plain.keys()


def test_deferral_without_measured_rain() -> None:
    """The soil can be moist for another reason than rain."""
    deferral = {**DEFERRAL, "rain_mm": None, "rain_day": None}
    sensor = _update(_plant_sensor(_tasks(_care_task(13, watering_deferral=deferral))))
    assert sensor.extra_state_attributes["watering_deferred"] is True
    assert sensor.extra_state_attributes["watering_rain_mm"] is None


async def test_setup_keeps_the_unique_id_and_wires_the_tasks(hass) -> None:
    entry = _entry()
    entry.runtime_data.coordinators = {
        "plants": _coord([dict(PLANT)]),
        "tasks": _tasks(_care_task(14)),
        "locations": _coord([]),
        "alerts": _coord([]),
    }
    added: list[Any] = []
    await async_setup_entry(hass, entry, added.extend)

    [sensor] = [e for e in added if isinstance(e, PlantDaysUntilWateringSensor)]
    assert sensor.unique_id == "test_kp_p1_days_until_watering"
    assert _update(sensor).native_value == 3


async def test_plant_sensor_follows_the_task_coordinator(hass) -> None:
    """A changed, failed or recovered task read reaches the sensor by itself."""
    api = MagicMock(spec=KamerplanterApi)
    api.async_get_plants = AsyncMock(return_value=[PLANT])
    api.async_get_open_tasks = AsyncMock(return_value=[_care_task(12)])
    tasks = KamerplanterTaskCoordinator(hass, _entry(), api)
    await tasks.async_refresh()

    sensor = _plant_sensor(tasks)
    seen: list[Any] = []
    sensor.async_write_ha_state = lambda: seen.append(
        sensor.native_value if sensor.available else "unavailable"
    )
    await sensor.async_added_to_hass()
    assert seen == [1]

    api.async_get_open_tasks.return_value = [_care_task(18)]
    await tasks.async_refresh()
    api.async_get_open_tasks.side_effect = KamerplanterConnectionError("down")
    await tasks.async_refresh()
    api.async_get_open_tasks.side_effect = None
    await tasks.async_refresh()
    assert seen == [1, 7, "unavailable", 7]

    sensor._call_on_remove_callbacks()
    await tasks.async_shutdown()


# --- Plant in a run with a watering schedule ---


def _run(key: str, *dates: str, has_schedule: bool = True) -> dict[str, Any]:
    return {
        "key": key,
        "_watering_schedule": {"has_schedule": has_schedule, "dates": list(dates)},
    }


def _in_runs(*refs: tuple[str, str]) -> dict[str, Any]:
    return {
        **PLANT,
        "planting_runs": [{"key": key, "status": status} for key, status in refs],
    }


@pytest.mark.parametrize(
    ("plant", "tasks", "day", "source"),
    [
        # No reminder exists for a plant its active run waters.
        (_in_runs(("r1", "active")), [], 13, "run_schedule"),
        # The earliest date of several active runs.
        (_in_runs(("r1", "active"), ("r2", "active")), [], 12, "run_schedule"),
        # A reminder the backend did create is its decision and wins.
        (_in_runs(("r1", "active")), [_care_task(20)], 20, "care_task"),
        # Not the plant's run, a finished run, a run without schedule.
        (_in_runs(("r2", "completed")), [], None, None),
        (_in_runs(("r3", "active")), [], None, None),
        (dict(PLANT), [], None, None),
    ],
)
def test_plant_takes_the_date_of_its_run_schedule(
    plant: dict[str, Any],
    tasks: list[dict[str, Any]],
    day: int | None,
    source: str | None,
) -> None:
    runs = _coord(
        [
            _run("r1", "2026-06-10", "2026-06-13"),
            _run("r2", "2026-06-12"),
            _run("r3", "2026-06-12", has_schedule=False),
        ]
    )
    sensor = _update(_plant_sensor(_tasks(*tasks), plant, runs))

    attrs = sensor.extra_state_attributes
    assert attrs["next_watering_date"] == (day and f"2026-06-{day:02}")
    assert attrs["source"] == source
    assert sensor.native_value == (day and day - 11)


def test_a_failed_run_read_only_affects_run_dates() -> None:
    runs = _coord([_run("r1", "2026-06-13")])
    plant = _in_runs(("r1", "active"))
    from_run = _update(_plant_sensor(_tasks(), plant, runs))
    from_task = _update(_plant_sensor(_tasks(_care_task(14)), plant, runs))
    assert from_run.available and from_task.available

    runs.last_update_success = False

    assert not from_run.available
    assert from_task.available


# --- Run: watering schedule ---


def _channel(channel_id: str, *dates: str) -> dict[str, Any]:
    return {
        "channel_id": channel_id,
        "label": channel_id.title(),
        "application_method": "drench",
        "phase_name": "seedling",
        "dates": list(dates),
        "times_per_day": 1,
    }


@pytest.mark.parametrize(
    ("schedule", "next_date", "days", "channels"),
    [
        (
            {
                "dates": [],
                "channel_calendars": [
                    _channel("can", "2026-06-10", "2026-06-20"),
                    _channel("spray", "2026-06-13"),
                    _channel("idle"),
                ],
            },
            "2026-06-13",
            2,
            {"can": "2026-06-20", "spray": "2026-06-13", "idle": None},
        ),
        (
            {"dates": ["2026-06-10", "2026-06-11", "2026-06-14"]},
            "2026-06-11",
            0,
            {},
        ),
        ({"dates": ["2026-06-09", "2026-06-10"]}, None, None, {}),
        ({"dates": [], "channel_calendars": []}, None, None, {}),
    ],
)
def test_run_schedule(
    schedule: dict[str, Any],
    next_date: str | None,
    days: int | None,
    channels: dict[str, str | None],
) -> None:
    run = {
        "key": "r1",
        "_watering_schedule": {"has_schedule": True, "plan_name": "Plan", **schedule},
    }
    sensor = _update(
        RunDaysUntilWateringSensor(_coord([run]), _entry(), "r1", MagicMock())
    )

    assert sensor.native_value == days
    assert sensor.extra_state_attributes == {
        "has_schedule": True,
        "next_watering_date": next_date,
        "schedule_mode": "unknown",
        "interval_days": None,
        "plan_name": "Plan",
        "channels": {
            key: {"label": key.title(), "next_watering_date": value}
            for key, value in channels.items()
        },
    }


# --- Phase start without a time zone ---


@pytest.mark.parametrize(
    ("started", "days"),
    [
        ("2026-06-01T00:00:00", 9),
        ("2026-06-01T00:00:00Z", 9),
        ("soon", None),
        (None, None),
    ],
)
def test_days_in_phase(started: str | None, days: int | None) -> None:
    plant = {"key": "p1", "current_phase_started_at": started}
    sensor = _update(
        PlantDaysInPhaseSensor(_coord([plant]), _entry(), "p1", MagicMock())
    )
    assert sensor.native_value == days
