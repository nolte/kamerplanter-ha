"""Sensor entities for the Kamerplanter integration."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, timezone
from math import inf
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfPrecipitationDepth, UnitOfTime, UnitOfVolume
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .coordinator import (
    KamerplanterLocationCoordinator,
    KamerplanterPlantCoordinator,
    KamerplanterTaskCoordinator,
)
from .entity import (
    KamerplanterEntity,
    _slugify_key,
    find_by_key,
    find_tank,
    location_device_info,
    plant_device_info,
    run_device_info,
    server_device_info,
    site_device_info,
    tank_device_info,
)
from .helpers import (
    dominant_phase,
    find_watering_task,
    plant_run_watering_date,
    run_schedule_next_dates,
    method_params_volume,
    overdue_tasks,
    parse_backend_datetime,
    phase_entry_weeks,
    phase_names_match,
    plant_display_name,
    resolve_plan_volume,
    run_timeline_rows,
    run_water_balance,
    watering_deferral_attributes,
)

PARALLEL_UPDATES = 0  # CoordinatorEntity — no own polling


def _slugify_label(label: str) -> str:
    """Convert a free-text label to a valid HA entity-id fragment.

    Transliterates umlauts, strips non-alphanumeric chars, collapses underscores.
    """
    # NFD decompose → strip combining marks (ä→a, ö→o, ü→u, ß stays)
    label = label.replace("ß", "ss")
    nfkd = unicodedata.normalize("NFKD", label)
    ascii_str = nfkd.encode("ascii", "ignore").decode("ascii")
    # Replace non-alphanumeric with underscore, collapse, strip edges
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", ascii_str).strip("_").lower()
    return slug


def _extract_channel_volume(
    channel: dict[str, Any],
    tanks: list[dict[str, Any]] | None = None,
) -> float | None:
    """Extract volume (liters) for a delivery channel.

    Priority:
    1. method_params.volume_per_feeding_liters (drench) or volume_per_spray_liters (foliar)
    2. First tank's volume_liters at the location (fertigation)
    3. Parse number from channel_id or label (e.g. "tank-60l" → 60, "10L Gießkanne" → 10)
    """
    # 1. From method_params
    plan_volume = method_params_volume(channel)
    if plan_volume is not None:
        return plan_volume

    # 2. From location tanks (for fertigation)
    method = channel.get("application_method", "")
    if method == "fertigation" and tanks:
        for tank in tanks:
            tv = tank.get("volume_liters")
            if tv and tv > 0:
                return float(tv)

    # 3. Parse from channel_id or label
    for text in (channel.get("channel_id", ""), channel.get("label", "")):
        # A number followed by a volume unit as a word of its own ("60L tank"),
        # not any digit before an "l" ("Kanal 2 links").
        m = re.search(r"(\d+(?:\.\d+)?)\s*(?:l|liter|litre)\b", text, re.IGNORECASE)
        if m:
            return float(m.group(1))

    return None


# Re-export for backwards compatibility (device info moved to entity.py)
__all__ = [
    "_slugify_key",
    "_slugify_label",
    "_extract_channel_volume",
    "plant_device_info",
    "run_device_info",
    "location_device_info",
    "tank_device_info",
    "server_device_info",
]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Kamerplanter sensor entities."""
    coordinators = entry.runtime_data.coordinators
    plant_coord: KamerplanterPlantCoordinator = coordinators["plants"]
    run_coord = coordinators.get("runs")
    loc_coord: KamerplanterLocationCoordinator = coordinators["locations"]
    task_coord: KamerplanterTaskCoordinator = coordinators["tasks"]
    ipm_coord = coordinators.get("ipm")
    weather_coord = coordinators.get("weather")

    entities: list[SensorEntity] = []

    # Plant instance sensors — only active (not removed)
    if plant_coord.data:
        for plant in plant_coord.data:
            if plant.get("removed_on"):
                continue
            key = plant["key"]
            dev = plant_device_info(entry, plant)
            entities.extend(
                [
                    PlantPhaseSensor(plant_coord, entry, key, dev),
                    PlantDaysInPhaseSensor(plant_coord, entry, key, dev),
                    PlantNutrientPlanSensor(plant_coord, entry, key, dev),
                    PlantPhaseTimelineSensor(plant_coord, entry, key, dev),
                    PlantNextPhaseSensor(plant_coord, entry, key, dev),
                    PlantActiveChannelsSensor(plant_coord, entry, key, dev),
                    PlantDaysUntilWateringSensor(
                        plant_coord, task_coord, run_coord, entry, key, dev
                    ),
                ]
            )
            # IPM sensors (REQ-010) — sourced from the IPM coordinator but
            # attached to the same plant device.
            if ipm_coord is not None:
                entities.extend(
                    [
                        PlantPestPressureSensor(ipm_coord, entry, key, dev),
                        PlantKarenzRemainingSensor(ipm_coord, entry, key, dev),
                        PlantLastInspectionDaysSensor(ipm_coord, entry, key, dev),
                    ]
                )

    # Plant channel sensors — one per delivery channel, dosages as attributes.
    # Channels are discovered dynamically: initial setup + listener for late arrivals.
    known_plant_channels: set[str] = set()

    def _discover_plant_channels() -> list[SensorEntity]:
        """Discover new plant channel entities from coordinator data."""
        new_entities: list[SensorEntity] = []
        if not plant_coord.data:
            return new_entities
        for plant in plant_coord.data:
            if plant.get("removed_on"):
                continue
            key = plant["key"]
            dev = plant_device_info(entry, plant)
            dosage_data = plant.get("_current_dosages")
            if dosage_data and isinstance(dosage_data, dict):
                for channel in dosage_data.get("channels", []):
                    ch_id = channel.get("channel_id", "")
                    uid = f"{key}_{ch_id}"
                    if uid in known_plant_channels:
                        continue
                    ch_label = channel.get("label", ch_id)
                    if any(
                        d.get("ml_per_liter") is not None
                        for d in channel.get("dosages", [])
                    ):
                        known_plant_channels.add(uid)
                        new_entities.append(
                            PlantChannelSensor(
                                plant_coord,
                                entry,
                                key,
                                dev,
                                ch_id,
                                ch_label,
                            )
                        )
        return new_entities

    # Initial discovery
    entities.extend(_discover_plant_channels())

    # Re-discover on each coordinator update (late-arriving channels)
    @callback
    def _on_plant_update() -> None:
        new = _discover_plant_channels()
        if new:
            async_add_entities(new)

    entry.async_on_unload(plant_coord.async_add_listener(_on_plant_update))

    # Planting run sensors — only active/planned runs
    if run_coord and run_coord.data:
        for run in run_coord.data:
            if run.get("status") in ("completed", "cancelled"):
                continue
            key = run["key"]
            dev = run_device_info(entry, run)
            entities.extend(
                [
                    RunStatusSensor(run_coord, entry, key, dev),
                    RunPlantCountSensor(run_coord, entry, key, dev),
                    RunNutrientPlanSensor(run_coord, entry, key, dev),
                    RunPhaseTimelineSensor(run_coord, entry, key, dev),
                    RunNextPhaseSensor(run_coord, entry, key, dev),
                    RunDaysUntilWateringSensor(run_coord, entry, key, dev),
                ]
            )
    # Run channel sensors — dynamic discovery (same pattern as plant channels)
    known_run_channels: set[str] = set()

    def _discover_run_channels() -> list[SensorEntity]:
        new_entities: list[SensorEntity] = []
        if not run_coord or not run_coord.data:
            return new_entities
        for run in run_coord.data:
            if run.get("status") in ("completed", "cancelled"):
                continue
            key = run["key"]
            dev = run_device_info(entry, run)
            for pe in run.get("_phase_entries", []):
                for channel in pe.get("delivery_channels", []):
                    ch_id = channel.get("channel_id", "")
                    if not ch_id:
                        continue
                    uid = f"{key}_{ch_id}"
                    if uid in known_run_channels:
                        continue
                    dosages: dict[str, float] = {}
                    for dosage in channel.get("fertilizer_dosages", []):
                        product = dosage.get(
                            "product_name", dosage.get("fertilizer_key", "?")
                        )
                        ml = dosage.get("ml_per_liter")
                        if product and ml is not None:
                            dosages[product] = ml
                    if dosages:
                        known_run_channels.add(uid)
                        new_entities.append(
                            RunChannelSensor(
                                run_coord,
                                entry,
                                key,
                                dev,
                                ch_id,
                                channel.get("label", ch_id),
                                dosages,
                                _extract_channel_volume(channel),
                            )
                        )
        return new_entities

    entities.extend(_discover_run_channels())

    @callback
    def _on_run_update() -> None:
        new = _discover_run_channels()
        if new:
            async_add_entities(new)

    if run_coord:
        entry.async_on_unload(run_coord.async_add_listener(_on_run_update))

    # Water balance sensors — discovered dynamically, because a run has a balance
    # only after the backend's next computation.
    known_water_balance: set[str] = set()
    # Known ones that were not current at some point, such as those of a finished
    # run. They are added again if they were removed along with their device.
    lapsed_water_balance: set[str] = set()
    entity_reg = er.async_get(hass)

    def _discover_water_balance() -> list[SensorEntity]:
        sites = [
            site
            for site in (weather_coord.data if weather_coord else None) or []
            if "water_balance" in site
        ]
        if not sites:
            return []
        candidates: list[SensorEntity] = [
            SiteRainYesterdaySensor(
                weather_coord, entry, site["key"], site_device_info(entry, site)
            )
            for site in sites
        ]
        for run in (run_coord.data if run_coord else None) or []:
            if run.get("status") in ("completed", "cancelled"):
                continue
            has_balance = bool(run_water_balance(sites, run["key"])[0])
            dev = run_device_info(entry, run)
            for description in RUN_WATER_BALANCE_SENSORS:
                sensor = RunWaterBalanceSensor(
                    weather_coord, entry, run["key"], description, dev
                )
                # A run that had a balance before keeps its sensors after a
                # restart, also while today's computation is still due.
                if has_balance or entity_reg.async_get_entity_id(
                    "sensor", DOMAIN, sensor.unique_id
                ):
                    candidates.append(sensor)
        current = {sensor.unique_id for sensor in candidates}
        lapsed_water_balance.update(known_water_balance - current)
        new = [
            sensor
            for sensor in candidates
            if sensor.unique_id not in known_water_balance
            or (
                sensor.unique_id in lapsed_water_balance
                and not entity_reg.async_get_entity_id(
                    "sensor", DOMAIN, sensor.unique_id
                )
            )
        ]
        lapsed_water_balance.difference_update(current)
        known_water_balance.update(current)
        return new

    entities.extend(_discover_water_balance())

    @callback
    def _on_water_balance_update() -> None:
        new = _discover_water_balance()
        if new:
            async_add_entities(new)

    for coordinator in (weather_coord, run_coord):
        if coordinator:
            entry.async_on_unload(
                coordinator.async_add_listener(_on_water_balance_update)
            )

    # Location sensors — each location becomes a device
    if loc_coord.data:
        for loc in loc_coord.data:
            loc_key = loc.get("key") or loc.get("_key", "")
            if not loc_key:
                continue
            dev = location_device_info(entry, loc)
            entities.extend(
                [
                    LocationTypeSensor(loc_coord, entry, loc_key, dev),
                    LocationActiveRunCountSensor(loc_coord, entry, loc_key, dev),
                    LocationActivePlantCountSensor(loc_coord, entry, loc_key, dev),
                ]
            )
            # When an active run is assigned, add run-like sensors
            primary_run = loc.get("_primary_run")
            if primary_run:
                entities.extend(
                    [
                        LocationRunPhaseSensor(loc_coord, entry, loc_key, dev),
                        LocationRunDaysInPhaseSensor(loc_coord, entry, loc_key, dev),
                        LocationRunNutrientPlanSensor(loc_coord, entry, loc_key, dev),
                        LocationRunNextPhaseSensor(loc_coord, entry, loc_key, dev),
                        LocationRunPhaseTimelineSensor(loc_coord, entry, loc_key, dev),
                    ]
                )
    # Location channel sensors — dynamic discovery
    known_loc_channels: set[str] = set()

    def _discover_loc_channels() -> list[SensorEntity]:
        new_entities: list[SensorEntity] = []
        if not loc_coord.data:
            return new_entities
        for loc in loc_coord.data:
            loc_key = loc.get("key") or loc.get("_key", "")
            primary_run = loc.get("_primary_run")
            if not loc_key or not primary_run:
                continue
            dev = location_device_info(entry, loc)
            current_entries = primary_run.get(
                "_current_phase_entries",
                primary_run.get("_phase_entries", []),
            )
            loc_tanks = loc.get("_tanks", [])
            for pe in current_entries:
                for channel in pe.get("delivery_channels", []):
                    ch_id = channel.get("channel_id", "")
                    if not ch_id:
                        continue
                    uid = f"{loc_key}_{ch_id}"
                    if uid in known_loc_channels:
                        continue
                    dosages: dict[str, float] = {}
                    for dosage in channel.get("fertilizer_dosages", []):
                        product = dosage.get(
                            "product_name", dosage.get("fertilizer_key", "?")
                        )
                        ml = dosage.get("ml_per_liter")
                        if product and ml is not None:
                            dosages[product] = ml
                    if dosages:
                        known_loc_channels.add(uid)
                        new_entities.append(
                            LocationChannelSensor(
                                loc_coord,
                                entry,
                                loc_key,
                                dev,
                                ch_id,
                                channel.get("label", ch_id),
                                dosages,
                                _extract_channel_volume(channel, loc_tanks),
                            )
                        )
        return new_entities

    entities.extend(_discover_loc_channels())

    @callback
    def _on_loc_update() -> None:
        new = _discover_loc_channels()
        if new:
            async_add_entities(new)

    entry.async_on_unload(loc_coord.async_add_listener(_on_loc_update))

    # Legacy tank sensor under location (kept for backwards compat)
    if loc_coord.data:
        for loc in loc_coord.data:
            loc_key = loc.get("key") or loc.get("_key", "")
            if not loc_key:
                continue
            dev = location_device_info(entry, loc)
            for tank in loc.get("_tanks", []):
                tank_key = tank.get("key", "")
                if tank_key:
                    entities.append(
                        LocationTankSensor(loc_coord, entry, loc_key, tank_key, dev)
                    )
                    if tank.get("volume_liters"):
                        entities.append(
                            LocationTankVolumeSensor(
                                loc_coord, entry, loc_key, tank_key, dev
                            )
                        )

    # --- Standalone Tank devices ---
    # Iterates every location entry's ``_tanks``, including the synthetic keyless
    # holder that carries HA-published tanks whose location is not published
    # (issue #59). ``seen_tanks`` de-duplicates tanks that could reach here via
    # both a published location and the holder.
    seen_tanks: set[str] = set()
    if loc_coord.data:
        for loc in loc_coord.data:
            for tank in loc.get("_tanks", []):
                tank_key = tank.get("key", "")
                if not tank_key or tank_key in seen_tanks:
                    continue
                seen_tanks.add(tank_key)
                loc_key = loc.get("key") or loc.get("_key", "")
                t_dev = tank_device_info(entry, tank, loc)

                # Info sensor with HA entity IDs from KA + fill data
                entities.append(
                    TankInfoSensor(loc_coord, entry, tank_key, loc_key, t_dev)
                )
                # Volume sensor (tank capacity in liters)
                entities.append(
                    TankVolumeSensor(loc_coord, entry, tank_key, loc_key, t_dev)
                )
                # Missing when the backend has no route for it
                if "_maintenance" in tank:
                    entities.append(
                        TankNextMaintenanceSensor(loc_coord, entry, tank_key, t_dev)
                    )

    # --- Task / care notification sensors (REQ-030) ---
    srv_dev = server_device_info(entry)
    entities.extend(
        [
            TasksDueTodaySensor(task_coord, entry, srv_dev),
            TasksOverdueSensor(task_coord, entry, srv_dev),
            TaskSuggestionsSensor(task_coord, entry, srv_dev),
            NextWateringSensor(task_coord, entry, srv_dev),
        ]
    )

    async_add_entities(entities)


# --- Base class ---


class KpSensorBase(KamerplanterEntity, SensorEntity):
    """Base class for Kamerplanter sensor entities."""

    def __init__(
        self,
        coordinator: Any,
        entry: ConfigEntry,
        resource_key: str,
        suffix: str,
        device_info: DeviceInfo,
    ) -> None:
        super().__init__(coordinator, entry.entry_id, device_info)
        self._resource_key = resource_key
        self._entry = entry
        slug = _slugify_key(resource_key)
        self._attr_unique_id = f"{entry.entry_id}_kp_{slug}_{suffix}"

    def _find_resource(self) -> dict[str, Any] | None:
        return find_by_key(self.coordinator.data, self._resource_key)

    @property
    def available(self) -> bool:
        """Return True only while the backing resource exists in coordinator data.

        Resource-bound sensors (plant / run / location / tank) become
        ``unavailable`` when their element drops out of the coordinator data —
        e.g. a plant is archived — instead of exposing a stale last value
        (HA-SPEC-ENTITY §6 / HA-SPEC-DEVICE §7.2).
        """
        return super().available and self._find_resource() is not None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        # Populate state immediately from existing coordinator data
        if self.coordinator.data:
            self._handle_coordinator_update()


# --- Plant sensors ---


class PlantPhaseSensor(KpSensorBase):
    """Current growth phase."""

    _attr_translation_key = "phase"

    def __init__(
        self, coordinator: Any, entry: ConfigEntry, key: str, dev: DeviceInfo
    ) -> None:
        super().__init__(coordinator, entry, key, "phase", dev)

    @callback
    def _handle_coordinator_update(self) -> None:
        resource = self._find_resource()
        if resource:
            self._attr_native_value = resource.get("current_phase", "unknown")
        self.async_write_ha_state()


class PlantDaysInPhaseSensor(KpSensorBase):
    """Days in current phase."""

    _attr_translation_key = "days_in_phase"
    _attr_native_unit_of_measurement = UnitOfTime.DAYS
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self, coordinator: Any, entry: ConfigEntry, key: str, dev: DeviceInfo
    ) -> None:
        super().__init__(coordinator, entry, key, "days_in_phase", dev)

    @callback
    def _handle_coordinator_update(self) -> None:
        resource = self._find_resource()
        if resource:
            entered = parse_backend_datetime(resource.get("current_phase_started_at"))
            self._attr_native_value = (
                (datetime.now(tz=timezone.utc) - entered).days if entered else None
            )
        self.async_write_ha_state()


class PlantNutrientPlanSensor(KpSensorBase):
    """Assigned nutrient plan name."""

    _attr_translation_key = "nutrient_plan"

    def __init__(
        self, coordinator: Any, entry: ConfigEntry, key: str, dev: DeviceInfo
    ) -> None:
        super().__init__(coordinator, entry, key, "nutrient_plan", dev)

    @callback
    def _handle_coordinator_update(self) -> None:
        resource = self._find_resource()
        if resource:
            plan = resource.get("_nutrient_plan")
            self._attr_native_value = plan.get("name") if plan else None
        self.async_write_ha_state()


class PlantChannelSensor(KpSensorBase):
    """Delivery channel sensor grouping all fertilizer dosages as attributes."""

    _attr_translation_key = "channel_mix"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self,
        coordinator: Any,
        entry: ConfigEntry,
        key: str,
        dev: DeviceInfo,
        channel_id: str,
        channel_label: str,
    ) -> None:
        suffix = _slugify_label(channel_id)
        super().__init__(coordinator, entry, key, f"{suffix}_mix", dev)
        self._attr_name = channel_label
        self._channel_id = channel_id
        resource = self._find_resource()
        if resource:
            self._update_from_dosages(resource)

    def _update_from_dosages(self, plant: dict[str, Any]) -> None:
        """Set the dosages, plan week and volume (names as in RunChannelSensor)."""
        channels = (plant.get("_current_dosages") or {}).get("channels", [])
        channel = next(
            (c for c in channels if c.get("channel_id") == self._channel_id), None
        )
        attrs: dict[str, Any] = {
            "plant_key": self._resource_key,
            "channel_id": self._channel_id,
        }
        dosages: dict[str, float] = {}
        if channel:
            dosages = {
                d.get("product_name", d.get("fertilizer_key", "?")): d["ml_per_liter"]
                for d in channel.get("dosages", [])
                if d.get("ml_per_liter") is not None
            }
            attrs |= {f"{name} (ml/L)": val for name, val in dosages.items()}
            # The dosages answer has no volume parameters, so the plan comes first.
            volume = resolve_plan_volume(
                plant, self._channel_id
            ) or _extract_channel_volume(channel)
            if volume:
                attrs["volume_liters"] = volume
        week = plant.get("_current_week")
        if week is not None:
            attrs["current_week"] = week
        self._attr_native_value = len(dosages)
        self._attr_extra_state_attributes = attrs

    @callback
    def _handle_coordinator_update(self) -> None:
        resource = self._find_resource()
        if resource:
            self._update_from_dosages(resource)
        self.async_write_ha_state()


class PlantActiveChannelsSensor(KpSensorBase):
    """Overview sensor listing all active delivery channels for a plant."""

    _attr_translation_key = "active_channels"

    def __init__(
        self, coordinator: Any, entry: ConfigEntry, key: str, dev: DeviceInfo
    ) -> None:
        super().__init__(coordinator, entry, key, "active_channels", dev)
        resource = self._find_resource()
        if resource:
            self._update_from_channels(resource)

    def _update_from_channels(self, plant: dict[str, Any]) -> None:
        channels = plant.get("_active_channels", [])
        self._attr_native_value = len(channels)
        attrs: dict[str, Any] = {"plant_key": self._resource_key, "channel_ids": []}
        for ch in channels:
            ch_id = ch.get("channel_id", "")
            attrs["channel_ids"].append(ch_id)
            dosage_summary = {
                d.get("product_name", d.get("fertilizer_key", "?")): d.get(
                    "ml_per_liter"
                )
                for d in ch.get("dosages", [])
                if d.get("ml_per_liter") is not None
            }
            attrs[ch_id] = {
                "label": ch.get("label", ch_id),
                "application_method": ch.get("application_method", ""),
                "target_ec_ms": ch.get("target_ec_ms"),
                "target_ph": ch.get("target_ph"),
                "phase_name": ch.get("phase_name", ""),
                "week_start": ch.get("week_start"),
                "week_end": ch.get("week_end"),
                "dosages": dosage_summary,
            }
        self._attr_extra_state_attributes = attrs

    @callback
    def _handle_coordinator_update(self) -> None:
        resource = self._find_resource()
        if resource:
            self._update_from_channels(resource)
        else:
            self._attr_native_value = 0
            self._attr_extra_state_attributes = {
                "plant_key": self._resource_key,
                "channel_ids": [],
            }
        self.async_write_ha_state()


class PlantDaysUntilWateringSensor(KpSensorBase):
    """Days until next watering for a plant instance.

    The date is the due day of the plant's open watering task, so it includes
    the season, the growth phase and a deferral the backend applied. It comes
    from the task coordinator; the plant coordinator supplies the rest. A plant
    watered by the schedule of its active run has no such task and takes the
    run's next date. Without either there is no known date and the state is
    unknown.
    """

    _attr_translation_key = "days_until_watering"
    _attr_native_unit_of_measurement = UnitOfTime.DAYS
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self,
        coordinator: Any,
        task_coordinator: KamerplanterTaskCoordinator,
        run_coordinator: Any | None,
        entry: ConfigEntry,
        key: str,
        dev: DeviceInfo,
    ) -> None:
        super().__init__(coordinator, entry, key, "days_until_watering", dev)
        self._task_coordinator = task_coordinator
        self._run_coordinator = run_coordinator

    @property
    def available(self) -> bool:
        """The state is only as current as the data it is read from."""
        return (
            super().available
            and self._task_coordinator.last_update_success
            and not (
                (self.extra_state_attributes or {}).get("source") == "run_schedule"
                and not self._run_coordinator.last_update_success
            )
        )

    async def async_added_to_hass(self) -> None:
        """Follow the task and the run coordinator as well."""
        await super().async_added_to_hass()
        for coordinator in (self._task_coordinator, self._run_coordinator):
            if coordinator:
                self.async_on_remove(
                    coordinator.async_add_listener(self._handle_coordinator_update)
                )

    @callback
    def _handle_coordinator_update(self) -> None:
        resource = self._find_resource()
        if resource:
            task = find_watering_task(self._task_coordinator.data, self._resource_key)
            today = dt_util.now().date()
            due_on: date | None = task["_due_on"] if task else None
            source = "care_task" if task else None
            if not task and self._run_coordinator:
                run_date = plant_run_watering_date(
                    resource, self._run_coordinator.data, today
                )
                if run_date:
                    due_on = date.fromisoformat(run_date)
                    source = "run_schedule"
            self._attr_native_value = (due_on - today).days if due_on else None
            self._attr_extra_state_attributes = {
                "next_watering_date": due_on.isoformat() if due_on else None,
                "last_watered": resource.get("_watering_last_date"),
                "interval_days": resource.get("_watering_interval_days"),
                "source": source,
                **watering_deferral_attributes(task),
            }
        self.async_write_ha_state()


class PlantPhaseTimelineSensor(KpSensorBase):
    """Phase timeline with all phases from history as structured attributes."""

    _attr_translation_key = "phase_timeline"

    def __init__(
        self, coordinator: Any, entry: ConfigEntry, key: str, dev: DeviceInfo
    ) -> None:
        super().__init__(coordinator, entry, key, "phase_timeline", dev)
        resource = self._find_resource()
        if resource:
            self._update_from_history(resource)

    def _update_from_history(self, plant: dict[str, Any]) -> None:
        history = plant.get("_phase_history", [])
        current_phase = plant.get("current_phase")
        current_started = plant.get("current_phase_started_at")

        phases: list[dict[str, Any]] = []
        seen_phases: set[str] = set()
        for h in history:
            entered = h.get("entered_at", "")
            exited = h.get("exited_at")
            days = h.get("actual_duration_days")
            if days is None and entered and not exited:
                entered_dt = (
                    datetime.fromisoformat(entered)
                    if isinstance(entered, str)
                    else entered
                )
                if hasattr(entered_dt, "tzinfo") and entered_dt.tzinfo is None:
                    entered_dt = entered_dt.replace(tzinfo=timezone.utc)
                days = (datetime.now(tz=timezone.utc) - entered_dt).days

            phase_name = h.get("phase_name", "unknown")
            entered_str = str(entered)[:10] if entered else None
            seen_phases.add(phase_name.lower())

            # Determine status
            if exited:
                status = "completed"
            elif phase_name.lower() == (current_phase or "").lower():
                status = "current"
            else:
                status = "unknown"

            phases.append(
                {
                    "phase": phase_name,
                    "status": status,
                    "started": entered_str,
                    "date": entered_str,
                    "days": days,
                }
            )

        # Fallback: if current_phase is not in history, synthesize an entry
        if current_phase and current_phase.lower() not in seen_phases:
            days_in = None
            started_str = None
            if current_started:
                try:
                    entered_dt = datetime.fromisoformat(current_started)
                    if entered_dt.tzinfo is None:
                        entered_dt = entered_dt.replace(tzinfo=timezone.utc)
                    days_in = (datetime.now(tz=timezone.utc) - entered_dt).days
                    started_str = str(current_started)[:10]
                except (ValueError, TypeError):
                    pass
            phases.append(
                {
                    "phase": current_phase,
                    "status": "current",
                    "started": started_str,
                    "date": started_str,
                    "days": days_in,
                }
            )

        current = next((p["phase"] for p in phases if p["status"] == "current"), None)
        if not current:
            completed = [p["phase"] for p in phases if p["status"] == "completed"]
            current = completed[-1] if completed else current_phase
        self._attr_native_value = current or "unknown"

        attrs: dict[str, Any] = {
            p["phase"]: {
                "status": p["status"],
                "started": p["started"],
                "date": p.get("date"),
                "days": p["days"],
            }
            for p in phases
        }

        # Add progress info for current phase (same attributes as RunPhaseTimelineSensor)
        if current_started:
            try:
                entered_dt = datetime.fromisoformat(current_started)
                if entered_dt.tzinfo is None:
                    entered_dt = entered_dt.replace(tzinfo=timezone.utc)
                days_in = (datetime.now(tz=timezone.utc) - entered_dt).days
                attrs["current_phase_name"] = current or "unknown"
                attrs["days_in_phase"] = days_in

                # Try to derive typical_duration_days from nutrient plan phase entries
                typical_days = self._resolve_typical_duration(plant, current)
                if typical_days and typical_days > 0:
                    planned_weeks = max(1, typical_days // 7)
                    week_in_phase = max(1, days_in // 7 + 1)
                    remaining_weeks = max(0, planned_weeks - week_in_phase)
                    progress_pct = round(min(100, (days_in / typical_days) * 100))
                    remaining_days = max(0, typical_days - days_in)

                    attrs["phase_week"] = week_in_phase
                    attrs["phase_planned_weeks"] = planned_weeks
                    attrs["phase_remaining_weeks"] = remaining_weeks
                    attrs["phase_progress_pct"] = progress_pct
                    attrs["typical_duration_days"] = typical_days
                    attrs["remaining_days"] = remaining_days

                # Overall week since grow start (first history entry)
                first_entered_str = None
                for h in history:
                    ea = h.get("entered_at")
                    if ea:
                        first_entered_str = ea
                        break
                if first_entered_str:
                    first_dt = datetime.fromisoformat(first_entered_str)
                    if first_dt.tzinfo is None:
                        first_dt = first_dt.replace(tzinfo=timezone.utc)
                    total_days = (datetime.now(tz=timezone.utc) - first_dt).days
                    attrs["overall_week"] = max(1, total_days // 7 + 1)
                    attrs["phase_week"] = attrs.get(
                        "phase_week", max(1, days_in // 7 + 1)
                    )

                    # Estimate days to harvest from nutrient plan total duration
                    total_planned = self._resolve_total_planned_days(plant)
                    if total_planned and total_planned > 0:
                        attrs["days_to_harvest"] = max(0, total_planned - total_days)

                # Next phase info from nutrient plan
                next_info = self._resolve_next_phase(plant, current)
                if next_info:
                    attrs["next_plan_phase"] = next_info["name"]
                    # Without a planned duration both are None, not "0 weeks".
                    attrs["next_plan_phase_weeks"] = next_info["weeks"]
                    attrs["weeks_until_next_phase"] = attrs.get("phase_remaining_weeks")

            except (ValueError, TypeError):
                pass

        self._attr_extra_state_attributes = attrs

    @staticmethod
    def _resolve_typical_duration(
        plant: dict[str, Any], current_phase: str | None
    ) -> int | None:
        """Try to find typical_duration_days for the current phase from the nutrient plan."""
        plan = plant.get("_nutrient_plan")
        if not plan or not current_phase:
            return None
        # Check phase entries for matching phase_name with week_start/week_end
        for entry in plan.get("phase_entries", []):
            pn = entry.get("phase_name", "")
            if pn.lower() == current_phase.lower():
                weeks = phase_entry_weeks(entry)
                if weeks:
                    return weeks * 7
        return None

    @staticmethod
    def _resolve_next_phase(
        plant: dict[str, Any],
        current_phase: str | None,
    ) -> dict[str, Any] | None:
        """Name the next phase and, where the plan covers it, its planned weeks.

        The name is the successor the backend resolved. When it names none, the
        nutrient plan's next entry stands in.
        """
        entries = (plant.get("_nutrient_plan") or {}).get("phase_entries", [])
        name = plant.get("_next_phase")
        if name:
            entry = next(
                (e for e in entries if phase_names_match(e.get("phase_name"), name)),
                None,
            )
            return {
                "name": name,
                "weeks": (phase_entry_weeks(entry) or None) if entry else None,
            }
        if not current_phase:
            return None
        found_current = False
        for entry in entries:
            pn = entry.get("phase_name", "")
            if found_current and pn.lower() != current_phase.lower():
                return {"name": pn, "weeks": phase_entry_weeks(entry) or None}
            if pn.lower() == current_phase.lower():
                found_current = True
        return None

    @staticmethod
    def _resolve_total_planned_days(plant: dict[str, Any]) -> int | None:
        """Estimate total grow duration from nutrient plan (last week_end * 7)."""
        plan = plant.get("_nutrient_plan")
        if not plan:
            return None
        max_week = 0
        for entry in plan.get("phase_entries", []):
            we = entry.get("week_end", 0)
            if we > max_week:
                max_week = we
        return max_week * 7 if max_week > 0 else None

    @callback
    def _handle_coordinator_update(self) -> None:
        resource = self._find_resource()
        if resource:
            self._update_from_history(resource)
        self.async_write_ha_state()


class PlantNextPhaseSensor(KpSensorBase):
    """Next upcoming phase after the current one."""

    _attr_translation_key = "next_phase"

    def __init__(
        self, coordinator: Any, entry: ConfigEntry, key: str, dev: DeviceInfo
    ) -> None:
        super().__init__(coordinator, entry, key, "next_phase", dev)
        resource = self._find_resource()
        if resource:
            self._update_from_history(resource)

    def _update_from_history(self, plant: dict[str, Any]) -> None:
        """Show the backend's successor, else the nutrient plan's next phase.

        The backend names a successor only for plants with transition rules; for
        a plant driven by a phase sequence it answers null today.
        """
        info = PlantPhaseTimelineSensor._resolve_next_phase(
            plant, plant.get("current_phase")
        )
        self._attr_native_value = info["name"] if info else None

    @callback
    def _handle_coordinator_update(self) -> None:
        resource = self._find_resource()
        if resource:
            self._update_from_history(resource)
        self.async_write_ha_state()


# --- Planting Run sensors ---


class RunStatusSensor(KpSensorBase):
    """Planting run status."""

    _attr_translation_key = "run_status"

    def __init__(
        self, coordinator: Any, entry: ConfigEntry, key: str, dev: DeviceInfo
    ) -> None:
        super().__init__(coordinator, entry, key, "status", dev)

    @callback
    def _handle_coordinator_update(self) -> None:
        resource = self._find_resource()
        if resource:
            self._attr_native_value = resource.get("status", "unknown")
        self.async_write_ha_state()


class RunPlantCountSensor(KpSensorBase):
    """Planting run actual plant count."""

    _attr_translation_key = "plant_count"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self, coordinator: Any, entry: ConfigEntry, key: str, dev: DeviceInfo
    ) -> None:
        super().__init__(coordinator, entry, key, "plant_count", dev)

    @callback
    def _handle_coordinator_update(self) -> None:
        resource = self._find_resource()
        if resource:
            self._attr_native_value = resource.get("actual_quantity", 0)
        self.async_write_ha_state()


class RunNutrientPlanSensor(KpSensorBase):
    """Assigned nutrient plan name for a planting run."""

    _attr_translation_key = "nutrient_plan"

    def __init__(
        self, coordinator: Any, entry: ConfigEntry, key: str, dev: DeviceInfo
    ) -> None:
        super().__init__(coordinator, entry, key, "nutrient_plan", dev)

    @callback
    def _handle_coordinator_update(self) -> None:
        resource = self._find_resource()
        if resource:
            plan = resource.get("_nutrient_plan")
            self._attr_native_value = plan.get("name") if plan else None
        self.async_write_ha_state()


class RunPhaseTimelineSensor(KpSensorBase):
    """Phase timeline with all phases as structured attributes."""

    _attr_translation_key = "phase_timeline"

    def __init__(
        self, coordinator: Any, entry: ConfigEntry, key: str, dev: DeviceInfo
    ) -> None:
        super().__init__(coordinator, entry, key, "phase_timeline", dev)
        resource = self._find_resource()
        if resource:
            self._update_from_run(resource)

    def _update_from_run(self, run: dict[str, Any]) -> None:
        current = _run_phase(run)
        if not current:
            # Fall back to last completed phase
            phases, _ = _run_phases(run)
            completed = [p["phase"] for p in phases if p["status"] == "completed"]
            current = completed[-1] if completed else None
        self._attr_native_value = current or "unknown"
        self._attr_extra_state_attributes = _run_timeline_attributes(run)

    @callback
    def _handle_coordinator_update(self) -> None:
        resource = self._find_resource()
        if resource:
            self._update_from_run(resource)
        self.async_write_ha_state()


class RunNextPhaseSensor(KpSensorBase):
    """Next upcoming phase after the current one."""

    _attr_translation_key = "next_phase"

    def __init__(
        self, coordinator: Any, entry: ConfigEntry, key: str, dev: DeviceInfo
    ) -> None:
        super().__init__(coordinator, entry, key, "next_phase", dev)
        resource = self._find_resource()
        if resource:
            self._attr_native_value = _run_next_phase(resource)

    @callback
    def _handle_coordinator_update(self) -> None:
        resource = self._find_resource()
        if resource:
            self._attr_native_value = _run_next_phase(resource)
        self.async_write_ha_state()


class RunDaysUntilWateringSensor(KpSensorBase):
    """Days until next watering for a planting run."""

    _attr_translation_key = "days_until_watering"
    _attr_native_unit_of_measurement = UnitOfTime.DAYS
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self, coordinator: Any, entry: ConfigEntry, key: str, dev: DeviceInfo
    ) -> None:
        super().__init__(coordinator, entry, key, "days_until_watering", dev)

    @callback
    def _handle_coordinator_update(self) -> None:
        resource = self._find_resource()
        if not resource:
            self.async_write_ha_state()
            return

        ws = resource.get("_watering_schedule")
        if not ws or not ws.get("has_schedule"):
            self._attr_native_value = None
            self._attr_extra_state_attributes = {"has_schedule": False}
            self.async_write_ha_state()
            return

        schedule = ws.get("schedule") or {}
        today = dt_util.now().date()
        next_date, channels = run_schedule_next_dates(ws, today)

        self._attr_native_value = (
            (date.fromisoformat(next_date) - today).days if next_date else None
        )
        self._attr_extra_state_attributes = {
            "has_schedule": True,
            "next_watering_date": next_date,
            "schedule_mode": schedule.get("schedule_mode", "unknown"),
            "interval_days": schedule.get("interval_days"),
            "plan_name": ws.get("plan_name"),
            "channels": channels,
        }
        self.async_write_ha_state()


class RunChannelSensor(KpSensorBase):
    """Delivery channel sensor grouping all fertilizer dosages as attributes."""

    _attr_translation_key = "channel_mix"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self,
        coordinator: Any,
        entry: ConfigEntry,
        key: str,
        dev: DeviceInfo,
        channel_id: str,
        channel_label: str,
        dosages: dict[str, float],
        volume_liters: float | None = None,
    ) -> None:
        suffix = _slugify_label(channel_id)
        super().__init__(coordinator, entry, key, f"{suffix}_mix", dev)
        self._attr_name = channel_label
        self._channel_id = channel_id
        self._attr_native_value = len(dosages)
        attrs: dict[str, Any] = {f"{name} (ml/L)": val for name, val in dosages.items()}
        if volume_liters:
            attrs["volume_liters"] = volume_liters
        self._attr_extra_state_attributes = attrs

    @callback
    def _handle_coordinator_update(self) -> None:
        resource = self._find_resource()
        if resource:
            current_entries = resource.get(
                "_current_phase_entries", resource.get("_phase_entries", [])
            )
            dosages: dict[str, float] = {}
            volume: float | None = None
            for pe in current_entries:
                for channel in pe.get("delivery_channels", []):
                    if channel.get("channel_id") == self._channel_id:
                        for d in channel.get("fertilizer_dosages", []):
                            product = d.get(
                                "product_name", d.get("fertilizer_key", "?")
                            )
                            ml = d.get("ml_per_liter")
                            if product and ml is not None and product not in dosages:
                                dosages[product] = ml
                        if volume is None:
                            volume = _extract_channel_volume(channel)
            self._attr_native_value = _channel_state(resource, dosages)
            week = resource.get("_current_week")
            attrs: dict[str, Any] = {
                f"{name} (ml/L)": val for name, val in dosages.items()
            }
            if week is not None:
                attrs["current_week"] = week
            if volume:
                attrs["volume_liters"] = volume
            self._attr_extra_state_attributes = attrs
        self.async_write_ha_state()


@dataclass(frozen=True, kw_only=True)
class RunWaterBalanceDescription(SensorEntityDescription):
    """A value of a run's daily water balance.

    ``key`` names the field of a day's record.
    """

    run_attributes: tuple[str, ...] = ()
    day_attributes: tuple[str, ...] = ()


RUN_WATER_BALANCE_SENSORS: tuple[RunWaterBalanceDescription, ...] = (
    # A water depth, but not precipitation, so without a device class.
    RunWaterBalanceDescription(
        key="net_demand_mm",
        translation_key="net_irrigation_demand",
        native_unit_of_measurement=UnitOfPrecipitationDepth.MILLIMETERS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        run_attributes=("balance_tier", "fallback_reason", "capacity_mm"),
        day_attributes=("store_start_mm", "store_end_mm", "et0_mm", "etc_mm"),
    ),
    # Neither a stored volume (VOLUME_STORAGE) nor a consumption: Home Assistant
    # accepts VOLUME only as a running total or without a state class.
    RunWaterBalanceDescription(
        key="recommended_volume_liters",
        translation_key="recommended_irrigation_volume",
        device_class=SensorDeviceClass.VOLUME,
        native_unit_of_measurement=UnitOfVolume.LITERS,
        suggested_display_precision=1,
    ),
)


class RunWaterBalanceSensor(KpSensorBase):
    """Irrigation value of today for a run, with the following days.

    Backed by the weather coordinator. Unknown while the backend has no balance
    of today for the run or its site cannot be read.
    """

    entity_description: RunWaterBalanceDescription

    def __init__(
        self,
        coordinator: Any,
        entry: ConfigEntry,
        key: str,
        description: RunWaterBalanceDescription,
        dev: DeviceInfo,
    ) -> None:
        super().__init__(coordinator, entry, key, description.key, dev)
        self.entity_description = description

    @property
    def available(self) -> bool:
        """Return True while the coordinator works; its data holds sites, not runs."""
        return self.coordinator.last_update_success

    @property
    def native_value(self) -> float | None:
        """Return today's value."""
        _, today, _ = run_water_balance(self.coordinator.data, self._resource_key)
        return today.get(self.entity_description.key)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the day of the value, its background and the look-ahead."""
        description = self.entity_description
        run, today, following = run_water_balance(
            self.coordinator.data, self._resource_key
        )
        return {
            "date": today.get("demand_date"),
            **{name: run.get(name) for name in description.run_attributes},
            **{name: today.get(name) for name in description.day_attributes},
            "lookahead": [
                {"date": day["demand_date"], description.key: day.get(description.key)}
                for day in following
            ],
        }


class SiteRainYesterdaySensor(KpSensorBase):
    """Measured rain of a site's last completed local day.

    Unknown without a measurement, which is not the same as no rain.
    """

    _attr_translation_key = "rain_yesterday"
    _attr_device_class = SensorDeviceClass.PRECIPITATION
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfPrecipitationDepth.MILLIMETERS
    _attr_suggested_display_precision = 1

    def __init__(
        self, coordinator: Any, entry: ConfigEntry, key: str, dev: DeviceInfo
    ) -> None:
        super().__init__(coordinator, entry, key, "rain_yesterday", dev)
        self._attr_unique_id = (
            f"{entry.entry_id}_kp_site_{_slugify_key(key)}_rain_yesterday"
        )

    @property
    def _rain(self) -> dict[str, Any]:
        balance = (self._find_resource() or {}).get("water_balance") or {}
        return balance.get("previous_day") or {}

    @property
    def native_value(self) -> float | None:
        """Return the measured amount."""
        return self._rain.get("measured_mm")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the day, the source and the amount that had been forecast."""
        return {
            "date": self._rain.get("day"),
            "source": self._rain.get("measured_source"),
            "forecast_mm": self._rain.get("forecast_mm"),
        }


def _channel_state(run: dict[str, Any], dosages: dict[str, float]) -> int | None:
    """Return the number of fertilizers; ``None`` while the plan entry is unread."""
    return None if run.get("_phase_entry_unread") else len(dosages)


def _display_phases(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return timeline rows as phases for display."""
    phases: list[dict[str, Any]] = []
    for p in rows:
        started = p.get("actual_entered_at")
        days = p.get("actual_duration_days")
        # Only the current phase is still counting.
        if days is None and started and p.get("status") == "current":
            entered = datetime.fromisoformat(started)
            if entered.tzinfo is None:
                entered = entered.replace(tzinfo=timezone.utc)
            days = (datetime.now(tz=timezone.utc) - entered).days
        # Determine display date: actual start or projected start
        proj_start = p.get("projected_start")
        display_date = started[:10] if started else None
        if not display_date and proj_start:
            ds = str(proj_start)
            display_date = ds[:10] if len(ds) >= 10 else ds
        phases.append(
            {
                # The slug, as on a plant; labels are up to the frontend.
                "phase": p.get("phase_name") or p.get("display_name") or "?",
                "status": p.get("status", "unknown"),
                "started": started[:10] if started else None,
                "date": display_date,
                "days": days,
            }
        )
    return phases


def _run_phases(run: dict[str, Any]) -> tuple[list[dict[str, Any]], int | None]:
    """Return the phases of a run's current species and the index of the current one."""
    rows, current = run_timeline_rows(run)
    return _display_phases(rows), current


def _run_phase(run: dict[str, Any]) -> str | None:
    """Return the phase most plants of a run are in, else the timeline's."""
    if phase := dominant_phase(run):
        return phase
    phases, current = _run_phases(run)
    return phases[current]["phase"] if current is not None else None


def _run_next_phase(run: dict[str, Any]) -> str | None:
    """Return the phase that follows a run's current one in the timeline."""
    phases, current = _run_phases(run)
    following = phases[current + 1 :] if current is not None else []
    return following[0]["phase"] if following else None


def _run_phase_counts(run: dict[str, Any]) -> dict[str, Any]:
    """Return how a run's plants spread over the phases; empty when unknown."""
    summary = run.get("phase_summary")
    if not summary:
        return {}
    return {
        key: summary.get(key)
        for key in ("all_phases", "total_plant_count", "dominant_phase_count")
    }


def _run_timeline_attributes(run: dict[str, Any]) -> dict[str, Any]:
    """Return the attributes of a run's timeline: phases, progress and counts."""
    phases, current = _run_phases(run)
    every_species = _display_phases(
        [
            row
            for species in run.get("_timeline") or []
            for row in species.get("phases") or []
        ]
    )
    # The card draws the steps in this order: the species in the current phase,
    # then what only other species have.
    names = {p["phase"] for p in phases}
    shown = [*phases, *(p for p in every_species if p["phase"] not in names)]
    if current is not None:
        # A species may list a phase twice; the current one keeps its own row.
        shown.append(phases[current])
    attrs: dict[str, Any] = {
        p["phase"]: {
            "status": p["status"],
            "started": p["started"],
            "date": p["date"],
            "days": p["days"],
        }
        for p in shown
    }
    _enrich_phase_progress(attrs, run)
    return attrs | _run_phase_counts(run)


def _enrich_phase_progress(attrs: dict[str, Any], run: dict[str, Any]) -> None:
    """Add phase progress attributes from timeline data.

    Calculates remaining time directly from the timeline phases
    (typical_duration_days + actual_entered_at) without requiring a NutrientPlan.
    Falls back to NutrientPlan week data if available.
    """
    all_phases, current_idx = run_timeline_rows(run)
    if current_idx is None and (phase := dominant_phase(run)):
        # The timeline lacks the phase, so it says nothing about its progress.
        attrs["current_phase_name"] = phase
        return
    if current_idx is None:
        # No explicit "current" — use last completed phase (transition not yet recorded)
        completed = [
            i for i, p in enumerate(all_phases) if p.get("status") == "completed"
        ]
        if not completed:
            return
        current_idx = completed[-1]
    current_phase = all_phases[current_idx]

    phase_name = current_phase.get("phase_name", current_phase.get("display_name", ""))
    entered_str = current_phase.get("actual_entered_at")
    typical_days = current_phase.get("typical_duration_days", 0)

    if not entered_str or not typical_days:
        # At minimum set the phase name so the card shows something
        if phase_name:
            attrs["current_phase_name"] = phase_name
        return

    entered = datetime.fromisoformat(entered_str)
    if entered.tzinfo is None:
        entered = entered.replace(tzinfo=timezone.utc)
    days_in = (datetime.now(tz=timezone.utc) - entered).days

    planned_weeks = max(1, typical_days // 7)
    week_in_phase = max(1, days_in // 7 + 1)
    remaining = max(0, planned_weeks - week_in_phase)
    progress_pct = (
        round(min(100, (days_in / typical_days) * 100)) if typical_days > 0 else 0
    )

    attrs["current_phase_name"] = phase_name
    display_name = current_phase.get("display_name", "")
    if display_name:
        attrs["current_phase_display_name"] = display_name
    attrs["phase_week"] = week_in_phase
    attrs["phase_planned_weeks"] = planned_weeks
    attrs["phase_remaining_weeks"] = remaining
    attrs["phase_progress_pct"] = progress_pct
    attrs["days_in_phase"] = days_in
    attrs["typical_duration_days"] = typical_days
    remaining_days = max(0, typical_days - days_in)
    attrs["remaining_days"] = remaining_days

    # Overall week since grow start (first phase entered_at)
    first_entered_str = None
    for p in all_phases:
        ea = p.get("actual_entered_at")
        if ea:
            first_entered_str = ea
            break
    if first_entered_str:
        try:
            first_entered = datetime.fromisoformat(first_entered_str)
            if first_entered.tzinfo is None:
                first_entered = first_entered.replace(tzinfo=timezone.utc)
            total_days = (datetime.now(tz=timezone.utc) - first_entered).days
            attrs["overall_week"] = max(1, total_days // 7 + 1)
            attrs["overall_days"] = total_days
        except (ValueError, TypeError):
            pass

    # Days until planned harvest: remaining days in current phase + all future phases
    days_to_harvest = remaining_days
    for p in all_phases[current_idx + 1 :]:
        days_to_harvest += p.get("typical_duration_days", 0)
    attrs["days_to_harvest"] = days_to_harvest

    # Next phase info
    if current_idx + 1 < len(all_phases):
        next_p = all_phases[current_idx + 1]
        next_name = next_p.get("phase_name", next_p.get("display_name", ""))
        next_typical = next_p.get("typical_duration_days", 0)
        next_weeks = max(1, next_typical // 7) if next_typical else None
        weeks_until = max(0, remaining)
        attrs["next_plan_phase"] = next_name
        attrs["next_plan_phase_weeks"] = next_weeks
        attrs["weeks_until_next_phase"] = weeks_until


# --- Location sensors ---


class _LocationSensorBase(KpSensorBase):
    """Base for location sensors. The `_key` fallback for the lookup lives in
    `find_by_key`, so no `_find_resource` override is needed here."""


class LocationTypeSensor(_LocationSensorBase):
    """Location type."""

    _attr_translation_key = "location_type"

    def __init__(
        self, coordinator: Any, entry: ConfigEntry, key: str, dev: DeviceInfo
    ) -> None:
        super().__init__(coordinator, entry, key, "location_type", dev)

    @callback
    def _handle_coordinator_update(self) -> None:
        resource = self._find_resource()
        if resource:
            self._attr_native_value = resource.get("location_type_key", "unknown")
            self._attr_extra_state_attributes = {
                "light_type": resource.get("light_type"),
                "irrigation_system": resource.get("irrigation_system"),
                "area_m2": resource.get("area_m2"),
            }
        self.async_write_ha_state()


class LocationActiveRunCountSensor(_LocationSensorBase):
    """Number of active planting runs at this location."""

    _attr_translation_key = "active_runs"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self, coordinator: Any, entry: ConfigEntry, key: str, dev: DeviceInfo
    ) -> None:
        super().__init__(coordinator, entry, key, "active_runs", dev)

    @callback
    def _handle_coordinator_update(self) -> None:
        resource = self._find_resource()
        if resource:
            self._attr_native_value = resource.get("_active_run_count", 0)
            runs = resource.get("_active_runs", [])
            self._attr_extra_state_attributes = {
                "run_names": [r.get("name", r.get("key", "")) for r in runs],
            }
        self.async_write_ha_state()


class LocationActivePlantCountSensor(_LocationSensorBase):
    """Number of active plant instances at this location."""

    _attr_translation_key = "active_plants"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self, coordinator: Any, entry: ConfigEntry, key: str, dev: DeviceInfo
    ) -> None:
        super().__init__(coordinator, entry, key, "active_plants", dev)

    @callback
    def _handle_coordinator_update(self) -> None:
        resource = self._find_resource()
        if resource:
            self._attr_native_value = resource.get("_active_plant_count", 0)
            plants = resource.get("_active_plants", [])
            runs = resource.get("_active_runs", [])
            self._attr_extra_state_attributes = {
                "plant_names": [plant_display_name(p) for p in plants],
                "from_runs": resource.get("_run_plant_count", 0),
                "run_names": [r.get("name", "") for r in runs],
            }
        self.async_write_ha_state()


class LocationRunPhaseSensor(_LocationSensorBase):
    """Current growth phase from the primary assigned run."""

    _attr_translation_key = "phase"

    def __init__(
        self, coordinator: Any, entry: ConfigEntry, key: str, dev: DeviceInfo
    ) -> None:
        super().__init__(coordinator, entry, key, "phase", dev)

    @callback
    def _handle_coordinator_update(self) -> None:
        resource = self._find_resource()
        if resource:
            run = resource.get("_primary_run")
            if run:
                self._attr_native_value = _run_phase(run) or run.get(
                    "status", "unknown"
                )
                self._attr_extra_state_attributes = {
                    "run_name": run.get("name"),
                    "run_key": run.get("key"),
                    **_run_phase_counts(run),
                }
            else:
                self._attr_native_value = "empty"
                self._attr_extra_state_attributes = {}
        self.async_write_ha_state()


class LocationRunDaysInPhaseSensor(_LocationSensorBase):
    """Days in current phase from the primary assigned run."""

    _attr_translation_key = "days_in_phase"
    _attr_native_unit_of_measurement = UnitOfTime.DAYS
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self, coordinator: Any, entry: ConfigEntry, key: str, dev: DeviceInfo
    ) -> None:
        super().__init__(coordinator, entry, key, "days_in_phase", dev)

    @callback
    def _handle_coordinator_update(self) -> None:
        resource = self._find_resource()
        if resource:
            run = resource.get("_primary_run")
            if run:
                phases, current = _run_phases(run)
                self._attr_native_value = (
                    phases[current]["days"] if current is not None else None
                )
            else:
                self._attr_native_value = None
        self.async_write_ha_state()


class LocationRunNutrientPlanSensor(_LocationSensorBase):
    """Nutrient plan name from the primary assigned run."""

    _attr_translation_key = "nutrient_plan"

    def __init__(
        self, coordinator: Any, entry: ConfigEntry, key: str, dev: DeviceInfo
    ) -> None:
        super().__init__(coordinator, entry, key, "nutrient_plan", dev)

    @callback
    def _handle_coordinator_update(self) -> None:
        resource = self._find_resource()
        if resource:
            run = resource.get("_primary_run")
            if run:
                plan = run.get("_nutrient_plan")
                self._attr_native_value = plan.get("name") if plan else None
            else:
                self._attr_native_value = None
        self.async_write_ha_state()


class LocationRunNextPhaseSensor(_LocationSensorBase):
    """Next phase from the primary assigned run."""

    _attr_translation_key = "next_phase"

    def __init__(
        self, coordinator: Any, entry: ConfigEntry, key: str, dev: DeviceInfo
    ) -> None:
        super().__init__(coordinator, entry, key, "next_phase", dev)

    @callback
    def _handle_coordinator_update(self) -> None:
        resource = self._find_resource()
        if resource:
            run = resource.get("_primary_run")
            self._attr_native_value = _run_next_phase(run) if run else None
        self.async_write_ha_state()


class LocationRunPhaseTimelineSensor(_LocationSensorBase):
    """Full phase timeline from the primary assigned run."""

    _attr_translation_key = "phase_timeline"

    def __init__(
        self, coordinator: Any, entry: ConfigEntry, key: str, dev: DeviceInfo
    ) -> None:
        super().__init__(coordinator, entry, key, "phase_timeline", dev)

    @callback
    def _handle_coordinator_update(self) -> None:
        resource = self._find_resource()
        if resource:
            run = resource.get("_primary_run")
            if run:
                self._attr_native_value = _run_phase(run) or "unknown"
                self._attr_extra_state_attributes = _run_timeline_attributes(run)
            else:
                self._attr_native_value = "empty"
                self._attr_extra_state_attributes = {}
        self.async_write_ha_state()


class LocationChannelSensor(_LocationSensorBase):
    """Delivery channel dosages from the primary assigned run."""

    _attr_translation_key = "channel_mix"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self,
        coordinator: Any,
        entry: ConfigEntry,
        key: str,
        dev: DeviceInfo,
        channel_id: str,
        channel_label: str,
        dosages: dict[str, float],
        volume_liters: float | None = None,
    ) -> None:
        suffix = _slugify_label(channel_id)
        super().__init__(coordinator, entry, key, f"{suffix}_mix", dev)
        self._attr_name = channel_label
        self._channel_id = channel_id
        self._attr_native_value = len(dosages)
        attrs: dict[str, Any] = {f"{name} (ml/L)": val for name, val in dosages.items()}
        if volume_liters:
            attrs["volume_liters"] = volume_liters
        self._attr_extra_state_attributes = attrs

    @callback
    def _handle_coordinator_update(self) -> None:
        resource = self._find_resource()
        if resource:
            run = resource.get("_primary_run")
            tanks = resource.get("_tanks", [])
            if run:
                current_entries = run.get(
                    "_current_phase_entries", run.get("_phase_entries", [])
                )
                dosages: dict[str, float] = {}
                volume: float | None = None
                for pe in current_entries:
                    for channel in pe.get("delivery_channels", []):
                        if channel.get("channel_id") == self._channel_id:
                            for d in channel.get("fertilizer_dosages", []):
                                product = d.get(
                                    "product_name",
                                    d.get("fertilizer_key", "?"),
                                )
                                ml = d.get("ml_per_liter")
                                if (
                                    product
                                    and ml is not None
                                    and product not in dosages
                                ):
                                    dosages[product] = ml
                            if volume is None:
                                volume = _extract_channel_volume(channel, tanks)
                self._attr_native_value = _channel_state(run, dosages)
                week = run.get("_current_week")
                attrs: dict[str, Any] = {
                    f"{name} (ml/L)": val for name, val in dosages.items()
                }
                if week is not None:
                    attrs["current_week"] = week
                if volume:
                    attrs["volume_liters"] = volume
                self._attr_extra_state_attributes = attrs
            else:
                self._attr_native_value = 0
                self._attr_extra_state_attributes = {}
        self.async_write_ha_state()


class LocationTankVolumeSensor(_LocationSensorBase):
    """Tank volume sensor — exposes assigned tank capacity in liters."""

    _attr_device_class = SensorDeviceClass.VOLUME_STORAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfVolume.LITERS

    def __init__(
        self,
        coordinator: Any,
        entry: ConfigEntry,
        location_key: str,
        tank_key: str,
        dev: DeviceInfo,
    ) -> None:
        slug = _slugify_key(tank_key)
        super().__init__(coordinator, entry, location_key, f"tank_{slug}_volume", dev)
        self._tank_key = tank_key
        self._attr_translation_key = "tank_volume"

    def _find_tank(self) -> dict[str, Any] | None:
        resource = self._find_resource()
        if not resource:
            return None
        for tank in resource.get("_tanks", []):
            if tank.get("key") == self._tank_key:
                return tank
        return None

    @callback
    def _handle_coordinator_update(self) -> None:
        tank = self._find_tank()
        if tank:
            self._attr_native_value = tank.get("volume_liters")
            self._attr_extra_state_attributes = {
                "tank_key": self._tank_key,
                "tank_name": tank.get("name", ""),
                "tank_type": tank.get("tank_type"),
            }
        else:
            self._attr_native_value = None
        self.async_write_ha_state()


class LocationTankSensor(_LocationSensorBase):
    """Tank sensor showing last fill date and tank details."""

    _attr_icon = "mdi:barrel"
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(
        self,
        coordinator: Any,
        entry: ConfigEntry,
        location_key: str,
        tank_key: str,
        dev: DeviceInfo,
    ) -> None:
        slug = _slugify_key(tank_key)
        super().__init__(coordinator, entry, location_key, f"tank_{slug}", dev)
        self._tank_key = tank_key
        self._attr_translation_key = "tank_info"

    def _find_tank(self) -> dict[str, Any] | None:
        resource = self._find_resource()
        if not resource:
            return None
        for tank in resource.get("_tanks", []):
            if tank.get("key") == self._tank_key:
                return tank
        return None

    @callback
    def _handle_coordinator_update(self) -> None:
        tank = self._find_tank()
        if tank:
            latest = tank.get("_latest_fill")
            if latest and latest.get("filled_at"):
                self._attr_native_value = datetime.fromisoformat(latest["filled_at"])
            else:
                self._attr_native_value = None
            self._attr_extra_state_attributes = {
                "tank_key": self._tank_key,
                "tank_name": tank.get("name", ""),
                "volume_liters": tank.get("volume_liters"),
                "tank_type": tank.get("tank_type"),
                "material": tank.get("material"),
                "location_key": tank.get("location_key"),
            }
            if latest:
                self._attr_extra_state_attributes.update(
                    {
                        "last_fill_type": latest.get("fill_type"),
                        "last_fill_volume": latest.get("volume_liters"),
                        "last_fill_ec": latest.get("measured_ec_ms"),
                        "last_fill_ph": latest.get("measured_ph"),
                        "last_fill_performed_by": latest.get("performed_by"),
                        "fertilizers_count": len(latest.get("fertilizers_used", [])),
                    }
                )
        self.async_write_ha_state()


# --- Standalone Tank device sensor ---


class TankInfoSensor(KpSensorBase):
    """Tank info sensor exposing KA-linked HA sensor entity IDs as attributes.

    The tank device has a single sensor whose attributes contain:
    - ha_ph_entity_id, ha_ec_entity_id, ha_temp_entity_id (from KA sensor config)
    - volume_liters, tank_type, material (from KA tank)
    - last_fill_at, fill_age_days, last_fill_type (from KA fill events)
    """

    _attr_icon = "mdi:barrel"

    def __init__(
        self,
        coordinator: Any,
        entry: ConfigEntry,
        tank_key: str,
        location_key: str,
        device_info: DeviceInfo,
    ) -> None:
        super().__init__(coordinator, entry, tank_key, "info", device_info)
        self._tank_key = tank_key
        self._location_key = location_key
        self._attr_translation_key = "tank_info"

    def _find_tank(self) -> dict[str, Any] | None:
        if not self.coordinator.data:
            return None
        for loc in self.coordinator.data:
            for tank in loc.get("_tanks", []):
                if tank.get("key") == self._tank_key:
                    return tank
        return None

    def _find_resource(self) -> dict[str, Any] | None:
        """Resolve availability against the tank, not a location key.

        The coordinator data is a list of locations, so the base lookup by
        ``_resource_key`` (the tank key) would never match. Delegate to the
        tank lookup so ``available`` reflects the tank's presence.
        """
        return self._find_tank()

    @callback
    def _handle_coordinator_update(self) -> None:
        tank = self._find_tank()
        if not tank:
            self.async_write_ha_state()
            return

        self._attr_native_value = tank.get("name", "unknown")

        # Build HA sensor entity ID mapping from KA sensor config
        # Only include sensors that are active and configured in KA
        ha_sensors = tank.get("_ha_sensors", [])
        sensor_map: dict[str, str] = {}
        metric_to_attr = {
            "ph": "ha_ph_entity_id",
            "ec_ms": "ha_ec_entity_id",
            "water_temp_celsius": "ha_temp_entity_id",
        }
        for s in ha_sensors:
            if not s.get("is_active"):
                continue
            attr_key = metric_to_attr.get(s.get("metric_type", ""))
            if attr_key and s.get("ha_entity_id"):
                sensor_map[attr_key] = s["ha_entity_id"]

        # Fill data
        fill = tank.get("_latest_fill") or {}
        filled_at = fill.get("filled_at")
        fill_age = None
        if filled_at:
            filled = datetime.fromisoformat(filled_at)
            if filled.tzinfo is None:
                filled = filled.replace(tzinfo=timezone.utc)
            fill_age = (datetime.now(tz=timezone.utc) - filled).days

        attrs_dict: dict[str, Any] = {
            # HA sensor entity IDs (only those configured in KA)
            **sensor_map,
            # Tank properties
            "tank_key": self._tank_key,
            "volume_liters": tank.get("volume_liters"),
            "tank_type": tank.get("tank_type"),
            "material": tank.get("material"),
            # Fill data
            "last_fill_at": filled_at,
            "fill_age_days": fill_age,
            "last_fill_type": fill.get("fill_type"),
        }
        # Fill details (only if fill exists)
        if fill:
            if fill.get("volume_liters"):
                attrs_dict["last_fill_volume"] = fill["volume_liters"]
            if fill.get("measured_ph") is not None:
                attrs_dict["last_fill_ph"] = fill["measured_ph"]
            if fill.get("measured_ec_ms") is not None:
                attrs_dict["last_fill_ec"] = fill["measured_ec_ms"]
            ferts = fill.get("fertilizers_used") or []
            if ferts:
                attrs_dict["last_fill_fert_count"] = len(ferts)
        self._attr_extra_state_attributes = attrs_dict
        self.async_write_ha_state()


class TankVolumeSensor(KpSensorBase):
    """Sensor exposing the tank's total volume in liters."""

    _attr_device_class = SensorDeviceClass.VOLUME_STORAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfVolume.LITERS

    def __init__(
        self,
        coordinator: Any,
        entry: ConfigEntry,
        tank_key: str,
        location_key: str,
        device_info: DeviceInfo,
    ) -> None:
        super().__init__(coordinator, entry, tank_key, "volume", device_info)
        self._tank_key = tank_key
        self._location_key = location_key
        self._attr_translation_key = "tank_volume"

    def _find_tank(self) -> dict[str, Any] | None:
        if not self.coordinator.data:
            return None
        for loc in self.coordinator.data:
            for tank in loc.get("_tanks", []):
                if tank.get("key") == self._tank_key:
                    return tank
        return None

    def _find_resource(self) -> dict[str, Any] | None:
        """Resolve availability against the tank (coordinator data holds locations)."""
        return self._find_tank()

    @callback
    def _handle_coordinator_update(self) -> None:
        tank = self._find_tank()
        if not tank:
            self.async_write_ha_state()
            return
        self._attr_native_value = tank.get("volume_liters")
        self.async_write_ha_state()


class TankNextMaintenanceSensor(KpSensorBase):
    """Earliest date of a tank's active maintenance schedules, past if overdue.

    Unknown without a schedule that has a date, unavailable when the dates
    cannot be read.
    """

    _attr_translation_key = "next_maintenance"
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(
        self, coordinator: Any, entry: ConfigEntry, key: str, dev: DeviceInfo
    ) -> None:
        super().__init__(coordinator, entry, key, "next_maintenance", dev)

    def _find_resource(self) -> dict[str, Any] | None:
        """Return the tank while its maintenance is known."""
        tank = find_tank(self.coordinator.data, self._resource_key)
        return tank if tank and tank.get("_maintenance") is not None else None

    @property
    def _next_step(self) -> dict[str, Any]:
        return (self._find_resource() or {}).get("_maintenance", {})

    @property
    def native_value(self) -> datetime | None:
        """Return the date of the next step."""
        return parse_backend_datetime(self._next_step.get("next_due"))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the details of the next step and the steps without a date."""
        return {
            name: value for name, value in self._next_step.items() if name != "next_due"
        }


# --- Task / care notification sensors (REQ-030) ---


def _task_detail(task: dict[str, Any]) -> dict[str, Any]:
    """Build the per-task detail dict consumed by the care card.

    Carries ``status`` so the interactive card can derive which action buttons
    (start / complete / skip) to render for the task.
    """
    due_on = task["_due_on"]
    detail = {
        "name": task.get("plant_name") or task.get("_name") or task.get("name", ""),
        "task_key": task.get("key", ""),
        "category": task.get("category", ""),
        # Concrete care activity ("watering", "pest_check", ...); the card
        # labels + icons each row from this instead of the generic category.
        "activity": task.get("_activity", ""),
        "plant_key": task.get("plant_key", ""),
        "due_date": task.get("due_date") or "",
        # Calendar day of ``due_date`` in the HA time zone.
        "due_date_local": due_on.isoformat() if due_on else "",
        "status": task.get("status", ""),
        "started_at": task.get("started_at") or "",
        "requires_photo": bool(task.get("requires_photo")),
    }
    # Only on deferred tasks: these lists count towards the attribute size limit.
    if task.get("watering_deferral"):
        detail |= watering_deferral_attributes(task)
    return detail


class TasksDueTodaySensor(KamerplanterEntity, RestoreEntity, SensorEntity):
    """Sensor showing the number of tasks due today."""

    _attr_translation_key = "tasks_due_today"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self,
        task_coordinator: KamerplanterTaskCoordinator,
        entry: ConfigEntry,
        device_info: DeviceInfo,
    ) -> None:
        super().__init__(task_coordinator, entry.entry_id, device_info)
        self._attr_unique_id = f"{entry.entry_id}_kp_tasks_due_today"

    @callback
    def _handle_coordinator_update(self) -> None:
        due_today: list[dict[str, Any]] = []
        upcoming: list[dict[str, Any]] = []
        overdue_count = 0

        if self.coordinator.data:
            for task in self.coordinator.data:
                days_overdue = task["_days_overdue"]
                if days_overdue is None:
                    continue
                if days_overdue == 0:
                    due_today.append(task)
                elif days_overdue > 0:
                    overdue_count += 1
                else:
                    upcoming.append(task)

        self._attr_native_value = len(due_today)

        # Build summary and plant list
        plant_names: list[str] = []
        plants_detail = [_task_detail(task) for task in due_today]
        for detail in plants_detail:
            if detail["name"]:
                plant_names.append(detail["name"])

        # Sort upcoming by due date so the nearest tasks surface first.
        upcoming_sorted = sorted(upcoming, key=lambda t: t["_due_at"])
        upcoming_detail = [_task_detail(task) for task in upcoming_sorted]

        summary = ", ".join(plant_names) if plant_names else "Keine Aufgaben heute"
        self._attr_extra_state_attributes = {
            "summary": summary,
            "plants": plants_detail,
            "upcoming": upcoming_detail,
            "urgency_counts": {
                "overdue": overdue_count,
                "due_today": len(due_today),
                "upcoming": len(upcoming_detail),
            },
        }
        self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last and last.state not in ("unknown", "unavailable", ""):
            try:
                self._attr_native_value = int(last.state)
            except (ValueError, TypeError):
                self._attr_native_value = 0
            self.async_write_ha_state()
        # An empty list is a result too: it must replace the restored value.
        if self.coordinator.data is not None:
            self._handle_coordinator_update()


class TasksOverdueSensor(KamerplanterEntity, RestoreEntity, SensorEntity):
    """Sensor showing the number of overdue tasks."""

    _attr_translation_key = "tasks_overdue"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self,
        coordinator: KamerplanterTaskCoordinator,
        entry: ConfigEntry,
        device_info: DeviceInfo,
    ) -> None:
        super().__init__(coordinator, entry.entry_id, device_info)
        self._attr_unique_id = f"{entry.entry_id}_kp_tasks_overdue"

    @callback
    def _handle_coordinator_update(self) -> None:
        overdue = overdue_tasks(self.coordinator.data)
        self._attr_native_value = len(overdue)
        self._attr_extra_state_attributes = {
            "plants": [_task_detail(task) for task in overdue],
            "oldest_overdue_days": max(
                (task["_days_overdue"] for task in overdue), default=0
            ),
        }
        self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last and last.state not in ("unknown", "unavailable", ""):
            try:
                self._attr_native_value = int(last.state)
            except (ValueError, TypeError):
                self._attr_native_value = 0
            self.async_write_ha_state()
        # An empty list is a result too: it must replace the restored value.
        if self.coordinator.data is not None:
            self._handle_coordinator_update()


# Bounds of the suggestion list. Home Assistant records no attributes of a state
# whose attributes exceed 16 KiB, and the backend does not limit every text.
_MAX_LISTED_SUGGESTIONS = 20
_MAX_SUGGESTION_TITLE = 120
_MAX_SUGGESTION_PLANT = 60
_MAX_SUGGESTION_REASON = 200


def _shorten(text: str | None, limit: int) -> str:
    """Cut a text to ``limit`` characters, marking the cut."""
    text = text or ""
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _suggestion_detail(task: dict[str, Any]) -> dict[str, Any]:
    """Build the list entry of a task suggestion."""
    # The name of a care reminder starts with the plant's code, which only
    # ``_display_name`` resolves; any other name is the title itself.
    is_care = task.get("category") == "care_reminder"
    due_on = task["_due_on"]
    return {
        "task_key": task.get("key", ""),
        "title": _shorten(
            task["_display_name"] if is_care else task["_name"], _MAX_SUGGESTION_TITLE
        ),
        "plant_name": _shorten(task.get("plant_name"), _MAX_SUGGESTION_PLANT),
        "reason": _shorten(task.get("suggestion_reason"), _MAX_SUGGESTION_REASON),
        "due_date": due_on.isoformat() if due_on else "",
    }


class TaskSuggestionsSensor(KamerplanterEntity, SensorEntity):
    """Sensor showing the number of tasks the backend suggests."""

    _attr_translation_key = "task_suggestions"
    _attr_state_class = SensorStateClass.MEASUREMENT
    coordinator: KamerplanterTaskCoordinator

    def __init__(
        self,
        coordinator: KamerplanterTaskCoordinator,
        entry: ConfigEntry,
        device_info: DeviceInfo,
    ) -> None:
        super().__init__(coordinator, entry.entry_id, device_info)
        self._attr_unique_id = f"{entry.entry_id}_kp_task_suggestions"

    @property
    def _suggestions(self) -> list[dict[str, Any]]:
        return (
            self.coordinator.data.suggestions
            if self.coordinator.data is not None
            else []
        )

    @property
    def native_value(self) -> int:
        """Return the number of suggestions, including those not listed."""
        return len(self._suggestions)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the suggestions, the ones due soonest first."""
        ordered = sorted(
            self._suggestions,
            key=lambda task: task["_due_at"].timestamp() if task["_due_at"] else inf,
        )
        return {
            "suggestions": [
                _suggestion_detail(task) for task in ordered[:_MAX_LISTED_SUGGESTIONS]
            ]
        }


class NextWateringSensor(KamerplanterEntity, RestoreEntity, SensorEntity):
    """Sensor showing the next plant due for watering."""

    _attr_translation_key = "next_watering"

    def __init__(
        self,
        coordinator: KamerplanterTaskCoordinator,
        entry: ConfigEntry,
        device_info: DeviceInfo,
    ) -> None:
        super().__init__(coordinator, entry.entry_id, device_info)
        self._attr_unique_id = f"{entry.entry_id}_kp_next_watering"

    @callback
    def _handle_coordinator_update(self) -> None:
        if not self.coordinator.data:
            self._attr_native_value = None
            self._attr_extra_state_attributes = {}
            self.async_write_ha_state()
            return

        # Find the earliest watering task by due time
        watering_keywords = {"watering", "giessen", "water", "bewässerung"}
        earliest_task: dict[str, Any] | None = None

        for task in self.coordinator.data:
            category = (task.get("category") or "").lower()
            name = (task.get("name") or "").lower()
            is_watering = category in watering_keywords or any(
                kw in name for kw in watering_keywords
            )
            if not is_watering:
                continue
            due_at = task["_due_at"]
            if due_at and (earliest_task is None or due_at < earliest_task["_due_at"]):
                earliest_task = task

        if earliest_task:
            plant_name = (
                earliest_task.get("plant_name")
                or earliest_task.get("_name")
                or earliest_task.get("name")
                or "Unknown"
            )
            self._attr_native_value = plant_name
            self._attr_extra_state_attributes = {
                "due_date": earliest_task["due_date"],
                "plant_key": earliest_task.get("plant_key", ""),
                "task_key": earliest_task.get("key", ""),
                **watering_deferral_attributes(earliest_task),
            }
        else:
            self._attr_native_value = None
            self._attr_extra_state_attributes = {}

        self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last and last.state not in ("unknown", "unavailable", ""):
            self._attr_native_value = last.state
            self.async_write_ha_state()
        # An empty list is a result too: it must replace the restored value.
        if self.coordinator.data is not None:
            self._handle_coordinator_update()


# --- IPM sensors (REQ-010) ---


class PlantPestPressureSensor(KpSensorBase):
    """Current pest pressure for a plant, derived from the latest inspection."""

    _attr_translation_key = "pest_pressure"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["none", "low", "medium", "high", "critical"]

    def __init__(
        self, coordinator: Any, entry: ConfigEntry, key: str, dev: DeviceInfo
    ) -> None:
        super().__init__(coordinator, entry, key, "pest_pressure", dev)

    @callback
    def _handle_coordinator_update(self) -> None:
        resource = self._find_resource()
        if resource:
            level = resource.get("pressure_level")
            # A failed read or a level this version does not know is unknown.
            self._attr_native_value = level if level in self._attr_options else None
            self._attr_extra_state_attributes = {
                "detected_pest_keys": resource.get("detected_pest_keys"),
                "last_inspection_at": resource.get("last_inspection_at"),
            }
        else:
            self._attr_native_value = None
        self.async_write_ha_state()


class PlantKarenzRemainingSensor(KpSensorBase):
    """Remaining harvest waiting period (Karenz) in days for a plant."""

    _attr_translation_key = "karenz_remaining"
    _attr_native_unit_of_measurement = UnitOfTime.DAYS
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self, coordinator: Any, entry: ConfigEntry, key: str, dev: DeviceInfo
    ) -> None:
        super().__init__(coordinator, entry, key, "karenz_remaining", dev)

    @callback
    def _handle_coordinator_update(self) -> None:
        resource = self._find_resource()
        if resource:
            self._attr_native_value = resource.get("karenz_remaining_days")
            self._attr_extra_state_attributes = {
                "safe_date": resource.get("karenz_safe_date"),
                "treatment_name": resource.get("treatment_name"),
                "active_ingredient": resource.get("active_ingredient"),
            }
        else:
            self._attr_native_value = None
        self.async_write_ha_state()


class PlantLastInspectionDaysSensor(KpSensorBase):
    """Days since the last pest/disease inspection of a plant."""

    _attr_translation_key = "last_inspection_days"
    _attr_native_unit_of_measurement = UnitOfTime.DAYS
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self, coordinator: Any, entry: ConfigEntry, key: str, dev: DeviceInfo
    ) -> None:
        super().__init__(coordinator, entry, key, "last_inspection_days", dev)

    @callback
    def _handle_coordinator_update(self) -> None:
        resource = self._find_resource()
        if resource:
            self._attr_native_value = resource.get("last_inspection_days")
        else:
            self._attr_native_value = None
        self.async_write_ha_state()
