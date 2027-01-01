"""Tests for the task contract: normalization, due classification, consumers."""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.components.todo import TodoItem, TodoItemStatus
from homeassistant.core import State
from homeassistant.exceptions import ServiceValidationError

from custom_components.kamerplanter import binary_sensor
from custom_components.kamerplanter.api import (
    KamerplanterApi,
    KamerplanterPhotoRequiredError,
)
from custom_components.kamerplanter.binary_sensor import (
    CareOverdueSensor,
    LocationNeedsAttentionSensor,
    PlantNeedsAttentionSensor,
)
from custom_components.kamerplanter.calendar import KamerplanterTaskCalendar
from custom_components.kamerplanter.coordinator import (
    KamerplanterTaskCoordinator,
)
from custom_components.kamerplanter.helpers import (
    annotate_tasks_with_names,
    drop_duplicate_care_tasks,
    normalize_tasks,
)
from custom_components.kamerplanter.sensor import (
    NextWateringSensor,
    TasksDueTodaySensor,
    TasksOverdueSensor,
)
from custom_components.kamerplanter.todo import KamerplanterTodoList

# 00:30 on 11 June in Berlin, still 10 June in UTC.
NOW = "2026-06-10T22:30:00+00:00"


@pytest.fixture(autouse=True)
async def _berlin_after_midnight(hass, freezer) -> None:
    await hass.config.async_set_time_zone("Europe/Berlin")
    freezer.move_to(NOW)


def _entry() -> MagicMock:
    entry = MagicMock()
    entry.options = {}
    entry.entry_id = "test"
    return entry


def _task(key: str, due: Any = None, **extra: Any) -> dict[str, Any]:
    return {"key": key, "name": key, "status": "pending", "due_date": due, **extra}


def _normalized(*tasks: dict[str, Any]) -> list[dict[str, Any]]:
    normalize_tasks(tasks)
    return list(tasks)


def _coord(data: Any) -> MagicMock:
    coord = MagicMock()
    coord.data = data
    return coord


def _update(entity: Any) -> Any:
    """Run the coordinator callback without the HA state machine."""
    entity.async_write_ha_state = MagicMock()
    entity._handle_coordinator_update()
    return entity


async def _fetch(hass, cls: type, tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    api = MagicMock(spec=KamerplanterApi)
    api.async_get_open_tasks = AsyncMock(return_value=tasks)
    api.async_get_plants = AsyncMock(return_value=[])
    return await cls(hass, _entry(), api)._async_update_data()


# --- Normalization ---


@pytest.mark.parametrize(
    ("raw", "utc", "local_day", "days_overdue"),
    [
        ("2026-06-10T08:00:00Z", (10, 8), 10, 1),
        ("2026-06-10T10:00:00+02:00", (10, 8), 10, 1),
        ("2026-06-10T08:00:00", (10, 8), 10, 1),  # naive means UTC
        ("2026-06-10T23:30:00Z", (10, 23), 11, 0),  # next day in Berlin
        ("2026-06-12T00:00:00Z", (12, 0), 12, -1),
    ],
)
def test_normalize_due(
    raw: str, utc: tuple[int, int], local_day: int, days_overdue: int
) -> None:
    """Due dates become aware local datetimes; the raw string is kept."""
    [task] = _normalized(_task("t", raw))

    assert task["_due_at"].utcoffset() is not None
    as_utc = task["_due_at"].astimezone(timezone.utc)
    assert (as_utc.day, as_utc.hour) == utc
    assert task["_due_on"] == date(2026, 6, local_day)
    assert task["_days_overdue"] == days_overdue
    assert task["due_date"] == raw


@pytest.mark.parametrize("raw", [None, "", "soon", 5, "0001-01-01T00:00:00+14:00"])
def test_normalize_unusable_due(raw: Any) -> None:
    """Missing, malformed and unrepresentable due dates count as no due date."""
    [task] = _normalized(_task("t", raw))
    assert task["_due_at"] is None
    assert task["_due_on"] is None
    assert task["_days_overdue"] is None


def test_normalize_without_due_field() -> None:
    task: dict[str, Any] = {"key": "t"}
    normalize_tasks([task])
    assert task["_due_at"] is None
    normalize_tasks(None)


@pytest.mark.parametrize(
    ("entity_type", "expected"),
    [
        ("plant_instance", {"plant_key": "e1"}),
        ("location", {"location_key": "e1"}),
        ("planting_run", {}),
        ("tank", {}),
        ("garden_object", {}),
        (None, {}),
    ],
)
def test_normalize_entity_link(entity_type: str | None, expected: dict) -> None:
    """Only plant and location tasks are attributed to a plant or location."""
    [task] = _normalized(_task("t", entity_type=entity_type, entity_key="e1"))
    linked = {k: v for k, v in task.items() if k in ("plant_key", "location_key")}
    assert linked == expected


def test_normalize_entity_type_without_key() -> None:
    [task] = _normalized(_task("t", entity_type="location", entity_key=None))
    assert "location_key" not in task


def test_tank_task_does_not_borrow_a_plant_name() -> None:
    """A tank whose key equals a plant key is not named after that plant."""
    task = _task("t", entity_type="tank", entity_key="1")
    annotate_tasks_with_names([task], [{"key": "1", "plant_name": "Basil"}])
    assert "plant_name" not in task


# --- Due classification across the day boundary ---


async def test_each_task_falls_into_one_due_class(hass) -> None:
    """The sensors split the same list by the local calendar day."""

    def _tasks() -> list[dict[str, Any]]:
        return [
            _task("today_started", "2026-06-10T23:30:00Z", status="in_progress"),
            # Already past in UTC terms, but due on the current local day.
            _task("today_earlier", "2026-06-10T22:15:00Z"),
            _task("overdue_new", "2026-06-10T08:00:00Z"),
            _task("overdue_old", "2026-06-06T00:00:00Z", status="in_progress"),
            _task("later", "2026-06-13T00:00:00Z"),
            _task("next", "2026-06-11T22:30:00Z"),
            _task("undated"),
        ]

    open_tasks = await _fetch(hass, KamerplanterTaskCoordinator, _tasks())

    due = _update(TasksDueTodaySensor(_coord(open_tasks), _entry(), MagicMock()))
    attrs = due.extra_state_attributes
    assert due.native_value == 2
    assert [p["task_key"] for p in attrs["plants"]] == [
        "today_started",
        "today_earlier",
    ]
    assert [p["task_key"] for p in attrs["upcoming"]] == ["next", "later"]
    assert attrs["urgency_counts"] == {"overdue": 2, "due_today": 2, "upcoming": 2}
    assert attrs["plants"][0]["status"] == "in_progress"
    assert attrs["plants"][0]["due_date"] == "2026-06-10T23:30:00Z"
    assert attrs["plants"][0]["due_date_local"] == "2026-06-11"

    overdue = _update(TasksOverdueSensor(_coord(open_tasks), _entry(), MagicMock()))
    attrs = overdue.extra_state_attributes
    assert overdue.native_value == 2
    assert [p["task_key"] for p in attrs["plants"]] == ["overdue_old", "overdue_new"]
    assert attrs["oldest_overdue_days"] == 5


async def test_day_change_alone_changes_the_data(hass, freezer) -> None:
    """Coordinators skip equal data, so a new day must make it differ."""
    raw = "2026-06-11T08:00:00Z"
    before = await _fetch(hass, KamerplanterTaskCoordinator, [_task("t", raw)])
    freezer.move_to("2026-06-11T22:30:00+00:00")
    after = await _fetch(hass, KamerplanterTaskCoordinator, [_task("t", raw)])
    assert before != after


def test_requires_photo_is_exposed() -> None:
    data = _normalized(
        _task("a", "2026-06-11T08:00:00Z", requires_photo=True),
        _task("b", "2026-06-11T08:00:00Z"),
    )
    sensor = _update(TasksDueTodaySensor(_coord(data), _entry(), MagicMock()))
    plants = sensor.extra_state_attributes["plants"]
    assert [p["requires_photo"] for p in plants] == [True, False]


def test_next_watering_compares_times_not_strings() -> None:
    data = _normalized(
        _task("later", "2026-06-12T01:00:00Z", category="watering"),
        # Greater as a string, but one hour earlier in time.
        _task(
            "first",
            "2026-06-12T02:00:00+02:00",
            category="watering",
            entity_type="plant_instance",
            entity_key="p1",
        ),
        _task("undated", category="watering"),
    )
    sensor = _update(NextWateringSensor(_coord(data), _entry(), MagicMock()))
    assert sensor.extra_state_attributes == {
        "due_date": "2026-06-12T02:00:00+02:00",
        "plant_key": "p1",
        "task_key": "first",
        "watering_deferred": False,
        "watering_original_due_date": None,
        "watering_rain_mm": None,
        "watering_rain_day": None,
    }


async def test_empty_list_replaces_restored_value(hass) -> None:
    """After a restart without tasks the sensor reads 0, not the old count."""
    sensor = TasksDueTodaySensor(_coord([]), _entry(), MagicMock())
    sensor.async_write_ha_state = MagicMock()
    sensor.async_get_last_state = AsyncMock(return_value=State("sensor.x", "3"))
    await sensor.async_added_to_hass()
    assert sensor.native_value == 0


# --- Attention sensors ---


async def test_attention_sensors_follow_overdue_tasks(hass) -> None:
    """A plant task creates the plant sensor and flags the plant's location."""
    tasks = _coord(
        _normalized(
            _task(
                "a",
                "2026-06-01T00:00:00Z",
                entity_type="plant_instance",
                entity_key="p1",
            ),
            _task(
                "b", "2026-06-01T00:00:00Z", entity_type="location", entity_key="bed"
            ),
            # Same key as a location, but it is a tank.
            _task("c", "2026-06-01T00:00:00Z", entity_type="tank", entity_key="shelf"),
            # Open, but not overdue.
            _task(
                "d",
                "2026-06-11T08:00:00Z",
                entity_type="plant_instance",
                entity_key="p2",
            ),
        )
    )
    locations = [
        {"key": "tent", "_active_plant_count": 1, "_active_plants": [{"key": "p1"}]},
        {"key": "bed", "_active_plant_count": 1, "_active_plants": []},
        {"key": "shelf", "_active_plant_count": 1, "_active_plants": [{"key": "p2"}]},
    ]
    entry = _entry()
    entry.runtime_data.coordinators = {
        "tasks": tasks,
        "plants": _coord([{"key": "p1"}, {"key": "p2"}]),
        "locations": _coord(locations),
    }
    added: list[Any] = []
    await binary_sensor.async_setup_entry(hass, entry, added.extend)

    # Added without any further coordinator update: current data must count.
    for entity in added:
        entity.async_write_ha_state = MagicMock()
        entity.async_get_last_state = AsyncMock(return_value=None)
        await entity.async_added_to_hass()

    plants = [e for e in added if isinstance(e, PlantNeedsAttentionSensor)]
    # Every active plant has a sensor, so a later overdue task finds one.
    assert [(e.unique_id, e.is_on) for e in plants] == [
        ("test_kp_p1_needs_attention", True),
        ("test_kp_p2_needs_attention", False),
    ]
    located = [e for e in added if isinstance(e, LocationNeedsAttentionSensor)]
    assert {e.unique_id: e.is_on for e in located} == {
        "test_kp_loc_tent_needs_attention": True,
        "test_kp_loc_bed_needs_attention": True,
        "test_kp_loc_shelf_needs_attention": False,
    }
    [care] = [e for e in added if isinstance(e, CareOverdueSensor)]
    assert care.is_on is True
    assert care.extra_state_attributes == {"overdue_count": 3}


# --- Todo list and calendar ---


def _todo(tasks: list[dict[str, Any]], api: Any = None) -> KamerplanterTodoList:
    return KamerplanterTodoList(_coord(tasks), _entry(), api)


def test_todo_due_is_a_local_date() -> None:
    items = _todo(
        _normalized(_task("a", "2026-06-10T23:30:00Z"), _task("b", None))
    ).todo_items
    assert [type(i.due) for i in items] == [date, type(None)]
    assert items[0].due == date(2026, 6, 11)


@pytest.mark.parametrize("known", [True, False])
async def test_todo_completion_reports_missing_photo(hass, known: bool) -> None:
    """The to-do list raises the same translated error as the service."""
    api = MagicMock()
    api.async_complete_task = AsyncMock(side_effect=KamerplanterPhotoRequiredError)
    todo = _todo(_normalized(_task("a", requires_photo=True)) if known else [], api)

    with pytest.raises(ServiceValidationError) as err:
        await todo.async_update_todo_item(
            TodoItem(uid="a", summary="a", status=TodoItemStatus.COMPLETED)
        )

    assert err.value.translation_key == "photo_required"
    api.async_complete_task.assert_awaited_once_with("a")


@pytest.mark.parametrize(
    ("category", "icon"),
    [
        ("care_reminder", "\U0001fab4"),
        ("ipm", "\U0001f41b"),
        ("pruning", "\u2702\ufe0f"),
        ("something_new", "\U0001f4cc"),
        (None, "\U0001f4cc"),
    ],
)
async def test_calendar_event(hass, category: str | None, icon: str) -> None:
    """Events sit on the local due day and carry the category's icon."""
    data = _normalized(
        _task("a", "2026-06-10T23:30:00Z", category=category), _task("b")
    )
    calendar = KamerplanterTaskCalendar(hass, _entry(), _coord(data))

    events = await calendar.async_get_events(
        hass,
        datetime(2026, 6, 1, tzinfo=timezone.utc),
        datetime(2026, 6, 30, tzinfo=timezone.utc),
    )

    assert [(e.summary, e.start) for e in events] == [(f"{icon} a", date(2026, 6, 11))]
    assert calendar.event is not None


async def test_midnight_utc_due_is_a_calendar_day(hass, freezer) -> None:
    """West of UTC a day-granular task keeps its day instead of the eve."""
    await hass.config.async_set_time_zone("America/New_York")
    freezer.move_to("2026-06-10T15:00:00+00:00")

    [day, instant] = _normalized(
        _task("day", "2026-06-10T00:00:00Z"), _task("instant", "2026-06-10T02:00:00Z")
    )

    assert (day["_due_on"], day["_days_overdue"]) == (date(2026, 6, 10), 0)
    # A real instant still falls on its local day: 22:00 on 9 June.
    assert (instant["_due_on"], instant["_days_overdue"]) == (date(2026, 6, 9), 1)


def test_duplicate_care_reminders_collapse() -> None:
    """Two open care reminders of one name count once; other tasks stay."""
    tasks = _normalized(
        _task(
            "old", "2026-06-01T00:00:00Z", category="care_reminder", name="P — watering"
        ),
        _task(
            "new",
            "2026-06-01T00:00:00Z",
            category="care_reminder",
            name="P — watering",
            entity_key="p1",
        ),
        _task("x", "2026-06-01T00:00:00Z", category="pruning", name="P — watering"),
        _task("y", "2026-06-01T00:00:00Z", category="pruning", name="P — watering"),
    )

    assert [t["key"] for t in drop_duplicate_care_tasks(tasks)] == ["new", "x", "y"]


def test_task_without_entity_type_links_to_a_known_plant() -> None:
    """An old record without entity_type gets plant_key when its key is a plant."""
    tasks = _normalized(_task("a", entity_key="p1"), _task("b", entity_key="tank-1"))
    annotate_tasks_with_names(tasks, [{"key": "p1", "instance_id": "P-1"}])

    assert [t.get("plant_key") for t in tasks] == ["p1", None]
