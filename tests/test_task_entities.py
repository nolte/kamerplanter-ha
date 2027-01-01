"""Task-driven entities of a real config entry, from setup to later polls."""

from __future__ import annotations

import json
from copy import deepcopy
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.kamerplanter.const import DOMAIN
from custom_components.kamerplanter.coordinator import TaskList

# One minute before midnight in Berlin.
EVENING = "2026-06-10T21:59:00+00:00"


class Instance:
    """A set-up Kamerplanter entry whose open tasks a test can change."""

    def __init__(self, hass: HomeAssistant, entry: MockConfigEntry, api: Any) -> None:
        self.hass = hass
        self.entry = entry
        self.api = api
        self.tasks: list[dict[str, Any]] = []
        # A new copy per read, as the coordinator enriches what it gets.
        api.async_get_open_tasks = AsyncMock(side_effect=lambda: deepcopy(self.tasks))

    async def setup(self) -> None:
        with (
            patch(
                "custom_components.kamerplanter.KamerplanterApi", return_value=self.api
            ),
            patch("homeassistant.setup.async_process_deps_reqs"),
        ):
            assert await self.hass.config_entries.async_setup(self.entry.entry_id)
            await self.hass.async_block_till_done()

    async def poll(self, freezer: Any, seconds: int = 301) -> None:
        """Let the task interval pass."""
        freezer.tick(timedelta(seconds=seconds))
        async_fire_time_changed(self.hass, dt_util.utcnow())
        await self.hass.async_block_till_done()

    def state(self, platform: str, suffix: str) -> State:
        entity_id = er.async_get(self.hass).async_get_entity_id(
            platform, DOMAIN, f"{self.entry.entry_id}_kp_{suffix}"
        )
        assert entity_id, suffix
        state = self.hass.states.get(entity_id)
        assert state is not None
        return state


@pytest.fixture
async def instance(hass, mock_api, mock_config_entry_data, freezer) -> Instance:
    await hass.config.async_set_time_zone("Europe/Berlin")
    freezer.move_to(EVENING)
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=mock_config_entry_data,
        # Left over from a version that polled the alerts on their own.
        options={"poll_interval_alerts": 30},
    )
    entry.add_to_hass(hass)
    # The http component is not loaded; serving the cards is not under test.
    hass.http = MagicMock(async_register_static_paths=AsyncMock())
    hass.http.app.router.routes.return_value = []
    return Instance(hass, entry, mock_api)


def _plant_task(key: str, due: str | None, **extra: Any) -> dict[str, Any]:
    return {
        "key": key,
        "name": "PLANT-001 — watering",
        "category": "care_reminder",
        "status": "pending",
        "entity_type": "plant_instance",
        "entity_key": "plant-001",
        "due_date": due,
        **extra,
    }


async def test_alert_entities_turn_at_the_first_poll_of_a_day(
    instance: Instance, freezer
) -> None:
    """The day alone turns them: the backend data stays the same."""
    instance.tasks = [_plant_task("t1", "2026-06-10T00:00:00Z")]
    await instance.setup()

    def alerts() -> tuple[str, str, str]:
        return (
            instance.state("binary_sensor", "care_overdue").state,
            instance.state("binary_sensor", "plant_001_needs_attention").state,
            instance.state("sensor", "tasks_overdue").state,
        )

    # Correct right after the start, and read once for all task entities.
    assert alerts() == ("off", "off", "0")
    assert instance.api.async_get_open_tasks.await_count == 1

    # The old alert interval is not polled any more.
    await instance.poll(freezer, 40)
    assert instance.api.async_get_open_tasks.await_count == 1

    await instance.poll(freezer)
    assert instance.api.async_get_open_tasks.await_count == 2
    assert alerts() == ("on", "on", "1")
    care = instance.state("binary_sensor", "care_overdue")
    assert care.attributes["overdue_count"] == 1
    overdue = instance.state("sensor", "tasks_overdue")
    assert overdue.attributes["oldest_overdue_days"] == 1
    assert [p["task_key"] for p in overdue.attributes["plants"]] == ["t1"]

    instance.tasks = []
    await instance.poll(freezer)
    assert alerts() == ("off", "off", "0")
    overdue = instance.state("sensor", "tasks_overdue")
    assert overdue.attributes["plants"] == []
    assert overdue.attributes["oldest_overdue_days"] == 0


def _suggestion(key: str, due: str | None, **extra: Any) -> dict[str, Any]:
    return {
        "key": key,
        "name": f"Mulch {key}",
        "category": "watering",
        "status": "pending",
        "suggested": True,
        "suggestion_reason": "Dry week ahead",
        "entity_type": "plant_instance",
        "entity_key": "plant-001",
        "due_date": due,
        **extra,
    }


async def test_suggestions_have_their_own_sensor(instance: Instance, freezer) -> None:
    """Listed in their own sensor after the start and on every later change."""
    instance.tasks = [
        _suggestion("undated", None, suggestion_reason=None, entity_key=None),
        _suggestion("late", "2026-06-20T00:00:00Z"),
        _suggestion("overdue", "2026-06-01T00:00:00Z", status="in_progress"),
    ]
    await instance.setup()

    state = instance.state("sensor", "task_suggestions")
    assert state.state == "3"
    assert state.attributes["suggestions"] == [
        {
            "task_key": "overdue",
            "title": "Mulch overdue",
            "plant_name": "Tomate #1",
            "reason": "Dry week ahead",
            "due_date": "2026-06-01",
        },
        {
            "task_key": "late",
            "title": "Mulch late",
            "plant_name": "Tomate #1",
            "reason": "Dry week ahead",
            "due_date": "2026-06-20",
        },
        {
            "task_key": "undated",
            "title": "Mulch undated",
            "plant_name": "",
            "reason": "",
            "due_date": "",
        },
    ]

    # None of them is work to do.
    for platform, suffix, expected in (
        ("todo", "todo", "0"),
        ("calendar", "tasks_calendar", "off"),
        ("sensor", "tasks_overdue", "0"),
        ("sensor", "tasks_due_today", "0"),
        ("sensor", "next_watering", "unknown"),
        ("sensor", "plant_001_days_until_watering", "unknown"),
        ("binary_sensor", "care_overdue", "off"),
        ("binary_sensor", "plant_001_needs_attention", "off"),
    ):
        assert instance.state(platform, suffix).state == expected, suffix
    due_today = instance.state("sensor", "tasks_due_today")
    assert due_today.attributes["upcoming"] == []

    # Only the suggestions change: that alone has to reach the sensor.
    instance.tasks = instance.tasks[:2]
    await instance.poll(freezer)
    assert instance.state("sensor", "task_suggestions").state == "2"

    # Accepted: an ordinary task from now on.
    accepted = {**instance.tasks[1], "suggested": False, "suggestion_reason": None}
    instance.tasks = [accepted]
    await instance.poll(freezer)
    assert instance.state("sensor", "task_suggestions").state == "0"
    assert instance.state("todo", "todo").state == "1"


async def test_suggestion_attributes_stay_recordable(
    hass: HomeAssistant, instance: Instance
) -> None:
    """Many long suggestions stay below the recorder's attribute limit in bytes."""
    hass.config.language = "de"
    german = "Beet gründlich wässern. " * 200
    instance.tasks = [
        _suggestion(str(i), None, name_de=german, suggestion_reason=german)
        for i in range(60)
    ]
    await instance.setup()

    state = instance.state("sensor", "task_suggestions")
    assert state.state == "60"
    assert len(state.attributes["suggestions"]) == 20
    recorded = json.dumps(state.attributes["suggestions"], ensure_ascii=False)
    assert len(recorded.encode()) < 16384


async def test_suggested_care_is_named_after_the_plant(instance: Instance) -> None:
    instance.tasks = [
        _plant_task("t1", None, suggested=True),
        # Must not displace the open reminder of the same name.
        _plant_task("t2", "2026-06-12T00:00:00Z"),
    ]
    await instance.setup()

    [listed] = instance.state("sensor", "task_suggestions").attributes["suggestions"]
    assert listed["title"] == "Tomate #1 — watering"
    assert instance.state("todo", "todo").state == "1"


def test_task_list_compares_tasks_and_suggestions() -> None:
    """The coordinator skips its entities when the data is equal."""
    data = TaskList([{"key": "a"}], [{"key": "s"}])
    assert data == TaskList([{"key": "a"}], [{"key": "s"}])
    assert data != TaskList([{"key": "a"}])
    assert data != TaskList([], [{"key": "s"}])
    assert data != None  # noqa: E711 - the coordinator starts without data
    assert None != data  # noqa: E711


async def test_task_texts_are_german_in_a_german_home_assistant(
    hass: HomeAssistant, instance: Instance
) -> None:
    """To-do list, calendar and sensors show German; a switch takes one poll."""
    hass.config.language = "de"
    german = {
        "name": "Water the bed",
        "name_de": "Beet wässern",
        "instruction": "Slowly.",
        "instruction_de": "Langsam.",
        "entity_key": None,
    }
    instance.tasks = [
        _suggestion("open", "2026-06-10T20:00:00Z", **german, suggested=False),
        _suggestion("proposed", None, **german),
    ]
    await instance.setup()

    async def shown() -> tuple[str, ...]:
        todo = instance.state("todo", "todo").entity_id
        items = await hass.services.async_call(
            "todo",
            "get_items",
            {"entity_id": todo},
            blocking=True,
            return_response=True,
        )
        [item] = items[todo]["items"]
        calendar = instance.state("calendar", "tasks_calendar").attributes
        suggestions = instance.state("sensor", "task_suggestions").attributes
        return (
            item["summary"],
            item["description"].splitlines()[0],
            calendar["message"].split(" ", 1)[1],
            calendar["description"].splitlines()[0],
            suggestions["suggestions"][0]["title"],
            # Found by the English word in ``name``.
            instance.state("sensor", "next_watering").state,
        )

    name, text = "Beet wässern", "Langsam."
    assert await shown() == (name, text, name, text, name, name)
    due_today = instance.state("sensor", "tasks_due_today")
    assert due_today.attributes["summary"] == name

    hass.config.language = "en"
    await instance.entry.runtime_data.coordinators["tasks"].async_refresh()
    await hass.async_block_till_done()
    name, text = "Water the bed", "Slowly."
    assert await shown() == (name, text, name, text, name, name)
