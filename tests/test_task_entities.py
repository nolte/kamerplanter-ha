"""Task-driven entities of a real config entry, from setup to later polls."""

from __future__ import annotations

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
