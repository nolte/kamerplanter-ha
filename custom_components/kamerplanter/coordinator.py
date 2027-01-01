"""DataUpdateCoordinators for the Kamerplanter integration."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable, Iterator
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
)
from homeassistant.util import dt as dt_util

from .api import (
    KamerplanterApi,
    KamerplanterApiError,
    KamerplanterAuthError,
    KamerplanterConnectionError,
    KamerplanterTenantAccessError,
    KamerplanterUnknownRouteError,
    KamerplanterValidationError,
)
from .const import (
    CONF_POLL_IPM,
    CONF_POLL_LOCATIONS,
    CONF_POLL_PLANTS,
    CONF_POLL_TASKS,
    CONF_POLL_WEATHER,
    CONF_TENANT_SLUG,
    DEFAULT_POLL_IPM,
    DEFAULT_POLL_LOCATIONS,
    DEFAULT_POLL_PLANTS,
    DEFAULT_POLL_TASKS,
    DEFAULT_POLL_WEATHER,
    DOMAIN,
    EVENT_IPM_ALERT,
    ISSUE_TENANT_ACCESS_DENIED,
    TANK_HOLDER_MARKER,
)
from .helpers import (
    annotate_tasks_with_names,
    dominant_phase,
    drop_duplicate_care_tasks,
    maintenance_dates,
    next_maintenance,
    normalize_maintenance,
    normalize_tasks,
    parse_backend_datetime,
    phase_entry_for_week,
    phase_names_match,
    plant_display_name,
    run_timeline_rows,
)

# Pest pressure levels that trigger an IPM alert event.
IPM_ALERT_LEVELS: frozenset[str] = frozenset({"high", "critical"})

# Care history rows read per plant: enough to look past a run of snoozed or
# skipped reminders for the last real watering.
_CARE_HISTORY_LIMIT = 10

# How long a backend that cannot derive the plan week is not asked for it again.
_PLAN_WEEK_RETRY = timedelta(days=1)

# How long a route the backend does not have is not asked for again.
_MISSING_ROUTE_RETRY = timedelta(days=1)

# Budget of a supplementary read. It is shorter than that of an update, so a
# hanging one is given up and the update goes on without it.
_OPTIONAL_READ_TIMEOUT = 10

_LOGGER = logging.getLogger(__name__)


async def _annotate_tasks(
    api: KamerplanterApi, tasks: list[dict[str, Any]], language: str
) -> None:
    """Attach readable plant/display names to a task list in place (issue #57).

    Loads the plant instances once to resolve each task's referenced plant into
    a human-readable label. Plant loading failures are non-fatal — tasks keep
    their raw backend name so the coordinator update never aborts over naming.
    """
    try:
        async with asyncio.timeout(10):
            plants = await api.async_get_plants()
    except Exception:  # noqa: BLE001
        _LOGGER.debug("Could not load plants for task name resolution")
        plants = []
    annotate_tasks_with_names(tasks, plants, language)


class TaskList(list[dict[str, Any]]):
    """The open tasks, with the backend's suggestions kept apart.

    A suggestion is not work to do until the user accepts it, so it must not be
    found among the tasks. Both count for equality: the coordinator notifies its
    entities only when its data differs.
    """

    def __init__(
        self,
        tasks: Iterable[dict[str, Any]] = (),
        suggestions: Iterable[dict[str, Any]] = (),
    ) -> None:
        super().__init__(tasks)
        self.suggestions = list(suggestions)

    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, list)
            and super().__eq__(other)
            and self.suggestions == getattr(other, "suggestions", [])
        )

    def __ne__(self, other: object) -> bool:
        return not self == other


async def _fetch_open_tasks(api: KamerplanterApi, language: str) -> TaskList:
    """Read all open tasks and suggestions and enrich them for the entities."""
    # The API client bounds each page read itself, so this needs no budget.
    rows = await api.async_get_open_tasks()
    normalize_tasks(rows)
    tasks = drop_duplicate_care_tasks([r for r in rows if not r.get("suggested")])
    suggestions = [row for row in rows if row.get("suggested")]
    await _annotate_tasks(api, [*tasks, *suggestions], language)
    return TaskList(tasks, suggestions)


def _is_truncated(rows: list[dict[str, Any]]) -> bool:
    """Whether a list read stopped at the page bound (see ``PagedList``)."""
    return getattr(rows, "truncated", False)


async def _fetch_published_keys(
    api: KamerplanterApi, entity_type: str
) -> set[str] | None:
    """Return the set of HA-published keys for an entity type, or None.

    ``None`` means the backend predates per-entity HA publishing, so callers
    must not filter (publish everything for backwards compatibility). An empty
    set means the feature exists but nothing is published yet — strict opt-in,
    so nothing is exposed to Home Assistant.
    """
    keys = await api.async_get_ha_published_keys(entity_type)
    return None if keys is None else set(keys)


def _filter_published(
    items: list[dict[str, Any]],
    published: set[str] | None,
    key: Callable[[dict[str, Any]], str] = lambda i: i.get("key", ""),
) -> list[dict[str, Any]]:
    """Keep only HA-published items.

    ``published is None`` (feature unavailable on the backend) keeps everything;
    an empty set keeps nothing (strict opt-in). The single chokepoint for the
    opt-in semantics shared by the plant/location/tank/IPM coordinators.
    """
    if published is None:
        return items
    return [item for item in items if key(item) in published]


def _last_confirmed_day(history: list[dict[str, Any]]) -> str | None:
    """Return the local day of the newest confirmed entry of a care history.

    A snoozed or skipped reminder is in the history too, but nothing was done.
    """
    for entry in history:
        confirmed = entry.get("action") == "confirmed" and parse_backend_datetime(
            entry.get("confirmed_at")
        )
        if confirmed:
            return dt_util.as_local(confirmed).date().isoformat()
    return None


def _group_active_plants(
    plants: list[dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    """Group the active plants by the location they are placed at.

    A plant names its location itself, with or without a slot. Old records may
    carry only the slot, whose location the plant list resolves.
    """
    by_location: dict[str, list[dict[str, Any]]] = {}
    for plant in plants:
        location_key = plant.get("location_key") or (plant.get("slot") or {}).get(
            "location_key"
        )
        if location_key and not plant.get("removed_on"):
            by_location.setdefault(location_key, []).append(plant)
    return by_location


def _calc_current_week(started_at_iso: str | None) -> int:
    """Calculate the week number since a start date (1-based).

    Counts UTC calendar days, as the backend and its web UI do, so the week
    changes at the same moment everywhere. Falls back to week 1 when the
    timestamp is missing or malformed, so a bad ``current_phase_started_at``
    never aborts a coordinator update.
    """
    started = parse_backend_datetime(started_at_iso)
    if started is None:
        return 1
    days = (datetime.now(tz=timezone.utc).date() - started.date()).days
    return max(1, days // 7 + 1)


def _calc_plan_week(
    entries: list[dict[str, Any]],
    phase_name: str | None,
    phase_started_at: str | None,
) -> int | None:
    """Return the plan week (1 = first week of the plan) of a plant or run.

    Only for backends that do not derive it themselves (up to 0.6.1).

    The first week of the current phase in the plan plus the weeks spent in that
    phase; an unknown phase start counts as the first week of the phase. A phase
    that runs longer than planned moves on into the following weeks of the plan.
    ``None`` when the plan has no entry for the phase.
    """
    if not phase_name:
        return None
    for entry in sorted(entries, key=lambda e: e.get("sequence_order", 0)):
        if phase_names_match(entry.get("phase_name"), phase_name):
            weeks_in_phase = _calc_current_week(phase_started_at) - 1
            return entry.get("week_start", 0) + weeks_in_phase
    return None


def _apply_local_plant_week(plant: dict[str, Any], plan: dict[str, Any]) -> int:
    """Return the week to ask an old backend for, and set it if it is a plan week.

    The week is the week of the plan, which the backend matches against the phase
    entries. A phase the plan does not contain leaves only the weeks since
    planting, which are no plan week and therefore not shown as one.
    """
    week = _calc_plan_week(
        plan.get("phase_entries", []),
        plant.get("current_phase"),
        plant.get("current_phase_started_at"),
    )
    if week is None:
        return _calc_current_week(plant.get("planted_on"))
    plant["_current_week"] = week
    return week


def _current_run_phase(run: dict[str, Any]) -> tuple[str | None, str | None]:
    """Return name and start of the phase a run is in."""
    rows, current = run_timeline_rows(run)
    if current is None:
        return dominant_phase(run), None
    return rows[current].get("phase_name"), rows[current].get("actual_entered_at")


def _apply_local_run_plan_week(run: dict[str, Any]) -> None:
    """Set the plan week and its phase entry on a run from its phase timeline.

    Without a known plan week both stay unset. A week no entry covers keeps
    showing the last entry of the plan.
    """
    entries = run.get("_phase_entries", [])
    phase_name, entered_at = _current_run_phase(run)
    week = _calc_plan_week(entries, phase_name, entered_at)
    if week is not None:
        entry = phase_entry_for_week(entries, week, phase_name)
        run["_current_week"] = week
        run["_current_phase_entries"] = [entry] if entry else entries[-1:]


def tenant_access_issue_id(entry_id: str) -> str:
    """Return the id of the repair issue for a config entry's tenant access."""
    return f"{ISSUE_TENANT_ACCESS_DENIED}_{entry_id}"


class KamerplanterCoordinator(DataUpdateCoordinator[list[dict[str, Any]]]):
    """Base for all Kamerplanter coordinators.

    ``data_complete`` is ``False`` while ``data`` may lack elements that exist in
    the backend. Nothing may be concluded from an element missing then. The
    coordinators the device cleanup relies on (plants, locations, runs, weather)
    maintain it.

    An update sets it directly before it returns, with nothing awaited in
    between: it has to describe ``data``, which still holds the previous
    result while an update is running.
    """

    api: KamerplanterApi
    data_complete: bool = True

    # Until when the plan week is computed here, set once the backend proved too
    # old to derive it, so that it is not asked in vain on every update. A backend
    # upgrade is noticed when this expires, or earlier by a failed update.
    _local_plan_week_until: datetime | None = None

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize the coordinator."""
        super().__init__(*args, **kwargs)
        # Plants and runs whose dosages could not be read, to log it only once.
        self._dosages_unread: set[str] = set()
        # The same for the supplementary reads of ``_async_read_optional``.
        self._optional_unread: set[str] = set()
        # Routes the backend does not have, and when to ask for them again.
        self._missing_routes: dict[str, datetime] = {}

    @contextmanager
    def _backend_errors(self) -> Iterator[None]:
        """Translate API errors of an update into what Home Assistant expects.

        Every update reads a tenant-scoped list first, so finishing without an
        error proves tenant access and clears the repair issue.
        """
        try:
            yield
        except TimeoutError as err:
            self._local_plan_week_until = None
            self._missing_routes.clear()
            raise UpdateFailed("API request timed out") from err
        except KamerplanterAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except KamerplanterConnectionError as err:
            self._local_plan_week_until = None
            self._missing_routes.clear()
            if isinstance(err, KamerplanterTenantAccessError):
                self._raise_tenant_access_issue()
            raise UpdateFailed(str(err)) from err
        ir.async_delete_issue(
            self.hass, DOMAIN, tenant_access_issue_id(self.config_entry.entry_id)
        )

    def _raise_tenant_access_issue(self) -> None:
        """Tell the user that the account cannot act in the configured tenant."""
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            tenant_access_issue_id(self.config_entry.entry_id),
            is_fixable=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key=ISSUE_TENANT_ACCESS_DENIED,
            translation_placeholders={
                "tenant": str(self.config_entry.data.get(CONF_TENANT_SLUG, ""))
            },
        )

    def _route_missing(self, route: str) -> bool:
        """Whether the backend proved not to have a route, lately."""
        retry_at = self._missing_routes.get(route)
        return retry_at is not None and dt_util.utcnow() < retry_at

    async def _async_read_optional[T](
        self,
        route: str,
        item: str,
        expected: type[T],
        read: Callable[[], Awaitable[Any]],
    ) -> T | None:
        """Read data the update can do without; ``None`` when it is not available.

        ``_route_missing(route)`` then tells a backend without the route from a
        failed read. A failure is logged once until the read succeeds again.
        """
        if self._route_missing(route):
            return None
        try:
            async with asyncio.timeout(_OPTIONAL_READ_TIMEOUT):
                answer = await read()
            # ``None`` is an unfollowed redirect or a non-JSON body.
            if not isinstance(answer, expected):
                raise KamerplanterConnectionError("Unexpected answer")
        except KamerplanterUnknownRouteError:
            self._missing_routes[route] = dt_util.utcnow() + _MISSING_ROUTE_RETRY
            _LOGGER.debug("The backend has no route for the %s", route)
            return None
        except (KamerplanterApiError, TimeoutError) as err:
            if item not in self._optional_unread:
                self._optional_unread.add(item)
                _LOGGER.warning(
                    "Could not read the %s: %s", item, err or "request timed out"
                )
            return None
        self._optional_unread.discard(item)
        return answer

    async def _async_read_dosages(
        self, key: str, read: Callable[[], Awaitable[dict[str, Any]]]
    ) -> dict[str, Any]:
        """Read a current-dosages answer; log a failure once and raise it."""
        try:
            answer = await read()
            # ``None`` is an unfollowed redirect or a non-JSON body.
            if not isinstance(answer, dict):
                raise KamerplanterConnectionError("Unexpected current-dosages answer")
        except (KamerplanterUnknownRouteError, KamerplanterValidationError):
            raise
        except KamerplanterApiError as err:
            if key not in self._dosages_unread:
                self._dosages_unread.add(key)
                _LOGGER.warning(
                    "Could not read the current dosages of %s: %s", key, err
                )
            raise
        self._dosages_unread.discard(key)
        return answer

    async def _async_server_dosages(
        self, key: str, read: Callable[[], Awaitable[dict[str, Any]]]
    ) -> dict[str, Any] | None:
        """Ask the backend which plan week and phase entry apply to a plant or run.

        ``None`` only when the backend is too old to derive the week, which is
        the one case for the local computation: it requires the week (HTTP 422),
        lacks the route, or answers without ``plan_week``. Empty when no entry
        applies. A failed read raises.
        """
        now = dt_util.utcnow()
        if self._local_plan_week_until and now < self._local_plan_week_until:
            return None
        try:
            answer = await self._async_read_dosages(key, read)
        except (KamerplanterUnknownRouteError, KamerplanterValidationError):
            answer = {}
        if "plan_week" in answer or "reason" in answer:
            self._local_plan_week_until = None
            return answer if "plan_week" in answer else {}
        self._local_plan_week_until = now + _PLAN_WEEK_RETRY
        return None

    def _plan_followers(self) -> list[dict[str, Any]]:
        """Return the plants or runs of the previous update."""
        return self.data or []

    def _keep_previous(self, resource: dict[str, Any], *fields: str) -> bool:
        """Carry fields over from the previous update after a failed read.

        Only while the plant or run follows the same plan. ``False`` when the
        first field was not known before either.
        """
        plan_key = resource["_nutrient_plan"].get("key")
        for previous in self._plan_followers():
            if (
                previous.get("key") == resource["key"]
                and (previous.get("_nutrient_plan") or {}).get("key") == plan_key
            ):
                resource.update({n: previous[n] for n in fields if n in previous})
                return fields[0] in previous and "_phase_entry_unread" not in previous
        return False

    async def _async_apply_run_plan_week(self, run: dict[str, Any]) -> None:
        """Set the plan week and its phase entry on a run that follows a plan.

        When they cannot be read, the previous ones stay; without previous ones
        ``_phase_entry_unread`` tells this from a plan without a matching entry.
        """
        if not run["_nutrient_plan"]:
            return
        key = run["key"]
        # Set even without an entry: unset means "any entry of the plan".
        run["_current_phase_entries"] = []
        try:
            answer = await self._async_server_dosages(
                key, lambda: self.api.async_get_run_current_dosages(key)
            )
        except KamerplanterApiError:
            answer = {"entry_key": None}
        if answer is None:
            del run["_current_phase_entries"]
            _apply_local_run_plan_week(run)
            return
        if not answer:
            return
        # The entries are a read of their own, which may have failed as well.
        entries = [
            entry
            for entry in run.get("_phase_entries", [])
            if answer["entry_key"] and entry.get("key") == answer["entry_key"]
        ]
        if entries:
            run["_current_phase_entries"] = entries
            run["_current_week"] = answer["plan_week"]
        elif not self._keep_previous(run, "_current_phase_entries", "_current_week"):
            run["_phase_entry_unread"] = True

    async def _async_load_fertilizer_names(self) -> dict[str, str]:
        """Return fertilizer names by key; empty when they cannot be read."""
        try:
            fertilizers = await self.api.async_get_fertilizers()
        except KamerplanterAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except KamerplanterConnectionError:
            _LOGGER.debug("Could not pre-load fertilizer names for %s", self.name)
            return {}
        return {
            f.get("key", ""): f.get("product_name", f.get("name", ""))
            for f in fertilizers
        }


class KamerplanterPlantCoordinator(KamerplanterCoordinator):
    """Coordinator for plant data."""

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, api: KamerplanterApi
    ) -> None:
        interval = entry.options.get(CONF_POLL_PLANTS, DEFAULT_POLL_PLANTS)
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_plants",
            config_entry=entry,
            update_interval=timedelta(seconds=interval),
            always_update=False,
        )
        self.api = api
        self._fert_lookup: dict[str, str] = {}

    async def _async_setup(self) -> None:
        """Load static data once (fertilizer names for dosage enrichment)."""
        self._fert_lookup = await self._async_load_fertilizer_names()

    async def _async_update_data(self) -> list[dict[str, Any]]:
        with self._backend_errors():
            async with asyncio.timeout(30):
                plants = await self.api.async_get_plants()
                published = await _fetch_published_keys(self.api, "plant")
                active_plants = _filter_published(
                    [p for p in plants if not p.get("removed_on")], published
                )

                # Parallel enrichment instead of sequential
                enrichment_tasks = [
                    self._enrich_plant(plant) for plant in active_plants
                ]
                await asyncio.gather(*enrichment_tasks, return_exceptions=True)

                self.data_complete = not _is_truncated(plants)
                return active_plants

    async def _enrich_plant(self, plant: dict[str, Any]) -> None:
        """Enrich a single plant with nutrient plan, dosages, and history."""
        key = plant["key"]

        # Nutrient plan + phase entries
        try:
            plan = await self.api.async_get_plant_nutrient_plan(key)
            plant["_nutrient_plan"] = plan
            # Enrich plan with phase entries (needed for progress calculation)
            if plan and plan.get("key"):
                try:
                    entries = await self.api.async_get_plan_phase_entries(plan["key"])
                    plan["phase_entries"] = entries
                except Exception:  # noqa: BLE001
                    plan["phase_entries"] = []
        except Exception:  # noqa: BLE001
            plant["_nutrient_plan"] = None

        # Current dosages (only if plan present). The backend derives the plan week.
        plan = plant.get("_nutrient_plan")
        if plan:
            week: int | None = None
            plant["_current_dosages"] = None
            try:
                dosages = await self._async_server_dosages(
                    key, lambda: self.api.async_get_plant_current_dosages(key)
                )
                if dosages is None:
                    week = _apply_local_plant_week(plant, plan)
                    dosages = await self._async_read_dosages(
                        key, lambda: self.api.async_get_plant_current_dosages(key, week)
                    )
                    if "plan_week" in dosages:
                        # Upgraded meanwhile: let the next update ask for the week.
                        self._local_plan_week_until = None
                elif dosages:
                    plant["_current_week"] = dosages["plan_week"]
                if dosages and "message" not in dosages:
                    plant["_current_dosages"] = dosages
            except KamerplanterApiError:
                self._keep_previous(plant, "_current_dosages", "_current_week")
            try:
                plant[
                    "_active_channels"
                ] = await self.api.async_get_plant_active_channels(key, week)
            except Exception:  # noqa: BLE001
                plant["_active_channels"] = []
        else:
            plant["_current_dosages"] = None
            plant["_active_channels"] = []

        # Phase history
        try:
            plant["_phase_history"] = await self.api.async_get_plant_phase_history(key)
        except Exception:  # noqa: BLE001
            plant["_phase_history"] = []

        # The successor as the backend resolves it. None when the read fails,
        # nothing follows, or the plant is driven by a phase sequence, for
        # which the backend names no successor yet.
        try:
            current = await self.api.async_get_plant_current_phase(key)
            plant["_next_phase"] = current.get("next_phase")
        except Exception:  # noqa: BLE001
            plant["_next_phase"] = None

        # Watering background data. The next watering date is not derived here: it
        # is the due date of the plant's open watering task (task coordinator).
        plant["_watering_interval_days"] = None
        plant["_watering_last_date"] = None
        try:
            profile = await self.api.async_get_care_profile(key)
            if profile:
                plant["_watering_interval_days"] = profile.get(
                    "watering_interval_learned"
                ) or profile.get("watering_interval_days")
                plant["_watering_last_date"] = _last_confirmed_day(
                    await self.api.async_get_care_history(
                        key, "watering", _CARE_HISTORY_LIMIT
                    )
                )
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Could not read the watering data of plant %s", key)


class KamerplanterLocationCoordinator(KamerplanterCoordinator):
    """Coordinator for location data enriched with assigned runs/instances."""

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, api: KamerplanterApi
    ) -> None:
        interval = entry.options.get(CONF_POLL_LOCATIONS, DEFAULT_POLL_LOCATIONS)
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_locations",
            config_entry=entry,
            update_interval=timedelta(seconds=interval),
            always_update=False,
        )
        self.api = api
        self._fert_lookup: dict[str, str] = {}
        # ``None`` until the tanks were read, so "not read" is not "no tanks".
        self._all_tanks: list[dict[str, Any]] | None = None
        # The dates of the last due-maintenance answer, as it was sent.
        self._maintenance_dates: set[tuple[Any, ...]] = set()

    def _plan_followers(self) -> list[dict[str, Any]]:
        """Return the primary runs of the previous update."""
        return [loc["_primary_run"] for loc in self.data or [] if "_primary_run" in loc]

    async def _async_setup(self) -> None:
        """Pre-load fertilizer names and tank list (rarely change)."""
        self._fert_lookup = await self._async_load_fertilizer_names()

        await self._async_load_tanks()

    async def _async_load_tanks(self) -> None:
        """Read the tank list; a failure leaves it unread for the next update."""
        try:
            self._all_tanks = await self.api.async_get_tanks()
        except KamerplanterAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except KamerplanterConnectionError:
            _LOGGER.debug("Could not load the tank list")

    async def _async_update_data(self) -> list[dict[str, Any]]:
        with self._backend_errors():
            async with asyncio.timeout(30):
                locations = await self.api.async_get_all_locations()
                if self._all_tanks is None:
                    await self._async_load_tanks()
                complete = not (
                    _is_truncated(locations)
                    or self._all_tanks is None
                    or _is_truncated(self._all_tanks)
                )
                published_loc = await _fetch_published_keys(self.api, "location")
                published_tank = await _fetch_published_keys(self.api, "tank")
                locations = _filter_published(
                    locations,
                    published_loc,
                    key=lambda loc: loc.get("key") or loc.get("_key", ""),
                )

                all_plants: list[dict[str, Any]] = []
                if locations:
                    try:
                        all_plants = await self.api.async_get_plants()
                    except KamerplanterConnectionError:
                        _LOGGER.debug("Could not load plants for the locations")
                plants_by_location = _group_active_plants(all_plants)

                for loc in locations:
                    loc_key = loc.get("key") or loc.get("_key", "")
                    if not loc_key:
                        continue
                    # Fetch runs assigned to this location
                    try:
                        runs = await self.api.async_get_runs_by_location(loc_key)
                    except Exception:  # noqa: BLE001
                        runs = []
                    active_runs = [
                        r
                        for r in runs
                        if r.get("status") not in ("completed", "cancelled")
                    ]
                    loc["_active_runs"] = active_runs
                    loc["_active_run_count"] = len(active_runs)

                    # Derive plant count
                    run_plant_count = sum(
                        r.get("actual_quantity", 0) for r in active_runs
                    )
                    placed_plants = plants_by_location.get(loc_key, [])
                    loc["_active_plants"] = placed_plants
                    loc["_active_plant_count"] = max(
                        run_plant_count, len(placed_plants)
                    )
                    loc["_run_plant_count"] = run_plant_count
                    _LOGGER.debug(
                        "Location %s: %d active runs, %d run_plants, %d placed_plants",
                        loc_key,
                        len(active_runs),
                        run_plant_count,
                        len(placed_plants),
                    )

                    # Enrich primary run
                    primary = active_runs[0] if active_runs else None
                    if primary:
                        run_key = primary.get("key", "")
                        plan = await self.api.async_get_run_nutrient_plan(run_key)
                        primary["_nutrient_plan"] = plan
                        if plan and plan.get("key"):
                            entries = await self.api.async_get_plan_phase_entries(
                                plan["key"]
                            )
                            for entry in entries:
                                for channel in entry.get("delivery_channels", []):
                                    for dosage in channel.get("fertilizer_dosages", []):
                                        fk = dosage.get("fertilizer_key", "")
                                        if (
                                            fk
                                            and fk in self._fert_lookup
                                            and "product_name" not in dosage
                                        ):
                                            dosage["product_name"] = self._fert_lookup[
                                                fk
                                            ]
                            primary["_phase_entries"] = entries
                        timeline = await self.api.async_get_run_phase_timeline(run_key)
                        primary["_timeline"] = timeline
                        await self._async_apply_run_plan_week(primary)
                        loc["_primary_run"] = primary

                # Expose every HA-published tank as a standalone device, decoupled
                # from whether its parent location is published (issue #59). Tanks
                # whose location survived the publish filter hang off that location
                # (keeps the legacy location-tank sensors + fertigation volume
                # lookup working); tanks whose location is unpublished or absent are
                # collected on a synthetic holder appended to the data, so sensor.py
                # and the device cleanup still find them without a dedicated
                # coordinator. The opt-in semantics stay at the single
                # ``_filter_published`` chokepoint.
                # Copies, because the tank list is kept across updates: enriching
                # its rows would change the previous data too, and a change that
                # is in both is not reported to the entities.
                published_tanks = [
                    dict(tank)
                    for tank in _filter_published(self._all_tanks or [], published_tank)
                ]

                # Enrich every published tank once (fill status + HA sensor map),
                # regardless of its location's publish state.
                for tank in published_tanks:
                    tk = tank.get("key", "")
                    if not tk:
                        continue
                    try:
                        tank[
                            "_latest_fill"
                        ] = await self.api.async_get_tank_latest_fill(tk)
                    except Exception:  # noqa: BLE001
                        tank["_latest_fill"] = None
                    try:
                        tank["_ha_sensors"] = await self.api.async_get_tank_sensors(tk)
                    except Exception:  # noqa: BLE001
                        tank["_ha_sensors"] = []

                tanks_by_loc: dict[str, list[dict[str, Any]]] = {}
                for tank in published_tanks:
                    tlk = tank.get("location_key")
                    if tlk:
                        tanks_by_loc.setdefault(tlk, []).append(tank)

                published_loc_keys: set[str] = set()
                for loc in locations:
                    loc_key = loc.get("key") or loc.get("_key", "")
                    if loc_key:
                        published_loc_keys.add(loc_key)
                    loc["_tanks"] = tanks_by_loc.get(loc_key, [])

                # Published tanks whose location is not among the published
                # locations (or that carry no location_key) would otherwise be
                # dropped. Attach them to a keyless synthetic holder so they still
                # surface as standalone tank devices. Consumers that key off a
                # location skip this entry via ``if not loc_key``.
                orphan_tanks = [
                    tank
                    for tank in published_tanks
                    if (tank.get("location_key") or "") not in published_loc_keys
                ]
                if orphan_tanks:
                    locations.append({TANK_HOLDER_MARKER: True, "_tanks": orphan_tanks})

            # Not within the budget above: the reads before it can use up most of
            # it, and a hanging read here would then fail the whole update.
            await self._async_add_tank_monitoring(published_tanks)
            self.data_complete = complete
            return locations

    async def _async_add_tank_monitoring(self, tanks: list[dict[str, Any]]) -> None:
        """Add ``_alerts`` and ``_maintenance`` to the tanks.

        ``None`` means the read failed. Without the backend route the field is
        missing, so that no entity is created for it.

        Only values that are shown are kept, as coarse as they are shown: an
        alert may carry the age of the solution, which grows with every read, and
        any difference to the previous data makes all entities update.
        """
        tanks = [tank for tank in tanks if tank.get("key")]
        if not tanks:
            return

        async def read_alerts(tank: dict[str, Any]) -> None:
            key = tank["key"]
            alerts = await self._async_read_optional(
                "tank alerts",
                f"alerts of tank {key}",
                list,
                lambda: self.api.async_get_tank_alerts(key),
            )
            if self._route_missing("tank alerts"):
                return
            tank["_alerts"] = alerts and [
                {
                    name: round(value, 1) if isinstance(value, float) else value
                    for name, value in alert.items()
                }
                for alert in alerts
            ]

        async def read_maintenance() -> None:
            due = await self._async_read_optional(
                "tank maintenance",
                "due tank maintenance",
                list,
                self.api.async_get_due_maintenance,
            )
            if self._route_missing("tank maintenance"):
                return
            if due is not None:
                dates = maintenance_dates(due)
                normalize_maintenance(due, dt_util.utcnow(), self._maintenance_dates)
                self._maintenance_dates = dates
            for tank in tanks:
                tank["_maintenance"] = (
                    None
                    if due is None
                    else next_maintenance(
                        [item for item in due if item.get("tank_key") == tank["key"]]
                    )
                )

        await asyncio.gather(read_maintenance(), *(read_alerts(t) for t in tanks))


class KamerplanterRunCoordinator(KamerplanterCoordinator):
    """Coordinator for planting run data."""

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, api: KamerplanterApi
    ) -> None:
        interval = entry.options.get(CONF_POLL_PLANTS, DEFAULT_POLL_PLANTS)
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_runs",
            config_entry=entry,
            update_interval=timedelta(seconds=interval),
            always_update=False,
        )
        self.api = api
        self._fert_lookup: dict[str, str] = {}

    async def _async_setup(self) -> None:
        """Load static data once (fertilizer names)."""
        self._fert_lookup = await self._async_load_fertilizer_names()

    async def _async_update_data(self) -> list[dict[str, Any]]:
        with self._backend_errors():
            async with asyncio.timeout(30):
                runs = await self.api.async_get_planting_runs()

                # Enrich each run in parallel. Isolating enrichment per run
                # (return_exceptions=True) keeps a single run's failure from
                # dropping the whole update, and cuts poll latency for setups
                # with several active runs.
                await asyncio.gather(
                    *(self._enrich_run(run) for run in runs),
                    return_exceptions=True,
                )

                self.data_complete = not _is_truncated(runs)
                return runs

    async def _enrich_run(self, run: dict[str, Any]) -> None:
        """Enrich a single planting run with plan, timeline, plan week, schedule."""
        if run.get("status") in ("completed", "cancelled"):
            return
        key = run.get("key")
        if not key:
            # A run without a key cannot be enriched; surface a graceful
            # UpdateFailed instead of a raw KeyError. Isolated by the caller's
            # gather(return_exceptions=True), so only this run is skipped.
            raise UpdateFailed("Planting run is missing its key")

        plan = await self.api.async_get_run_nutrient_plan(key)
        run["_nutrient_plan"] = plan
        if plan and plan.get("key"):
            entries = await self.api.async_get_plan_phase_entries(plan["key"])
            for entry in entries:
                for channel in entry.get("delivery_channels", []):
                    for dosage in channel.get("fertilizer_dosages", []):
                        fk = dosage.get("fertilizer_key", "")
                        if (
                            fk
                            and fk in self._fert_lookup
                            and "product_name" not in dosage
                        ):
                            dosage["product_name"] = self._fert_lookup[fk]
            run["_phase_entries"] = entries
        timeline = await self.api.async_get_run_phase_timeline(key)
        run["_timeline"] = timeline
        await self._async_apply_run_plan_week(run)

        # Watering schedule (next watering dates)
        try:
            ws = await self.api.async_get_run_watering_schedule(key)
            run["_watering_schedule"] = ws
        except Exception:  # noqa: BLE001
            run["_watering_schedule"] = None


class KamerplanterTaskCoordinator(KamerplanterCoordinator):
    """Coordinator for open tasks (pending and in progress) and suggestions.

    The only reader of tasks: the overdue ones are derived from its data (see
    ``overdue_tasks``) instead of ``GET /tasks/overdue``, which omits started
    tasks and lists a task due earlier today as overdue already.
    """

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, api: KamerplanterApi
    ) -> None:
        interval = entry.options.get(CONF_POLL_TASKS, DEFAULT_POLL_TASKS)
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_tasks",
            config_entry=entry,
            update_interval=timedelta(seconds=interval),
            always_update=False,
        )
        self.api = api

    async def _async_update_data(self) -> TaskList:
        with self._backend_errors():
            return await _fetch_open_tasks(self.api, self.hass.config.language)


def _days_until(date_iso: str | None) -> int | None:
    """Return whole days from today until an ISO date/datetime (negative = past)."""
    if not date_iso:
        return None
    try:
        parsed = datetime.fromisoformat(date_iso)
    except ValueError:
        try:
            parsed = datetime.combine(
                date.fromisoformat(date_iso[:10]), datetime.min.time()
            )
        except ValueError:
            return None
    target = parsed.date() if parsed.tzinfo is None else parsed.astimezone().date()
    return (target - date.today()).days


def _days_since(date_iso: str | None) -> int | None:
    """Return whole days from an ISO date/datetime until today (negative = future)."""
    days = _days_until(date_iso)
    return None if days is None else -days


class KamerplanterIpmCoordinator(KamerplanterCoordinator):
    """Coordinator for IPM data (pest pressure, Karenz, harvest safety) per plant.

    The backend exposes IPM only through granular, plant-scoped endpoints, so we
    aggregate them client-side into one record per active plant. The record list
    mirrors the plant-coordinator shape (each item carries ``key`` = plant_key),
    which lets the IPM sensors reuse ``KpSensorBase._find_resource``.
    """

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, api: KamerplanterApi
    ) -> None:
        interval = entry.options.get(CONF_POLL_IPM, DEFAULT_POLL_IPM)
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_ipm",
            config_entry=entry,
            update_interval=timedelta(seconds=interval),
            always_update=False,
        )
        self.api = api
        # Remember the last pressure level per plant so we only fire an alert
        # on the transition *into* a high/critical level, not every poll.
        self._prev_pressure: dict[str, str] = {}

    async def _async_update_data(self) -> list[dict[str, Any]]:
        with self._backend_errors():
            async with asyncio.timeout(30):
                plants = await self.api.async_get_plants()
                published = await _fetch_published_keys(self.api, "plant")
                active_plants = _filter_published(
                    [p for p in plants if not p.get("removed_on")], published
                )

                records = await asyncio.gather(
                    *(self._build_ipm_record(plant) for plant in active_plants),
                    return_exceptions=True,
                )
                result = [r for r in records if isinstance(r, dict)]
                self._fire_alerts(result)
                return result

    async def _build_ipm_record(self, plant: dict[str, Any]) -> dict[str, Any]:
        """Aggregate the per-plant IPM endpoints into a single record."""
        key = plant.get("key")
        if not key:
            # Guard against malformed plant records: a graceful UpdateFailed
            # instead of a raw KeyError. The caller's gather isolates it, so
            # only this plant is skipped (filtered out by the dict check).
            raise UpdateFailed("Plant instance is missing its key")
        inspections, karenz, harvest = await asyncio.gather(
            self.api.async_get_pest_inspections(key),
            self.api.async_get_karenz(key),
            self.api.async_get_harvest_safety(key),
            return_exceptions=True,
        )
        # ``None`` = the read failed. It stays distinct from an empty answer all
        # the way to the entities: a failed read must not look like "safe".
        if isinstance(inspections, BaseException):
            inspections = None
        if isinstance(karenz, BaseException) or karenz is None:
            karenz = []
        if isinstance(harvest, BaseException) or harvest is None:
            harvest = {}

        latest: dict[str, Any] = max(
            inspections or [],
            key=lambda i: i.get("inspected_at") or "",
            default={},
        )
        known = inspections is not None

        record: dict[str, Any] = {
            "key": key,
            "plant_name": plant_display_name(plant),
            "pressure_level": latest.get("pressure_level", "none") if known else None,
            "detected_pest_keys": latest.get("detected_pest_keys", [])
            if known
            else None,
            "last_inspection_at": latest.get("inspected_at"),
            "last_inspection_days": _days_since(latest.get("inspected_at")),
            "karenz_remaining_days": None,
            "karenz_safe_date": None,
            "treatment_name": None,
            "active_ingredient": None,
            "can_harvest": harvest.get("can_harvest"),
            "blocking_treatments": harvest.get("blocking_treatments"),
        }

        # The backend returns a list of Karenz periods; the one with the latest
        # safe_date binds harvest the longest, so it drives the sensor values.
        periods = [k for k in karenz if isinstance(k, dict) and k.get("safe_date")]
        if periods:
            binding = max(periods, key=lambda k: k["safe_date"])
            record["karenz_safe_date"] = binding.get("safe_date")
            record["karenz_remaining_days"] = max(
                0, _days_until(binding.get("safe_date")) or 0
            )
            record["treatment_name"] = binding.get("treatment_name")
            record["active_ingredient"] = binding.get("active_ingredient")

        return record

    def _fire_alerts(self, records: list[dict[str, Any]]) -> None:
        """Fire EVENT_IPM_ALERT when a plant transitions into high/critical.

        An unknown level neither fires nor counts as a transition: the last known
        level is kept, so a failed read cannot trigger a repeated alert.
        """
        current: dict[str, str] = {}
        for record in records:
            key = record["key"]
            level = record["pressure_level"]
            was = self._prev_pressure.get(key, "none")
            if level is None:
                current[key] = was
                continue
            current[key] = level
            if level in IPM_ALERT_LEVELS and was not in IPM_ALERT_LEVELS:
                self.hass.bus.async_fire(
                    EVENT_IPM_ALERT,
                    {
                        "plant_key": key,
                        "plant_name": record.get("plant_name"),
                        "pressure_level": level,
                        "detected_pest_keys": record.get("detected_pest_keys", []),
                    },
                )
        self._prev_pressure = current


class KamerplanterWeatherCoordinator(KamerplanterCoordinator):
    """Coordinator for the per-site weather forecast, frost warning, water balance.

    Reads ``GET /sites/{site_key}/weather-forecast`` once per site (issue #53).
    The per-location frost endpoint no longer carries the proactive forecast
    fields, so a site with N locations no longer triggers N identical forecast
    reads — reading per site is the efficiency win that backend change enabled.

    Weather changes slowly, hence a much longer default poll interval than the
    other coordinators. One record per site, keyed by ``key`` so the frost
    sensors reuse ``find_by_key``. Sites are not subject to the HA-publish
    opt-in gate (there is no ``site`` published-key type), so every site with a
    reachable forecast surfaces a frost sensor.

    ``GET /sites/{site_key}/water-balance`` adds a second read per site. The
    backend writes it after a weather fetch, several times a day at most.
    """

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, api: KamerplanterApi
    ) -> None:
        interval = entry.options.get(CONF_POLL_WEATHER, DEFAULT_POLL_WEATHER)
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_weather",
            config_entry=entry,
            update_interval=timedelta(seconds=interval),
            always_update=False,
        )
        self.api = api

    async def _async_update_data(self) -> list[dict[str, Any]]:
        with self._backend_errors():
            async with asyncio.timeout(30):
                sites = await self.api.async_get_sites()
                records = await asyncio.gather(
                    *(self._build_site_record(site) for site in sites),
                    return_exceptions=True,
                )
                self.data_complete = not _is_truncated(sites)
                return [r for r in records if isinstance(r, dict)]

    async def _build_site_record(self, site: dict[str, Any]) -> dict[str, Any]:
        """Read one site's forecast into a flat frost-summary record.

        A per-site forecast error is non-fatal: the site still yields a record
        with ``None`` frost fields (sensor state ``unknown``) so a transient
        error does not make the entity disappear.
        """
        site_key = site.get("key") or site.get("_key", "")
        if not site_key:
            # Isolated by the caller's gather; only this malformed site is skipped.
            raise UpdateFailed("Site is missing its key")
        forecast, water_balance = await asyncio.gather(
            self._read_forecast(site_key), self._read_water_balance(site, site_key)
        )
        return {
            "key": site_key,
            "name": site.get("name", site_key),
            "type": site.get("type"),
            "frost_warning": forecast.get("forecast_frost_warning"),
            "min_temperature": forecast.get("forecast_min_temperature"),
            "expected_date": forecast.get("forecast_expected_date"),
            "source": forecast.get("forecast_source"),
            **water_balance,
        }

    async def _read_forecast(self, site_key: str) -> dict[str, Any]:
        try:
            return await self.api.async_get_site_weather_forecast(site_key) or {}
        except KamerplanterApiError:
            return {}

    async def _read_water_balance(
        self, site: dict[str, Any], site_key: str
    ) -> dict[str, Any]:
        """Return the ``water_balance`` field of a site record.

        ``None`` means the read failed. The field is missing when there can be no
        balance: the backend has no such route, or the site has no coordinates,
        without which the backend fetches no weather and computes no demand.
        """
        if site.get("gps_coordinates", True) is None:
            return {}
        balance = await self._async_read_optional(
            "water balance",
            f"water balance of site {site_key}",
            dict,
            lambda: self.api.async_get_site_water_balance(site_key),
        )
        return (
            {} if self._route_missing("water balance") else {"water_balance": balance}
        )
