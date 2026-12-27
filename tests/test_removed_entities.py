"""Tests for removing registry entries of entities that no longer exist."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.kamerplanter import _async_remove_dropped_entities
from custom_components.kamerplanter.api import KamerplanterConnectionError
from custom_components.kamerplanter.const import DOMAIN


def _register(
    hass: HomeAssistant, entry: MockConfigEntry, platform: str, suffix: str
) -> str:
    return (
        er.async_get(hass)
        .async_get_or_create(
            platform, DOMAIN, f"{entry.entry_id}_{suffix}", config_entry=entry
        )
        .entity_id
    )


async def test_setup_removes_sensor_offline(
    hass: HomeAssistant, mock_api, mock_config_entry_data: dict[str, Any]
) -> None:
    """Setup drops the old entity, does not recreate it and keeps the others."""
    entry = MockConfigEntry(domain=DOMAIN, data=mock_config_entry_data)
    entry.add_to_hass(hass)
    other = MockConfigEntry(domain=DOMAIN, data=mock_config_entry_data)
    other.add_to_hass(hass)
    dropped = _register(hass, entry, "binary_sensor", "kp_sensor_offline")
    kept = _register(hass, entry, "binary_sensor", "kp_care_overdue")
    foreign = _register(hass, other, "binary_sensor", "kp_sensor_offline")
    registry = er.async_get(hass)
    # The http component is not loaded; serving the cards is not under test.
    hass.http = MagicMock(async_register_static_paths=AsyncMock())
    hass.http.app.router.routes.return_value = []

    with (
        patch(
            "custom_components.kamerplanter.KamerplanterApi",
            return_value=mock_api,
        ),
        patch("homeassistant.setup.async_process_deps_reqs"),
    ):
        # Only this entry: setting up one entry sets up the whole domain.
        other.mock_state(hass, ConfigEntryState.LOADED)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        assert registry.async_get(dropped) is None
        assert registry.async_get(kept) is not None
        assert registry.async_get(foreign) is not None

        # A second setup changes nothing.
        before = set(registry.entities)
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()

    assert set(registry.entities) == before
    assert not registry.async_get_entity_id(
        "binary_sensor", DOMAIN, f"{entry.entry_id}_kp_sensor_offline"
    )


async def test_removal_does_not_need_the_backend(
    hass: HomeAssistant, mock_api, mock_config_entry_data: dict[str, Any]
) -> None:
    """An unreachable backend does not keep the orphaned entry alive."""
    entry = MockConfigEntry(domain=DOMAIN, data=mock_config_entry_data)
    entry.add_to_hass(hass)
    dropped = _register(hass, entry, "binary_sensor", "kp_sensor_offline")
    mock_api.async_get_planting_runs = AsyncMock(
        side_effect=KamerplanterConnectionError("down")
    )

    with patch("custom_components.kamerplanter.KamerplanterApi", return_value=mock_api):
        await hass.config_entries.async_setup(entry.entry_id)

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert er.async_get(hass).async_get(dropped) is None


async def test_removal_without_old_entity_is_a_noop(hass: HomeAssistant) -> None:
    """New installations have nothing to remove."""
    entry = MockConfigEntry(domain=DOMAIN, data={})
    entry.add_to_hass(hass)
    kept = _register(hass, entry, "binary_sensor", "kp_care_overdue")

    _async_remove_dropped_entities(hass, entry)
    _async_remove_dropped_entities(hass, entry)

    assert er.async_get(hass).async_get(kept) is not None
