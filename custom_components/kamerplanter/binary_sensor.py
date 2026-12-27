"""Binary sensor entities for the Kamerplanter integration."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .coordinator import (
    IPM_ALERT_LEVELS,
    KamerplanterAlertCoordinator,
    KamerplanterIpmCoordinator,
    KamerplanterLocationCoordinator,
    KamerplanterWeatherCoordinator,
)
from .entity import (
    KamerplanterEntity,
    _slugify_key,
    find_by_key,
    location_device_info,
    plant_device_info,
    server_device_info,
    site_device_info,
)

PARALLEL_UPDATES = 0  # CoordinatorEntity — no own polling


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Kamerplanter binary sensor entities."""
    coordinators = entry.runtime_data.coordinators
    alert_coordinator: KamerplanterAlertCoordinator = coordinators["alerts"]
    plant_coordinator = coordinators["plants"]
    loc_coordinator: KamerplanterLocationCoordinator = coordinators["locations"]
    ipm_coordinator: KamerplanterIpmCoordinator | None = coordinators.get("ipm")
    weather_coordinator: KamerplanterWeatherCoordinator | None = coordinators.get(
        "weather"
    )

    entities: list[BinarySensorEntity] = []

    # IPM binary sensors (REQ-010) — one harvest-safe + one pest-alert per plant
    if ipm_coordinator is not None and plant_coordinator.data:
        ipm_plant_lookup: dict[str, dict[str, Any]] = {
            p["key"]: p for p in plant_coordinator.data if not p.get("removed_on")
        }
        for plant_key, plant in ipm_plant_lookup.items():
            dev = plant_device_info(entry, plant)
            entities.append(
                PlantHarvestSafeSensor(ipm_coordinator, entry, plant_key, dev)
            )
            entities.append(
                PlantPestAlertSensor(ipm_coordinator, entry, plant_key, dev)
            )

    # Plant attention sensors (derived from overdue tasks) — one per plant, so
    # a plant that becomes overdue after setup has its sensor already.
    for plant in plant_coordinator.data or []:
        if plant.get("removed_on"):
            continue
        entities.append(
            PlantNeedsAttentionSensor(
                alert_coordinator, entry, plant["key"], plant_device_info(entry, plant)
            )
        )

    # Location needs-attention sensors
    if loc_coordinator.data:
        for loc in loc_coordinator.data:
            loc_key = loc.get("key") or loc.get("_key", "")
            if not loc_key:
                continue
            if (
                loc.get("_active_run_count", 0) > 0
                or loc.get("_active_plant_count", 0) > 0
            ):
                dev = location_device_info(entry, loc)
                entities.append(
                    LocationNeedsAttentionSensor(
                        alert_coordinator, loc_coordinator, entry, loc_key, dev
                    )
                )

    # Per-site proactive frost-forecast sensors (issue #53)
    if weather_coordinator is not None and weather_coordinator.data:
        for site in weather_coordinator.data:
            site_key = site.get("key") or site.get("_key", "")
            if not site_key:
                continue
            dev = site_device_info(entry, site)
            entities.append(
                SiteFrostForecastSensor(weather_coordinator, entry, site_key, dev)
            )

    # Global sensor offline — under server device
    srv_dev = server_device_info(entry)
    entities.append(SensorOfflineSensor(alert_coordinator, entry, srv_dev))

    # Care overdue — true when at least one task is overdue (REQ-030)
    entities.append(CareOverdueSensor(alert_coordinator, entry, srv_dev))

    async_add_entities(entities)


class PlantNeedsAttentionSensor(KamerplanterEntity, RestoreEntity, BinarySensorEntity):
    """Binary sensor indicating a plant needs attention."""

    _attr_translation_key = "needs_attention"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(
        self,
        coordinator: KamerplanterAlertCoordinator,
        entry: ConfigEntry,
        plant_key: str,
        device_info: DeviceInfo,
    ) -> None:
        super().__init__(coordinator, entry.entry_id, device_info)
        self._plant_key = plant_key
        slug = _slugify_key(plant_key)
        self._attr_unique_id = f"{entry.entry_id}_kp_{slug}_needs_attention"

    @callback
    def _handle_coordinator_update(self) -> None:
        if self.coordinator.data:
            self._attr_is_on = any(
                a.get("plant_key") == self._plant_key for a in self.coordinator.data
            )
        else:
            self._attr_is_on = False
        self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last and last.state not in ("unknown", "unavailable", ""):
            self._attr_is_on = last.state == "on"
            self.async_write_ha_state()
        # The coordinator only notifies on changed data, so start from its
        # current data instead of waiting on the restored state.
        if self.coordinator.data is not None:
            self._handle_coordinator_update()


class SensorOfflineSensor(KamerplanterEntity, RestoreEntity, BinarySensorEntity):
    """Binary sensor indicating sensor connectivity issues."""

    _attr_translation_key = "sensor_offline"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self,
        coordinator: KamerplanterAlertCoordinator,
        entry: ConfigEntry,
        device_info: DeviceInfo,
    ) -> None:
        super().__init__(coordinator, entry.entry_id, device_info)
        self._attr_unique_id = f"{entry.entry_id}_kp_sensor_offline"

    @callback
    def _handle_coordinator_update(self) -> None:
        if self.coordinator.data:
            self._attr_is_on = any(
                a.get("type") == "sensor_offline" for a in self.coordinator.data
            )
        else:
            self._attr_is_on = False
        self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last and last.state not in ("unknown", "unavailable", ""):
            self._attr_is_on = last.state == "on"
            self.async_write_ha_state()


class LocationNeedsAttentionSensor(
    KamerplanterEntity, RestoreEntity, BinarySensorEntity
):
    """Binary sensor indicating a location needs attention."""

    _attr_translation_key = "needs_attention"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(
        self,
        alert_coordinator: KamerplanterAlertCoordinator,
        loc_coordinator: KamerplanterLocationCoordinator,
        entry: ConfigEntry,
        location_key: str,
        device_info: DeviceInfo,
    ) -> None:
        super().__init__(alert_coordinator, entry.entry_id, device_info)
        self._location_key = location_key
        self._loc_coordinator = loc_coordinator
        slug = _slugify_key(location_key)
        self._attr_unique_id = f"{entry.entry_id}_kp_loc_{slug}_needs_attention"

    def _get_location_plant_keys(self) -> set[str]:
        """Get all plant keys associated with this location."""
        plant_keys: set[str] = set()
        if not self._loc_coordinator.data:
            return plant_keys
        for loc in self._loc_coordinator.data:
            key = loc.get("key") or loc.get("_key", "")
            if key != self._location_key:
                continue
            for plant in loc.get("_active_plants", []):
                pk = plant.get("key")
                if pk:
                    plant_keys.add(pk)
            break
        return plant_keys

    @callback
    def _handle_coordinator_update(self) -> None:
        if self.coordinator.data:
            plant_keys = self._get_location_plant_keys()
            self._attr_is_on = any(
                a.get("plant_key") in plant_keys
                or a.get("location_key") == self._location_key
                for a in self.coordinator.data
            )
        else:
            self._attr_is_on = False
        self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last and last.state not in ("unknown", "unavailable", ""):
            self._attr_is_on = last.state == "on"
            self.async_write_ha_state()
        # The coordinator only notifies on changed data, so start from its
        # current data instead of waiting on the restored state.
        if self.coordinator.data is not None:
            self._handle_coordinator_update()


class CareOverdueSensor(KamerplanterEntity, RestoreEntity, BinarySensorEntity):
    """Binary sensor indicating at least one care task is overdue (REQ-030)."""

    _attr_translation_key = "care_overdue"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(
        self,
        coordinator: KamerplanterAlertCoordinator,
        entry: ConfigEntry,
        device_info: DeviceInfo,
    ) -> None:
        super().__init__(coordinator, entry.entry_id, device_info)
        self._attr_unique_id = f"{entry.entry_id}_kp_care_overdue"

    @callback
    def _handle_coordinator_update(self) -> None:
        if self.coordinator.data:
            self._attr_is_on = len(self.coordinator.data) > 0
            self._attr_extra_state_attributes = {
                "overdue_count": len(self.coordinator.data),
            }
        else:
            self._attr_is_on = False
            self._attr_extra_state_attributes = {"overdue_count": 0}
        self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last and last.state not in ("unknown", "unavailable", ""):
            self._attr_is_on = last.state == "on"
            self.async_write_ha_state()
        # The coordinator only notifies on changed data, so start from its
        # current data instead of waiting on the restored state.
        if self.coordinator.data is not None:
            self._handle_coordinator_update()


class _IpmPlantBinarySensor(KamerplanterEntity, RestoreEntity, BinarySensorEntity):
    """Base for plant-scoped IPM binary sensors backed by the IPM coordinator."""

    def __init__(
        self,
        coordinator: KamerplanterIpmCoordinator,
        entry: ConfigEntry,
        plant_key: str,
        device_info: DeviceInfo,
    ) -> None:
        super().__init__(coordinator, entry.entry_id, device_info)
        self._plant_key = plant_key

    def _find_record(self) -> dict[str, Any] | None:
        return find_by_key(self.coordinator.data, self._plant_key)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        # Restore only without data (an empty list is data): showing a restored
        # "safe to harvest" first could trigger automations on a stale answer.
        if self.coordinator.data is not None:
            self._handle_coordinator_update()
            return
        last = await self.async_get_last_state()
        if last and last.state not in ("unknown", "unavailable", ""):
            self._attr_is_on = last.state == "on"
            self.async_write_ha_state()


class PlantHarvestSafeSensor(_IpmPlantBinarySensor):
    """Binary sensor indicating a plant is safe to harvest (no active Karenz).

    ``on`` = harvestable, ``unknown`` = the backend gave no answer. No
    device_class so the on-state reads as the positive "safe to harvest"
    condition rather than a problem.
    """

    _attr_translation_key = "harvest_safe"

    def __init__(
        self,
        coordinator: KamerplanterIpmCoordinator,
        entry: ConfigEntry,
        plant_key: str,
        device_info: DeviceInfo,
    ) -> None:
        super().__init__(coordinator, entry, plant_key, device_info)
        slug = _slugify_key(plant_key)
        self._attr_unique_id = f"{entry.entry_id}_kp_{slug}_harvest_safe"

    @callback
    def _handle_coordinator_update(self) -> None:
        record = self._find_record()
        if record is not None:
            can_harvest = record.get("can_harvest")
            self._attr_is_on = None if can_harvest is None else bool(can_harvest)
            self._attr_extra_state_attributes = {
                "blocking_treatments": record.get("blocking_treatments"),
                "karenz_safe_date": record.get("karenz_safe_date"),
            }
        else:
            self._attr_is_on = None
        self.async_write_ha_state()


class PlantPestAlertSensor(_IpmPlantBinarySensor):
    """Binary sensor that turns on when pest pressure reaches high/critical."""

    _attr_translation_key = "pest_alert"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(
        self,
        coordinator: KamerplanterIpmCoordinator,
        entry: ConfigEntry,
        plant_key: str,
        device_info: DeviceInfo,
    ) -> None:
        super().__init__(coordinator, entry, plant_key, device_info)
        slug = _slugify_key(plant_key)
        self._attr_unique_id = f"{entry.entry_id}_kp_{slug}_pest_alert"

    @callback
    def _handle_coordinator_update(self) -> None:
        record = self._find_record()
        if record is not None:
            level = record.get("pressure_level")
            self._attr_is_on = None if level is None else level in IPM_ALERT_LEVELS
            self._attr_extra_state_attributes = {
                "pressure_level": level,
                "detected_pest_keys": record.get("detected_pest_keys"),
            }
        else:
            self._attr_is_on = None
        self.async_write_ha_state()


class SiteFrostForecastSensor(KamerplanterEntity, RestoreEntity, BinarySensorEntity):
    """Proactive frost early-warning per site, from the weather forecast (issue #53).

    ``on`` = frost forecast within the horizon. State is ``unknown`` (``is_on``
    is ``None``) when the backend has no forecast source for the site (no
    coordinates / weather disabled), mirroring the backend's graceful ``None``
    semantics rather than reporting a misleading "no frost".
    """

    _attr_translation_key = "frost_forecast"
    _attr_device_class = BinarySensorDeviceClass.COLD

    def __init__(
        self,
        coordinator: KamerplanterWeatherCoordinator,
        entry: ConfigEntry,
        site_key: str,
        device_info: DeviceInfo,
    ) -> None:
        super().__init__(coordinator, entry.entry_id, device_info)
        self._site_key = site_key
        slug = _slugify_key(site_key)
        self._attr_unique_id = f"{entry.entry_id}_kp_site_{slug}_frost_forecast"

    def _find_record(self) -> dict[str, Any] | None:
        return find_by_key(self.coordinator.data, self._site_key)

    @callback
    def _handle_coordinator_update(self) -> None:
        record = self._find_record()
        if record is not None:
            warning = record.get("frost_warning")
            self._attr_is_on = None if warning is None else bool(warning)
            self._attr_extra_state_attributes = {
                "min_temperature": record.get("min_temperature"),
                "expected_date": record.get("expected_date"),
                "source": record.get("source"),
            }
        else:
            self._attr_is_on = None
        self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last and last.state not in ("unknown", "unavailable", ""):
            self._attr_is_on = last.state == "on"
            self.async_write_ha_state()
        if self.coordinator.data:
            self._handle_coordinator_update()
