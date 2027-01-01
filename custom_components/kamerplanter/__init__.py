"""The Kamerplanter integration."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn

import voluptuous as vol
from aiohttp import ClientSession
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_URL
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import (
    KamerplanterApi,
    KamerplanterApiError,
    KamerplanterConflictError,
    KamerplanterNoResponseError,
    KamerplanterNotFoundError,
    KamerplanterPermissionError,
    KamerplanterReminderNotDueError,
    KamerplanterTenantAccessError,
    KamerplanterUnknownRouteError,
    KamerplanterValidationError,
)
from .const import (
    CARE_REMINDER_TYPES,
    CONF_API_KEY,
    CONF_API_PATH,
    CONF_TENANT_SLUG,
    DEFAULT_API_PATH,
    DOMAIN,
    PLATFORMS,
    SERVICE_ACCEPT_TASK_SUGGESTION,
    SERVICE_CLEAR_CACHE,
    SERVICE_COMPLETE_TASK,
    SERVICE_CONFIRM_CARE,
    SERVICE_DISMISS_TASK_SUGGESTION,
    SERVICE_FILL_TANK,
    SERVICE_REFRESH,
    SERVICE_REOPEN_TASK,
    SERVICE_SKIP_TASK,
    SERVICE_SNOOZE_CARE,
    SERVICE_START_TASK,
    SERVICE_WATER_CHANNEL,
)
from .coordinator import (
    KamerplanterCoordinator,
    KamerplanterIpmCoordinator,
    KamerplanterLocationCoordinator,
    KamerplanterPlantCoordinator,
    KamerplanterRunCoordinator,
    KamerplanterTaskCoordinator,
    KamerplanterWeatherCoordinator,
    tenant_access_issue_id,
)
from .helpers import (
    async_complete_task,
    resolve_entry_id,
    resolve_plan_volume,
    resolve_plant,
    resolve_plant_channel,
    resolve_tank_key,
    resolve_task_key,
)

_LOGGER = logging.getLogger(__name__)

# Shared ES modules imported by the cards. They are served as static files so
# the cards' relative imports resolve, but they are NOT cards themselves and
# must therefore never be offered in the Lovelace card picker (i.e. never
# registered as a Lovelace resource).
NON_CARD_MODULES: frozenset[str] = frozenset({"kamerplanter-card-common.js"})

# Repairs issue raised when Lovelace runs in YAML resource mode and the cards
# therefore cannot be auto-registered.
ISSUE_LOVELACE_YAML_MODE = "lovelace_yaml_mode"
LOVELACE_DOCS_URL = (
    "https://github.com/nolte/kamerplanter-ha/blob/develop/"
    "docs/en/guides/lovelace-cards.md"
)

# Entities that earlier versions created and this one no longer has, as
# (platform, unique_id suffix after "{entry_id}_").
_REMOVED_ENTITIES: tuple[tuple[str, str], ...] = (
    ("binary_sensor", "kp_sensor_offline"),
)


@dataclass
class KamerplanterRuntimeData:
    """Runtime data stored on the config entry."""

    api: KamerplanterApi
    coordinators: dict[str, KamerplanterCoordinator]


type KamerplanterConfigEntry = ConfigEntry[KamerplanterRuntimeData]


async def async_setup_entry(
    hass: HomeAssistant, entry: KamerplanterConfigEntry
) -> bool:
    """Set up Kamerplanter from a config entry."""
    _async_remove_dropped_entities(hass, entry)

    session: ClientSession = async_get_clientsession(hass)

    api = KamerplanterApi(
        base_url=entry.data[CONF_URL],
        session=session,
        api_key=entry.data.get(CONF_API_KEY),
        tenant_slug=entry.data.get(CONF_TENANT_SLUG),
        api_path=entry.data.get(CONF_API_PATH, DEFAULT_API_PATH),
    )

    coordinators: dict[str, KamerplanterCoordinator] = {
        "plants": KamerplanterPlantCoordinator(hass, entry, api),
        "locations": KamerplanterLocationCoordinator(hass, entry, api),
        "runs": KamerplanterRunCoordinator(hass, entry, api),
        "tasks": KamerplanterTaskCoordinator(hass, entry, api),
        "ipm": KamerplanterIpmCoordinator(hass, entry, api),
        "weather": KamerplanterWeatherCoordinator(hass, entry, api),
    }

    # First refresh all coordinators in parallel. The first coordinator to
    # raise (ConfigEntryNotReady / ConfigEntryAuthFailed) propagates and aborts
    # setup, exactly as the previous sequential loop did — only faster.
    await asyncio.gather(
        *(
            coordinator.async_config_entry_first_refresh()
            for coordinator in coordinators.values()
        )
    )

    # Store runtime_data on the config entry (HA best practice)
    entry.runtime_data = KamerplanterRuntimeData(api=api, coordinators=coordinators)

    # Register services (HA-NFR-002: idempotency guard)
    if not hass.services.has_service(DOMAIN, SERVICE_REFRESH):
        await _async_register_services(hass)

    # Forward setup to platforms
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Prune devices whose backing element is no longer HA-published / active.
    # New entities are only *created* for published elements, but HA never
    # *removes* devices on its own, so un-publishing a plant in Kamerplanter
    # would otherwise leave its device + entities behind. Run once now and on
    # every relevant coordinator update so un-publishing takes effect on the
    # next poll without a reload.
    @callback
    def _cleanup_orphaned_devices() -> None:
        _async_cleanup_orphaned_devices(hass, entry)

    for _name in ("plants", "locations", "runs"):
        _coord = coordinators.get(_name)
        if _coord is not None:
            entry.async_on_unload(_coord.async_add_listener(_cleanup_orphaned_devices))
    _cleanup_orphaned_devices()

    # Auto-register Lovelace cards and assets from www/ subdirectory
    www_dir = Path(__file__).parent / "www"
    if www_dir.is_dir():
        from homeassistant.components.http import StaticPathConfig

        js_files = await hass.async_add_executor_job(lambda: list(www_dir.glob("*.js")))
        # cache_headers=False: serve the cards with ETag revalidation instead of
        # a 31-day immutable cache. Otherwise an updated card stays masked by the
        # browser cache after a redeploy/update (stale getGridOptions, layout...).
        paths = [
            StaticPathConfig(f"/{DOMAIN}/{js_file.name}", str(js_file), False)
            for js_file in js_files
        ]

        # Register Kami phase SVGs under /local/kami/ so cards can reference them
        kami_dir = www_dir / "kami"
        if await hass.async_add_executor_job(kami_dir.is_dir):
            paths.append(StaticPathConfig("/local/kami", str(kami_dir), True))

        if paths:
            # On reload, routes are already registered — filter out existing ones
            registered = {
                r.get_info().get("path", "")
                for r in hass.http.app.router.routes()
                if hasattr(r, "get_info")
            }
            new_paths = [p for p in paths if p.url_path not in registered]
            if new_paths:
                await hass.http.async_register_static_paths(new_paths)
                for p in new_paths:
                    _LOGGER.debug("Registered static path: %s", p.url_path)

        # Register as Lovelace resources so cards appear in the card picker
        await _async_register_lovelace_resources(hass, js_files)

    return True


@callback
def _async_remove_dropped_entities(
    hass: HomeAssistant, entry: KamerplanterConfigEntry
) -> None:
    """Remove registry entries of entities this version no longer has.

    Unlike the device cleanup this depends on no backend data: the entity class
    is gone, so the registry entry is orphaned whatever the backend reports.
    """
    entity_reg = er.async_get(hass)
    for platform, suffix in _REMOVED_ENTITIES:
        entity_id = entity_reg.async_get_entity_id(
            platform, DOMAIN, f"{entry.entry_id}_{suffix}"
        )
        if entity_id is not None:
            _LOGGER.debug("Removing dropped Kamerplanter entity %s", entity_id)
            entity_reg.async_remove(entity_id)


@callback
def _async_cleanup_orphaned_devices(
    hass: HomeAssistant, entry: KamerplanterConfigEntry
) -> None:
    """Remove devices whose backing element is no longer published / active.

    A plant/location/tank/run drops out of its coordinator data when it is
    un-published in Kamerplanter (or removed/completed). HA does not delete the
    matching device automatically, so we prune it here together with all of its
    entities.

    Conservative by design: if any source coordinator has not produced a
    successful update we skip the whole pass, so a transient backend error can
    never wipe still-valid devices. The same applies when a source list is
    incomplete (``data_complete``): an element missing from it may still exist.
    """
    coordinators = entry.runtime_data.coordinators
    plant_coord = coordinators.get("plants")
    loc_coord = coordinators.get("locations")
    run_coord = coordinators.get("runs")

    sources = [c for c in (plant_coord, loc_coord, run_coord) if c is not None]
    if any(not c.last_update_success or c.data is None for c in sources):
        return
    weather_coord = coordinators.get("weather")
    complete_sources = sources if weather_coord is None else [*sources, weather_coord]
    if any(not c.data_complete for c in complete_sources):
        _LOGGER.debug("Skipping device cleanup: a source list is incomplete")
        return

    # Identifiers we consider valid; everything else under this entry is orphaned.
    valid: set[tuple[str, str]] = {(DOMAIN, entry.entry_id)}  # server hub
    if plant_coord and plant_coord.data:
        for plant in plant_coord.data:
            valid.add((DOMAIN, f"{entry.entry_id}_plant_{plant['key']}"))
    if run_coord and run_coord.data:
        for run in run_coord.data:
            if run.get("status") not in ("completed", "cancelled"):
                valid.add((DOMAIN, f"{entry.entry_id}_run_{run['key']}"))
    if loc_coord and loc_coord.data:
        for loc in loc_coord.data:
            loc_key = loc.get("key") or loc.get("_key", "")
            if loc_key:
                valid.add((DOMAIN, f"{entry.entry_id}_location_{loc_key}"))
            # ``_tanks`` also covers the synthetic keyless holder that carries
            # published tanks without a published location (issue #59), so those
            # tank devices are kept valid instead of being pruned as orphans.
            for tank in loc.get("_tanks", []):
                tank_key = tank.get("key", "")
                if tank_key:
                    valid.add((DOMAIN, f"{entry.entry_id}_tank_{tank_key}"))

    device_reg = dr.async_get(hass)

    # Site (weather) devices are pruned only when the weather coordinator has a
    # confirmed successful update; otherwise every existing site device is kept.
    # This decouples site-device cleanup from a transient weather-backend error
    # without blocking the plant/location/run cleanup above.
    if weather_coord and weather_coord.last_update_success and weather_coord.data:
        for site in weather_coord.data:
            site_key = site.get("key") or site.get("_key", "")
            if site_key:
                valid.add((DOMAIN, f"{entry.entry_id}_site_{site_key}"))
    else:
        for device in dr.async_entries_for_config_entry(device_reg, entry.entry_id):
            for domain, ident in device.identifiers:
                if domain == DOMAIN and ident.startswith(f"{entry.entry_id}_site_"):
                    valid.add((domain, ident))

    for device in dr.async_entries_for_config_entry(device_reg, entry.entry_id):
        if not (device.identifiers & valid):
            _LOGGER.debug(
                "Removing orphaned Kamerplanter device %s", device.identifiers
            )
            device_reg.async_update_device(
                device.id, remove_config_entry_id=entry.entry_id
            )


async def _async_register_lovelace_resources(
    hass: HomeAssistant, js_files: list[Path]
) -> None:
    """Register JS files as Lovelace resources (idempotent).

    Auto-registration only works when Lovelace runs in *storage* mode. In YAML
    resource mode the resource list is owned by ``configuration.yaml`` and is
    read-only from our side, so instead of failing silently we raise a Repairs
    issue telling the user to add the cards manually.
    """
    from homeassistant.components.lovelace import DOMAIN as LOVELACE_DOMAIN
    from homeassistant.exceptions import HomeAssistantError

    # Shared modules (e.g. kamerplanter-card-common.js) are served statically
    # for the cards' relative imports but are not cards — exclude them from the
    # Lovelace resource list so they never surface in the card picker.
    card_files = [f for f in js_files if f.name not in NON_CARD_MODULES]
    expected_urls = [f"/{DOMAIN}/{js_file.name}" for js_file in card_files]

    lovelace_data = hass.data.get(LOVELACE_DOMAIN)
    if lovelace_data is None:
        return
    resources = getattr(lovelace_data, "resources", None)
    if resources is None:
        return

    try:
        if not resources.loaded:
            await resources.async_load()

        # The YAML resource collection is read-only: it has no create method.
        # That is our reliable discriminator between storage and YAML mode.
        if not hasattr(resources, "async_create_item"):
            _async_handle_yaml_mode_resources(hass, resources, expected_urls)
            return

        existing_urls = {r["url"] for r in resources.async_items()}
        for url in expected_urls:
            if url not in existing_urls:
                await resources.async_create_item({"res_type": "module", "url": url})
                _LOGGER.info("Registered Lovelace resource: %s", url)

        # Storage mode succeeded — a stale YAML-mode repair no longer applies.
        ir.async_delete_issue(hass, DOMAIN, ISSUE_LOVELACE_YAML_MODE)
    except (HomeAssistantError, KeyError, AttributeError) as err:
        _LOGGER.warning("Could not auto-register Lovelace resources: %s", err)


@callback
def _async_handle_yaml_mode_resources(
    hass: HomeAssistant, resources: object, expected_urls: list[str]
) -> None:
    """Raise (or clear) a Repairs issue for Lovelace YAML resource mode.

    In YAML mode we cannot register the cards ourselves; we can only check
    whether the user has already listed them and, if not, surface an
    actionable issue with the exact ``resources:`` snippet to add.
    """

    listed = {r["url"] for r in resources.async_items()}  # type: ignore[attr-defined]
    missing = [url for url in expected_urls if url not in listed]

    if not missing:
        ir.async_delete_issue(hass, DOMAIN, ISSUE_LOVELACE_YAML_MODE)
        return

    snippet = "\n".join(f"    - url: {url}\n      type: module" for url in missing)
    _LOGGER.warning(
        "Lovelace runs in YAML resource mode; the Kamerplanter cards are not "
        "registered. Add them to the `lovelace: resources:` list in "
        "configuration.yaml and restart Home Assistant:\n%s",
        snippet,
    )
    ir.async_create_issue(
        hass,
        DOMAIN,
        ISSUE_LOVELACE_YAML_MODE,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=ISSUE_LOVELACE_YAML_MODE,
        translation_placeholders={"resources": snippet},
        learn_more_url=LOVELACE_DOCS_URL,
    )


# Services registered once, globally, for the whole integration.
_SERVICES: tuple[str, ...] = (
    SERVICE_REFRESH,
    SERVICE_CLEAR_CACHE,
    SERVICE_FILL_TANK,
    SERVICE_WATER_CHANNEL,
    SERVICE_CONFIRM_CARE,
    SERVICE_SNOOZE_CARE,
    SERVICE_START_TASK,
    SERVICE_COMPLETE_TASK,
    SERVICE_SKIP_TASK,
    SERVICE_ACCEPT_TASK_SUGGESTION,
    SERVICE_DISMISS_TASK_SUGGESTION,
    SERVICE_REOPEN_TASK,
)


# Only the fields the backend is strict about are validated here: it answers an
# unknown ``fill_type`` with HTTP 500. Everything else passes through unchanged.
_FILL_TANK_SCHEMA = vol.Schema(
    {
        vol.Optional("fill_type", default="full_change"): vol.In(
            ("full_change", "top_up", "adjustment")
        ),
        # ``None`` (an empty template result) counts as not given, as for the
        # measured values.
        vol.Optional("target_ec_ms"): vol.Any(
            None, vol.All(vol.Coerce(float), vol.Range(min=0))
        ),
        vol.Optional("target_ph"): vol.Any(
            None, vol.All(vol.Coerce(float), vol.Range(min=0, max=14))
        ),
    },
    extra=vol.ALLOW_EXTRA,
)


def _optional(validator: Any, default: Any = None) -> Callable[[Any], Any]:
    """Validate a value; an empty template result counts as not given."""
    schema = vol.Schema(validator)

    def validate(value: Any) -> Any:
        return default if value is None or value == "" else schema(value)

    return validate


def _single_target(value: Any) -> Any:
    """Unwrap a one-element list, the form a YAML ``target:`` arrives in."""
    if isinstance(value, list) and len(value) < 2:
        value = value[0] if value else None
    return value or None


_CONFIRM_CARE_SCHEMA = vol.Schema(
    {
        vol.Optional("action", default="confirmed"): vol.In(("confirmed", "skipped")),
        vol.Optional("device_id"): _single_target,
        vol.Optional("entity_id"): _single_target,
        vol.Optional("reminder_type"): _optional(vol.In(CARE_REMINDER_TYPES)),
        vol.Optional("volume_liters"): _optional(
            vol.All(vol.Coerce(float), vol.Range(min=0, min_included=False))
        ),
        vol.Optional("measured_ec"): _optional(
            vol.All(vol.Coerce(float), vol.Range(min=0))
        ),
        vol.Optional("measured_ph"): _optional(
            vol.All(vol.Coerce(float), vol.Range(min=0, max=14))
        ),
    },
    extra=vol.ALLOW_EXTRA,
)
_SNOOZE_CARE_SCHEMA = vol.Schema(
    {
        vol.Optional("device_id"): _single_target,
        vol.Optional("entity_id"): _single_target,
        vol.Optional("entry_id"): _optional(cv.string),
        vol.Required("reminder_type"): vol.In(CARE_REMINDER_TYPES),
        vol.Optional("snooze_days", default=1): _optional(
            vol.All(vol.Coerce(int), vol.Range(min=1, max=7)), default=1
        ),
    }
)

# A template may turn a numeric key into a number, hence ``cv.string``.
_TASK_KEY_FIELDS: dict[vol.Marker, Any] = {
    vol.Required("task_key"): vol.All(cv.string, vol.Strip, vol.Length(min=1)),
    vol.Optional("entry_id"): _optional(cv.string),
}
_ACCEPT_TASK_SUGGESTION_SCHEMA = vol.Schema(_TASK_KEY_FIELDS)
_DISMISS_TASK_SUGGESTION_SCHEMA = vol.Schema(
    {
        **_TASK_KEY_FIELDS,
        # The backend's limit for the reason.
        vol.Optional("reason"): _optional(vol.All(cv.string, vol.Length(max=500))),
    }
)
_REOPEN_TASK_SCHEMA = vol.Schema(
    {
        **_TASK_KEY_FIELDS,
        vol.Optional("undo", default=False): _optional(cv.boolean, default=False),
    }
)

# Conflict codes of a task that is no open suggestion (any more).
_NO_SUGGESTION_CODES: tuple[str, ...] = (
    "task.not_a_suggestion",
    "task.suggestion_closed",
)

# ``confirm_care`` fields that name the plant, and those only the route per
# plant records. The backend drops the measurements for any other care type.
_CARE_TARGET_FIELDS: tuple[str, ...] = ("device_id", "entity_id")
_CARE_MEASUREMENT_FIELDS: tuple[str, ...] = (
    "volume_liters",
    "measured_ec",
    "measured_ph",
)
_CARE_RECORD_FIELDS: tuple[str, ...] = (
    "reminder_type",
    "notes",
    *_CARE_MEASUREMENT_FIELDS,
)
_MEASURED_CARE_TYPES: tuple[str, ...] = ("watering", "fertilizing")


async def async_unload_entry(
    hass: HomeAssistant, entry: KamerplanterConfigEntry
) -> bool:
    """Unload a config entry."""
    # runtime_data is automatically cleaned up by HA
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        _async_remove_services_if_last(hass, entry)
    return unload_ok


@callback
def _async_remove_services_if_last(
    hass: HomeAssistant, entry: KamerplanterConfigEntry
) -> None:
    """Deregister the shared services once the last entry is unloaded.

    The services are registered globally in ``async_setup_entry`` (idempotent
    guard). They must be torn down when no Kamerplanter entry remains so a
    fully removed integration leaves no dangling service handlers behind.
    """
    remaining = [
        e
        for e in hass.config_entries.async_entries(DOMAIN)
        if e.entry_id != entry.entry_id
    ]
    if remaining:
        return
    for service in _SERVICES:
        if hass.services.has_service(DOMAIN, service):
            hass.services.async_remove(DOMAIN, service)


async def async_remove_entry(
    hass: HomeAssistant, entry: KamerplanterConfigEntry
) -> None:
    """Remove auto-registered Lovelace resources when the last entry is gone.

    Called by HA after the entry has been unloaded and is being deleted. We
    only deregister the Lovelace resources when *no* Kamerplanter entries
    remain, so reload / multi-instance setups keep their cards working.
    """
    ir.async_delete_issue(hass, DOMAIN, tenant_access_issue_id(entry.entry_id))
    remaining = [
        e
        for e in hass.config_entries.async_entries(DOMAIN)
        if e.entry_id != entry.entry_id
    ]
    if remaining:
        return
    await _async_deregister_lovelace_resources(hass)


async def _async_deregister_lovelace_resources(hass: HomeAssistant) -> None:
    """Remove all Lovelace resources we previously auto-registered."""
    try:
        from homeassistant.components.lovelace import DOMAIN as LOVELACE_DOMAIN

        lovelace_data = hass.data.get(LOVELACE_DOMAIN)
        if lovelace_data is None:
            return
        resources = getattr(lovelace_data, "resources", None)
        if resources is None:
            return

        if not resources.loaded:
            await resources.async_load()

        # Resources we own are mounted under `/<DOMAIN>/`. Match by prefix so
        # we don't depend on the JS file list still existing on disk.
        prefix = f"/{DOMAIN}/"
        owned = [r for r in resources.async_items() if r["url"].startswith(prefix)]
        for resource in owned:
            await resources.async_delete_item(resource["id"])
            _LOGGER.info("Removed Lovelace resource: %s", resource["url"])
    except Exception:
        _LOGGER.debug("Could not deregister Lovelace resources", exc_info=True)


async def _async_register_services(hass: HomeAssistant) -> None:
    """Register Kamerplanter services."""

    def _runtime_data_for(entry_id: str | None) -> KamerplanterRuntimeData | None:
        """Return the runtime_data for a specific config entry."""
        if not entry_id:
            return None
        entry = hass.config_entries.async_get_entry(entry_id)
        if entry is None or entry.domain != DOMAIN:
            return None
        return getattr(entry, "runtime_data", None)

    def _resolve_runtime_data(
        call: ServiceCall, *, ambiguity_hint: str
    ) -> KamerplanterRuntimeData | None:
        """Resolve the targeted runtime_data, with a clear error on ambiguity."""
        entry_id = resolve_entry_id(hass, dict(call.data))
        if not entry_id:
            entries = list(hass.config_entries.async_entries(DOMAIN))
            if len(entries) > 1:
                _LOGGER.error(
                    "Multiple Kamerplanter instances configured — pass an "
                    "explicit `entry_id` or %s to target one (%d entries).",
                    ambiguity_hint,
                    len(entries),
                )
            else:
                _LOGGER.error("No Kamerplanter instance found")
            return None
        return _runtime_data_for(entry_id)

    async def handle_refresh(call: ServiceCall) -> None:
        target_id = call.data.get("entry_id", "")
        entries = [
            e
            for e in hass.config_entries.async_entries(DOMAIN)
            if not target_id or e.entry_id == target_id
        ]
        for entry in entries:
            if hasattr(entry, "runtime_data"):
                for coordinator in entry.runtime_data.coordinators.values():
                    await coordinator.async_request_refresh()

    async def handle_clear_cache(call: ServiceCall) -> None:
        target_id = call.data.get("entry_id", "")
        entries = [
            e
            for e in hass.config_entries.async_entries(DOMAIN)
            if not target_id or e.entry_id == target_id
        ]
        for entry in entries:
            if hasattr(entry, "runtime_data"):
                for coordinator in entry.runtime_data.coordinators.values():
                    coordinator.data = None
                    await coordinator.async_request_refresh()

    async def handle_fill_tank(call: ServiceCall) -> None:
        """Handle the fill_tank service call."""
        _LOGGER.debug("fill_tank call.data keys: %s", list(call.data.keys()))
        tank_key = resolve_tank_key(hass, dict(call.data))
        if not tank_key:
            _LOGGER.error(
                "No tank_key or entity_id provided. Received keys: %s",
                list(call.data.keys()),
            )
            return
        fill_type = call.data["fill_type"]
        targets = {
            field: call.data[field]
            for field in ("target_ec_ms", "target_ph")
            if call.data.get(field) is not None
        }
        if fill_type == "adjustment" and not targets:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="adjustment_target_required",
            )

        runtime_data = _resolve_runtime_data(call, ambiguity_hint="a tank entity_id")
        if not runtime_data:
            return

        api = runtime_data.api

        # Fetch tank details for default volume
        tanks = await api.async_get_tanks()
        tank = next((t for t in tanks if t.get("key") == tank_key), None)
        if not tank:
            _LOGGER.error("Tank %s not found", tank_key)
            return

        volume = call.data.get("volume_liters") or tank.get("volume_liters", 0)

        # Resolve current dosages from the location coordinator
        fertilizers_used: list[dict[str, object]] = []
        loc_coord = runtime_data.coordinators.get("locations")
        if loc_coord and loc_coord.data:
            tank_location_key = tank.get("location_key")
            for loc in loc_coord.data:
                loc_key = loc.get("key") or loc.get("_key", "")
                if loc_key != tank_location_key:
                    continue
                run = loc.get("_primary_run")
                if not run:
                    break
                if run.get("_phase_entry_unread"):
                    raise HomeAssistantError(
                        translation_domain=DOMAIN,
                        translation_key="fill_tank_dosages_unread",
                        translation_placeholders={"tank": tank_key},
                    )
                current_entries = run.get(
                    "_current_phase_entries", run.get("_phase_entries", [])
                )
                for pe in current_entries:
                    for channel in pe.get("delivery_channels", []):
                        ch_label = channel.get("label", "")
                        tank_name = tank.get("name", "")
                        tank_vol = str(int(tank.get("volume_liters", 0)))
                        if (
                            tank_name.lower() in ch_label.lower()
                            or f"{tank_vol}l" in ch_label.lower().replace(" ", "")
                            or f"{tank_vol} l" in ch_label.lower()
                        ):
                            for dosage in channel.get("fertilizer_dosages", []):
                                ml = dosage.get("ml_per_liter")
                                if ml is not None and ml > 0:
                                    fertilizers_used.append(
                                        {
                                            "product_key": dosage.get("fertilizer_key"),
                                            "product_name": dosage.get(
                                                "product_name",
                                                dosage.get("fertilizer_key", "unknown"),
                                            ),
                                            "ml_per_liter": ml,
                                        }
                                    )
                break

        # Build fill event payload
        payload: dict[str, object] = {
            "fill_type": fill_type,
            "volume_liters": volume,
            "fertilizers_used": fertilizers_used,
            "performed_by": "home_assistant",
            **targets,
        }
        if call.data.get("measured_ec_ms") is not None:
            payload["measured_ec_ms"] = call.data["measured_ec_ms"]
        if call.data.get("measured_ph") is not None:
            payload["measured_ph"] = call.data["measured_ph"]
        if call.data.get("notes"):
            payload["notes"] = call.data["notes"]

        _LOGGER.info(
            "Filling tank %s (%s): %.1fL, %d fertilizers",
            tank_key,
            fill_type,
            volume,
            len(fertilizers_used),
        )

        try:
            result = await api.async_fill_tank(tank_key, payload)
            _LOGGER.info(
                "Tank fill recorded: %s",
                (result or {}).get("fill_event", {}).get("key"),
            )

            # Refresh coordinators to reflect new state
            for coordinator in runtime_data.coordinators.values():
                await coordinator.async_request_refresh()
        except Exception as err:
            _LOGGER.exception("Failed to fill tank %s", tank_key)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="fill_tank_failed",
                translation_placeholders={"tank": tank_key, "error": str(err)},
            ) from err

    async def handle_water_channel(call: ServiceCall) -> None:
        """Handle the water_channel service call."""
        _LOGGER.debug("water_channel call.data keys: %s", list(call.data.keys()))
        plant_key, channel_id = resolve_plant_channel(hass, dict(call.data))
        if not plant_key:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="water_channel_target_required",
            )

        runtime_data = _resolve_runtime_data(call, ambiguity_hint="a channel entity_id")
        if not runtime_data:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="instance_not_resolved",
            )

        api = runtime_data.api

        # Resolve dosages and volume from plant coordinator
        fertilizers_used: list[dict[str, object]] = []
        volume_liters: float | None = call.data.get("volume_liters")
        # The channel names how it is applied; "drench" only without a match.
        channel_method: str | None = None
        plant_coord = runtime_data.coordinators.get("plants")

        if plant_coord and plant_coord.data:
            plant = next(
                (p for p in plant_coord.data if p.get("key") == plant_key), None
            )
            if plant:
                dosage_data = plant.get("_current_dosages")
                if dosage_data and isinstance(dosage_data, dict):
                    for ch in dosage_data.get("channels", []):
                        ch_id = ch.get("channel_id", "")
                        if channel_id and ch_id != channel_id:
                            continue
                        if not channel_id:
                            channel_id = ch_id
                        # "any" describes a channel, not one application.
                        if ch.get("application_method") != "any":
                            channel_method = ch.get("application_method")
                        for dosage in ch.get("dosages", []):
                            ml = dosage.get("ml_per_liter")
                            fert_key = dosage.get("fertilizer_key")
                            if ml is not None and ml > 0 and fert_key:
                                fertilizers_used.append(
                                    {
                                        "fertilizer_key": fert_key,
                                        "ml_per_liter": ml,
                                    }
                                )
                        break
                if volume_liters is None:
                    volume_liters = resolve_plan_volume(plant, channel_id)

        if volume_liters is None or volume_liters <= 0:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="water_volume_required",
                translation_placeholders={
                    "plant": plant_key,
                    "channel": channel_id or "-",
                },
            )

        # Build watering log payload
        payload: dict[str, object] = {
            "application_method": call.data.get("application_method")
            or channel_method
            or "drench",
            "volume_liters": volume_liters,
            "plant_keys": [plant_key],
            "channel_id": channel_id,
            "fertilizers_used": fertilizers_used,
            "performed_by": "home_assistant",
        }
        if call.data.get("measured_ec_ms") is not None:
            payload["ec_before"] = call.data["measured_ec_ms"]
        if call.data.get("measured_ph") is not None:
            payload["ph_before"] = call.data["measured_ph"]
        if call.data.get("notes"):
            payload["notes"] = call.data["notes"]

        _LOGGER.info(
            "Watering plant %s channel '%s': %.2fL, %d fertilizers",
            plant_key,
            channel_id,
            volume_liters,
            len(fertilizers_used),
        )

        try:
            result = await api.async_create_watering_log(payload)
            log_data = (result or {}).get("log", result) or {}
            _LOGGER.info("Watering log created: %s", log_data.get("key", "unknown"))

            for coordinator in runtime_data.coordinators.values():
                await coordinator.async_request_refresh()
        except Exception as err:
            _LOGGER.exception("Failed to create watering log for plant %s", plant_key)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="water_channel_failed",
                translation_placeholders={"plant": plant_key, "error": str(err)},
            ) from err

    async def handle_confirm_care(call: ServiceCall) -> None:
        """Confirm care by notification or by plant (REQ-022, REQ-030)."""
        given = {
            field: value
            for field, value in call.data.items()
            if value is not None and value != ""
        }
        has_target = any(field in given for field in _CARE_TARGET_FIELDS)
        if "notification_key" in given:
            # Next to a key, an entity alone merely selects the instance.
            if has_target and "reminder_type" in given:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="confirm_care_target_conflict",
                )
            await _confirm_care_notification(call, given)
        elif has_target:
            await _confirm_plant_care(given)
        else:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="confirm_care_target_required",
            )

    async def _confirm_care_notification(
        call: ServiceCall, given: dict[str, Any]
    ) -> None:
        """Confirm or dismiss the care reminder a notification announces."""
        _reject_care_fields(
            "confirm_care_needs_plant",
            [field for field in _CARE_RECORD_FIELDS if field in given],
        )
        # A template may turn a numeric key into a number.
        notification_key = str(given["notification_key"])
        task_key = str(given["task_key"]) if "task_key" in given else None
        action = given["action"]

        runtime_data = _resolve_runtime_data(
            call, ambiguity_hint="an explicit entry_id"
        )
        if not runtime_data:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="instance_not_resolved",
            )

        _LOGGER.info(
            "Sending action '%s' for care notification %s",
            action,
            notification_key,
        )

        try:
            result = await runtime_data.api.async_confirm_care_reminder(
                notification_key=notification_key,
                action=action,
                task_key=task_key,
            )
            _LOGGER.info(
                "Care notification %s %s: %s",
                notification_key,
                "confirmed" if action == "confirmed" else "dismissed",
                result,
            )

            for coordinator in runtime_data.coordinators.values():
                await coordinator.async_request_refresh()
        except KamerplanterReminderNotDueError as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="confirm_care_not_due",
                translation_placeholders={"due_date": err.due_date},
            ) from err
        except KamerplanterNoResponseError as err:
            _raise_outcome_unknown(err)
        except Exception as err:
            # Confirming needs a role that may edit; dismissing does not.
            if action == "confirmed":
                _raise_if_role_forbids(err)
            # The backend only finds notifications addressed to the account
            # the API key belongs to.
            if isinstance(err, KamerplanterNotFoundError):
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="confirm_care_not_found",
                    translation_placeholders={"notification": notification_key},
                ) from err
            _LOGGER.exception(
                "Failed to send action '%s' for care notification %s",
                action,
                notification_key,
            )
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="confirm_care_failed",
                translation_placeholders={
                    "notification": notification_key,
                    "error": str(err),
                },
            ) from err

    def _reject_care_fields(
        translation_key: str, fields: list[str], **placeholders: str
    ) -> None:
        """Raise if ``fields`` were given although they have no effect here."""
        if fields:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key=translation_key,
                translation_placeholders={"fields": ", ".join(fields), **placeholders},
            )

    def _raise_outcome_unknown(err: KamerplanterNoResponseError) -> NoReturn:
        """Warn before a retry: the backend may have recorded the care."""
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="care_outcome_unknown",
            translation_placeholders={"error": str(err)},
        ) from err

    def _raise_if_role_forbids(err: Exception) -> None:
        """Name a role that may not record care.

        No access to the tenant at all is a different problem.
        """
        if isinstance(err, KamerplanterPermissionError) and not isinstance(
            err, KamerplanterTenantAccessError
        ):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="confirm_care_forbidden",
            ) from err

    async def _confirm_plant_care(given: dict[str, Any]) -> None:
        """Record care of a plant without a notification."""
        if given["action"] != "confirmed":
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="confirm_care_dismiss_needs_notification",
            )
        known = {"action", "entry_id", *_CARE_TARGET_FIELDS, *_CARE_RECORD_FIELDS}
        _reject_care_fields(
            "confirm_care_unknown_plant_fields",
            [field for field in given if field not in known],
        )
        reminder_type = given.get("reminder_type")
        if reminder_type is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="confirm_care_reminder_type_required",
            )
        if reminder_type not in _MEASURED_CARE_TYPES:
            _reject_care_fields(
                "confirm_care_measurements_not_recorded",
                [field for field in _CARE_MEASUREMENT_FIELDS if field in given],
                reminder_type=reminder_type,
            )
        payload = {
            field: given[field] for field in _CARE_RECORD_FIELDS if field in given
        }
        if "notes" in payload:
            payload["notes"] = str(payload["notes"])
        await _send_plant_care(given, "async_confirm_plant_care", payload)

    async def handle_snooze_care(call: ServiceCall) -> None:
        """Postpone a care reminder of a plant (REQ-022)."""
        await _send_plant_care(
            call.data,
            "async_snooze_plant_care",
            call.data["reminder_type"],
            call.data["snooze_days"],
        )

    async def _send_plant_care(
        target: Mapping[str, Any], api_method: str, *args: Any
    ) -> None:
        """Call a care route of the targeted plant and refresh all coordinators."""
        entry_id, plant_key = resolve_plant(hass, target)
        if target.get("entry_id") and str(target["entry_id"]) != entry_id:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="care_plant_other_instance",
                translation_placeholders={"entry_id": str(target["entry_id"])},
            )
        runtime_data = _runtime_data_for(entry_id)
        if not runtime_data:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="instance_not_resolved",
            )
        try:
            await getattr(runtime_data.api, api_method)(plant_key, *args)
        except KamerplanterNoResponseError as err:
            _raise_outcome_unknown(err)
        except KamerplanterApiError as err:
            _raise_if_role_forbids(err)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="plant_care_failed",
                translation_placeholders={"plant": plant_key, "error": str(err)},
            ) from err
        for coordinator in runtime_data.coordinators.values():
            await coordinator.async_request_refresh()

    async def _handle_task_action(
        call: ServiceCall, action: str, api_method: str
    ) -> None:
        """Run a task queue action (start/complete/skip) via the API.

        Shared body for the three first-class task services. Resolves the
        target task by ``task_key`` (primary, used by the care card) or by an
        ``entity_id`` that carries a ``task_key`` attribute, then refreshes all
        coordinators so the new task status surfaces without waiting for the
        next poll.
        """
        task_key = resolve_task_key(hass, dict(call.data))
        if not task_key:
            _LOGGER.error(
                "No task_key or entity_id provided for %s_task. Received keys: %s",
                action,
                list(call.data.keys()),
            )
            return

        runtime_data = _resolve_runtime_data(call, ambiguity_hint="a task entity_id")
        if not runtime_data:
            return

        api = runtime_data.api
        _LOGGER.info("%s task %s", action.capitalize(), task_key)

        try:
            if action == "complete":
                task_coord = runtime_data.coordinators.get("tasks")
                result = await async_complete_task(
                    api, task_coord.data if task_coord else None, task_key
                )
            else:
                result = await getattr(api, api_method)(task_key)
            _LOGGER.info(
                "Task %s %sed: status=%s",
                task_key,
                action,
                result.get("status", "unknown") if isinstance(result, dict) else "",
            )
            for coordinator in runtime_data.coordinators.values():
                await coordinator.async_request_refresh()
        except ServiceValidationError:
            # Already a translated message for the user, not a failure to log.
            raise
        except Exception as err:
            _LOGGER.exception("Failed to %s task %s", action, task_key)
            raise HomeAssistantError(
                f"Failed to {action} task {task_key}: {err}"
            ) from err

    async def handle_start_task(call: ServiceCall) -> None:
        """Handle the start_task service call."""
        await _handle_task_action(call, "start", "async_start_task")

    async def handle_complete_task(call: ServiceCall) -> None:
        """Handle the complete_task service call."""
        await _handle_task_action(call, "complete", "async_complete_task")

    async def handle_skip_task(call: ServiceCall) -> None:
        """Handle the skip_task service call."""
        await _handle_task_action(call, "skip", "async_skip_task")

    async def _decide_task(call: ServiceCall, api_method: str, *args: Any) -> None:
        """Call a suggestion or reopen route of a task and refresh everything."""
        runtime_data = _resolve_runtime_data(
            call, ambiguity_hint="an explicit entry_id"
        )
        if not runtime_data:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="instance_not_resolved",
            )
        task_key = call.data["task_key"]
        try:
            await getattr(runtime_data.api, api_method)(task_key, *args)
        except KamerplanterApiError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key=_task_error_key(err, call),
                translation_placeholders={"task": task_key, "error": str(err)},
            ) from err
        for coordinator in runtime_data.coordinators.values():
            await coordinator.async_request_refresh()

    def _task_error_key(err: KamerplanterApiError, call: ServiceCall) -> str:
        """Return the translation key that explains a refused task request."""
        reopening = call.service == SERVICE_REOPEN_TASK
        match err:
            case KamerplanterNoResponseError():
                return "task_outcome_unknown"
            case KamerplanterUnknownRouteError():
                return "task_action_unsupported"
            case KamerplanterNotFoundError():
                return "task_not_found"
            case KamerplanterConflictError() if err.code in _NO_SUGGESTION_CODES:
                return "task_not_a_suggestion"
            case KamerplanterConflictError():
                return "task_conflict"
            # The backend refuses to reopen an open task as invalid input.
            case KamerplanterValidationError() if reopening:
                return "task_not_closed"
            # No access to the tenant at all is a different problem than a role.
            case KamerplanterTenantAccessError():
                return "task_action_failed"
            case KamerplanterPermissionError() if call.data.get("undo"):
                return "task_undo_forbidden"
            case KamerplanterPermissionError():
                return "task_action_forbidden"
        return "task_action_failed"

    async def handle_accept_task_suggestion(call: ServiceCall) -> None:
        """Turn a suggested task into an ordinary open task."""
        await _decide_task(call, "async_accept_task_suggestion")

    async def handle_dismiss_task_suggestion(call: ServiceCall) -> None:
        """Close a suggested task as skipped."""
        await _decide_task(
            call, "async_dismiss_task_suggestion", call.data.get("reason")
        )

    async def handle_reopen_task(call: ServiceCall) -> None:
        """Reopen a completed or skipped task."""
        await _decide_task(call, "async_reopen_task", call.data["undo"])

    hass.services.async_register(DOMAIN, SERVICE_REFRESH, handle_refresh)
    hass.services.async_register(DOMAIN, SERVICE_CLEAR_CACHE, handle_clear_cache)
    hass.services.async_register(
        DOMAIN, SERVICE_FILL_TANK, handle_fill_tank, schema=_FILL_TANK_SCHEMA
    )
    hass.services.async_register(DOMAIN, SERVICE_WATER_CHANNEL, handle_water_channel)
    hass.services.async_register(
        DOMAIN, SERVICE_CONFIRM_CARE, handle_confirm_care, schema=_CONFIRM_CARE_SCHEMA
    )
    hass.services.async_register(
        DOMAIN, SERVICE_SNOOZE_CARE, handle_snooze_care, schema=_SNOOZE_CARE_SCHEMA
    )
    hass.services.async_register(DOMAIN, SERVICE_START_TASK, handle_start_task)
    hass.services.async_register(DOMAIN, SERVICE_COMPLETE_TASK, handle_complete_task)
    hass.services.async_register(DOMAIN, SERVICE_SKIP_TASK, handle_skip_task)
    hass.services.async_register(
        DOMAIN,
        SERVICE_ACCEPT_TASK_SUGGESTION,
        handle_accept_task_suggestion,
        schema=_ACCEPT_TASK_SUGGESTION_SCHEMA,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_DISMISS_TASK_SUGGESTION,
        handle_dismiss_task_suggestion,
        schema=_DISMISS_TASK_SUGGESTION_SCHEMA,
    )
    hass.services.async_register(
        DOMAIN, SERVICE_REOPEN_TASK, handle_reopen_task, schema=_REOPEN_TASK_SCHEMA
    )
