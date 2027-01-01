"""API client for communicating with the Kamerplanter backend."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any

from aiohttp import (
    ClientError,
    ClientResponse,
    ClientResponseError,
    ClientSession,
    ClientTimeout,
)

# Per-request timeout for the HTTP client. Coordinator paths set their own
# `asyncio.timeout`; this guards direct callers (service handlers) where no
# outer timeout exists, so a hung backend cannot block the event loop.
DEFAULT_REQUEST_TIMEOUT: ClientTimeout = ClientTimeout(total=30)

# Reverse-proxy paths can have multiple segments, but anything outside this
# alphabet (or a `..` traversal segment) is rejected — mDNS responders are
# only as trustworthy as the LAN, so we refuse to ship a bearer token down
# a path the operator cannot recognise.
API_PATH_RE = re.compile(r"^/(?:[A-Za-z0-9_\-]+(?:/[A-Za-z0-9_\-]+)*)?$")
DEFAULT_API_PATH = "/api"


_LOGGER = logging.getLogger(__name__)


# Backend page-size maximum for list routes, and an upper bound on pages read
# so a backend that ignores ``offset`` cannot keep the loop running.
_LIST_PAGE_SIZE = 200
_LIST_MAX_PAGES = 10
# Budget per page read. Not every caller sets a budget around the whole paged
# read, so each page is bounded on its own.
_LIST_PAGE_TIMEOUT = ClientTimeout(total=10)

# Preview window of a run's watering schedule: the most the backend accepts. A
# shorter window misses the next date of a long watering interval.
_WATERING_SCHEDULE_DAYS = 90

# Statuses that count as open work. ``GET /tasks`` accepts one status per call,
# so each is read on its own. ``pending`` comes first: a task started between
# the two reads then shows up in both (and is deduplicated) instead of neither.
_OPEN_TASK_STATUSES: tuple[str, ...] = ("pending", "in_progress")

# ``action_id`` per ``confirm_care`` action. The backend confirms the care
# reminder only for the ids it knows (``confirm``, ``confirm_watering``,
# ``done``); any other id just marks the notification read and acted, which
# leaves the care task open.
_CARE_ACTION_IDS: dict[str, str] = {"confirmed": "confirm", "skipped": "dismiss"}

# The backend rejects completing a photo task with the generic
# ``VALIDATION_ERROR`` code, so only the message tells the case apart.
_PHOTO_REQUIRED_MESSAGE = "requires at least one photo"

# The backend answers every 403 with the code ``FORBIDDEN``. Only the message
# tells "no access to this tenant at all" apart from a role a single route needs.
_TENANT_DENIED_MESSAGE = "access to the requested tenant"


class PagedList(list[dict[str, Any]]):
    """The rows of a paged list route.

    ``truncated`` is set when reading stopped at the page bound, so rows may be
    missing. The absence of a row from a truncated list proves nothing.
    """

    truncated: bool = False


class KamerplanterApiError(Exception):
    """Base exception for API errors."""


class KamerplanterAuthError(KamerplanterApiError):
    """The backend rejected the credentials (HTTP 401)."""


class KamerplanterConnectionError(KamerplanterApiError):
    """Connection error."""


class KamerplanterNoResponseError(KamerplanterConnectionError):
    """No answer arrived, so a write may or may not have been carried out."""


class KamerplanterNotFoundError(KamerplanterConnectionError):
    """Requested resource does not exist (HTTP 404).

    Subclasses ``KamerplanterConnectionError`` so existing ``except`` blocks
    keep treating a 404 as a (recoverable) connection-class error, while
    callers that care about the distinction can catch it specifically.
    """


class KamerplanterUnknownRouteError(KamerplanterNotFoundError):
    """The backend has no such route, so it is older than the one asked for.

    Unlike a missing record, which the backend reports with its own error body.
    """


class KamerplanterPermissionError(KamerplanterConnectionError):
    """The credentials are valid, but the backend refuses the request (HTTP 403).

    Not an authentication error: entering a new API key does not grant a role
    or a tenant membership. Subclasses ``KamerplanterConnectionError`` for the
    same reason as ``KamerplanterNotFoundError``.
    """


class KamerplanterTenantAccessError(KamerplanterPermissionError):
    """The account cannot act in the configured tenant at all.

    The backend gives this one answer for an unknown tenant, a deactivated one,
    a missing or inactive membership and an API key restricted to another tenant.
    """


class KamerplanterValidationError(KamerplanterConnectionError):
    """The backend rejected the request content (HTTP 422).

    ``details`` holds the structured reasons of the error body, each with a
    machine-readable ``code``. Subclasses ``KamerplanterConnectionError`` for the
    same reason as ``KamerplanterNotFoundError``.
    """

    def __init__(
        self, message: str = "", details: list[dict[str, Any]] | None = None
    ) -> None:
        super().__init__(message)
        self.details: list[dict[str, Any]] = details or []


class KamerplanterConflictError(KamerplanterConnectionError):
    """The request does not fit the current state of the record (HTTP 409).

    ``code`` is the machine-readable reason of the error body. Subclasses
    ``KamerplanterConnectionError`` for the same reason as
    ``KamerplanterNotFoundError``.
    """

    def __init__(self, message: str = "", code: str = "") -> None:
        super().__init__(message)
        self.code = code


class KamerplanterPhotoRequiredError(KamerplanterValidationError):
    """A task cannot be completed because it still lacks its required photo."""


class KamerplanterReminderNotDueError(KamerplanterValidationError):
    """A notification announces a care task whose day has not come yet."""

    def __init__(
        self, message: str, details: list[dict[str, Any]], due_date: str
    ) -> None:
        super().__init__(message, details)
        self.due_date = due_date


async def _error_body(resp: ClientResponse) -> dict[str, Any]:
    """Return the backend's error body, or an empty dict if it is not one."""
    try:
        body = await resp.json(content_type=None)
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


async def _error_message(resp: ClientResponse) -> str:
    """Return the ``message`` of a backend error body, or an empty string."""
    return str((await _error_body(resp)).get("message") or "")


def _week_params(current_week: int | None) -> dict[str, int] | None:
    """Return the query of a dosage route; no week lets the backend derive it."""
    return None if current_week is None else {"current_week": current_week}


@dataclass
class KamerplanterApi:
    """Client for the Kamerplanter REST API."""

    base_url: str
    session: ClientSession
    api_key: str | None = None
    tenant_slug: str | None = None
    api_path: str = "/api"

    def __post_init__(self) -> None:
        # Normalize api_path: leading slash, no trailing slash, empty allowed.
        if self.api_path and not self.api_path.startswith("/"):
            self.api_path = "/" + self.api_path
        self.api_path = self.api_path.rstrip("/")
        # Empty path is legal (mounted at the host root); anything else has
        # to match the safe-alphabet whitelist.
        if self.api_path and not API_PATH_RE.fullmatch(self.api_path):
            _LOGGER.warning(
                "Rejecting api_path %r (contains characters outside the safe "
                "alphabet); falling back to %s",
                self.api_path,
                DEFAULT_API_PATH,
            )
            self.api_path = DEFAULT_API_PATH

    @property
    def _headers(self) -> dict[str, str]:
        headers: dict[str, str] = {"Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        if self.tenant_slug:
            # The backend's global plant-keyed routes (phase history, care
            # profile/history) carry no tenant in the path and resolve it from
            # this header. A service account has no personal-tenant fallback,
            # so without it those routes answer 404.
            headers["X-Active-Tenant"] = self.tenant_slug
        return headers

    @property
    def _tenant_prefix(self) -> str:
        if self.tenant_slug:
            return f"{self.api_path}/v1/t/{self.tenant_slug}"
        return f"{self.api_path}/v1"

    async def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        url = f"{self.base_url.rstrip('/')}{path}"
        # Disable redirects so a compromised/misconfigured backend cannot
        # exfiltrate the bearer token to a different host (aiohttp does not
        # strip Authorization on cross-host redirects).
        kwargs.setdefault("allow_redirects", False)
        kwargs.setdefault("timeout", DEFAULT_REQUEST_TIMEOUT)
        try:
            async with self.session.request(
                method, url, headers=self._headers, **kwargs
            ) as resp:
                if resp.status == 401:
                    raise KamerplanterAuthError("API key invalid or revoked")
                if resp.status == 403:
                    message = await _error_message(resp)
                    if _TENANT_DENIED_MESSAGE in message:
                        raise KamerplanterTenantAccessError(
                            f"No access to Kamerplanter tenant '{self.tenant_slug}': "
                            "it does not exist, is deactivated, or the account is "
                            "not an active member"
                        )
                    raise KamerplanterPermissionError(
                        f"Kamerplanter refused access (HTTP 403) at {url}: {message}"
                    )
                if resp.status == 404:
                    # The web framework's own answer to a path nothing serves.
                    if (await _error_body(resp)).get("detail") == "Not Found":
                        raise KamerplanterUnknownRouteError(f"No such route: {url}")
                    raise KamerplanterNotFoundError(f"Not found: {url}")
                if resp.status == 409:
                    body = await _error_body(resp)
                    raise KamerplanterConflictError(
                        f"HTTP 409 from Kamerplanter at {url}: "
                        f"{body.get('message') or ''}",
                        str(body.get("error_code") or ""),
                    )
                if resp.status == 422:
                    body = await _error_body(resp)
                    details = body.get("details")
                    raise KamerplanterValidationError(
                        f"HTTP 422 from Kamerplanter at {url}: "
                        f"{body.get('message') or ''}",
                        [item for item in details if isinstance(item, dict)]
                        if isinstance(details, list)
                        else None,
                    )
                resp.raise_for_status()
                # POST actions (task start/complete/skip, fills) may answer with
                # 204 No Content or a body lacking a JSON content-type. Treat
                # those as success instead of a connection error. ``content_type=
                # None`` skips aiohttp's mimetype assertion; an empty/non-JSON
                # body then raises ValueError, which we map to ``None``.
                if resp.status == 204:
                    return None
                try:
                    return await resp.json(content_type=None)
                except ValueError:
                    return None
        except KamerplanterApiError:
            raise
        except ClientResponseError as err:
            # A gateway without an answer knows as little as a timeout here.
            error_class = (
                KamerplanterNoResponseError
                if err.status in (502, 504)
                else KamerplanterConnectionError
            )
            raise error_class(f"HTTP {err.status} from Kamerplanter at {url}") from err
        except ClientError as err:
            raise KamerplanterNoResponseError(
                f"Cannot connect to Kamerplanter at {self.base_url}"
            ) from err
        except TimeoutError as err:
            raise KamerplanterNoResponseError(
                f"Request to Kamerplanter at {url} timed out"
            ) from err

    async def _async_read_pages(
        self,
        collection: str,
        params: dict[str, Any] | None = None,
        *,
        label: str | None = None,
    ) -> PagedList:
        """Read every page of a tenant-scoped list route.

        The backend answers a bare array without a total, so a page shorter than
        the requested size marks the end. Rows can shift between two page reads;
        a row seen twice appears once, with the content of the later read.
        """
        rows: list[dict[str, Any]] = []
        truncated = False
        for page_index in range(_LIST_MAX_PAGES):
            page = await self._request(
                "GET",
                f"{self._tenant_prefix}/{collection}",
                params={
                    **(params or {}),
                    "limit": _LIST_PAGE_SIZE,
                    "offset": page_index * _LIST_PAGE_SIZE,
                },
                timeout=_LIST_PAGE_TIMEOUT,
            )
            # ``_request`` answers ``None`` for an unfollowed redirect or a
            # non-JSON body; reporting "no rows" for that would be wrong.
            if not isinstance(page, list):
                raise KamerplanterConnectionError(
                    f"Unexpected response for the {collection} list from Kamerplanter"
                )
            rows.extend(page)
            if len(page) < _LIST_PAGE_SIZE:
                break
        else:
            truncated = True
            _LOGGER.warning(
                "Kamerplanter returned at least %d %s; the list is truncated",
                _LIST_MAX_PAGES * _LIST_PAGE_SIZE,
                label or collection,
            )
        unique = {row.get("key") or row.get("_key") or id(row): row for row in rows}
        result = PagedList(unique.values())
        result.truncated = truncated
        return result

    async def async_get_health(self) -> dict[str, Any]:
        """Check backend health and retrieve version info."""
        return await self._request("GET", f"{self.api_path}/health")

    async def async_get_current_user(self) -> dict[str, Any]:
        """Validate credentials by fetching current user."""
        return await self._request("GET", f"{self.api_path}/v1/users/me")

    async def async_get_tenants(self) -> list[dict[str, Any]]:
        """Fetch tenants for the authenticated user."""
        return await self._request("GET", f"{self.api_path}/v1/tenants")

    async def async_check_tenant_access(self) -> None:
        """Raise ``KamerplanterTenantAccessError`` if the tenant is off limits.

        ``/users/me`` accepts any valid key, so it does not prove access to the
        configured tenant.
        """
        answer = await self._request(
            "GET", f"{self._tenant_prefix}/sites", params={"limit": 1}
        )
        # ``_request`` answers ``None`` for an unfollowed redirect or a non-JSON
        # body; that proves nothing about access.
        if not isinstance(answer, list):
            raise KamerplanterConnectionError(
                "Unexpected response for the sites list from Kamerplanter"
            )

    async def async_get_plants(self) -> PagedList:
        """Fetch all plant instances, including removed ones."""
        return await self._async_read_pages("plant-instances")

    async def async_get_plant_phase_history(
        self, plant_key: str
    ) -> list[dict[str, Any]]:
        """Fetch phase history for a plant instance (non-tenant-scoped)."""
        return await self._request(
            "GET", f"{self.api_path}/v1/plant-instances/{plant_key}/phases/history"
        )

    async def async_get_plant_current_phase(self, plant_key: str) -> dict[str, Any]:
        """Fetch the current phase snapshot, which names the next phase."""
        return await self._request(
            "GET", f"{self.api_path}/v1/plant-instances/{plant_key}/phases/current"
        )

    async def async_get_sites(self) -> PagedList:
        """Fetch all sites (top-level locations)."""
        return await self._async_read_pages("sites")

    async def async_get_locations(self, site_key: str) -> list[dict[str, Any]]:
        """Fetch locations for a site."""
        return await self._request(
            "GET", f"{self._tenant_prefix}/locations", params={"site_key": site_key}
        )

    async def async_get_location_tree(self, site_key: str) -> list[dict[str, Any]]:
        """Fetch full location tree for a site."""
        return await self._request(
            "GET", f"{self._tenant_prefix}/sites/{site_key}/location-tree"
        )

    async def async_get_site_weather_forecast(self, site_key: str) -> dict[str, Any]:
        """Fetch a site's weather forecast incl. the proactive frost warning.

        Backs the per-site frost-forecast binary sensor (issue #53). The backend
        is graceful: when no forecast source is configured it returns 200 with
        the ``forecast_*`` summary fields set to ``None`` (never a 404/500).
        """
        return await self._request(
            "GET", f"{self._tenant_prefix}/sites/{site_key}/weather-forecast"
        )

    async def async_get_site_water_balance(self, site_key: str) -> dict[str, Any]:
        """Fetch a site's stored water balance and the rain of its previous day.

        ``runs`` holds only the runs the backend computed a demand for today; it
        is empty when the daily computation has not run. Backends before 0.6.0
        do not have this route.
        """
        return await self._request(
            "GET", f"{self._tenant_prefix}/sites/{site_key}/water-balance"
        )

    async def async_get_all_locations(self) -> PagedList:
        """Fetch all locations across all sites (including nested children).

        Truncated when the underlying site list is.
        """
        sites = await self.async_get_sites()
        all_locations = PagedList()
        all_locations.truncated = sites.truncated
        for site in sites:
            site_key = site.get("key") or site.get("_key", "")
            if not site_key:
                continue
            # Fetch tree nodes and flatten
            tree = await self.async_get_location_tree(site_key)
            # Also fetch flat details for full field set
            top_level = await self.async_get_locations(site_key)
            detail_by_key = {loc.get("key", ""): loc for loc in top_level}
            # Collect all child keys from tree, then fetch their details
            child_keys: list[str] = []
            self._collect_child_keys(tree, child_keys)
            for ck in child_keys:
                try:
                    child_locs = await self.async_get_locations_by_parent(site_key, ck)
                    for cl in child_locs:
                        detail_by_key[cl.get("key", "")] = cl
                except KamerplanterApiError:
                    pass
            # Flatten tree to get all keys, then return details
            flat_keys: list[str] = []
            self._flatten_tree_keys(tree, flat_keys)
            for key in flat_keys:
                if key in detail_by_key:
                    all_locations.append(detail_by_key[key])
                else:
                    # Fallback: use tree node data (fewer fields)
                    node = self._find_tree_node(tree, key)
                    if node:
                        node["site_key"] = site_key
                        all_locations.append(node)
        return all_locations

    async def async_get_locations_by_parent(
        self, site_key: str, parent_key: str
    ) -> list[dict[str, Any]]:
        """Fetch child locations for a parent location."""
        return await self._request(
            "GET",
            f"{self._tenant_prefix}/locations",
            params={"site_key": site_key, "parent_location_key": parent_key},
        )

    @staticmethod
    def _collect_child_keys(
        nodes: list[dict[str, Any]], parent_keys: list[str]
    ) -> None:
        """Collect keys of nodes that have children."""
        for node in nodes:
            children = node.get("children", [])
            if children:
                parent_keys.append(node.get("key", ""))
                KamerplanterApi._collect_child_keys(children, parent_keys)

    @staticmethod
    def _flatten_tree_keys(nodes: list[dict[str, Any]], keys: list[str]) -> None:
        """Flatten tree to a list of all keys."""
        for node in nodes:
            key = node.get("key", "")
            if key:
                keys.append(key)
            KamerplanterApi._flatten_tree_keys(node.get("children", []), keys)

    @staticmethod
    def _find_tree_node(nodes: list[dict[str, Any]], key: str) -> dict[str, Any] | None:
        """Find a node by key in a tree."""
        for node in nodes:
            if node.get("key") == key:
                return node
            found = KamerplanterApi._find_tree_node(node.get("children", []), key)
            if found:
                return found
        return None

    async def async_get_plant_nutrient_plan(
        self, plant_key: str
    ) -> dict[str, Any] | None:
        """Fetch the nutrient plan assigned to a plant instance."""
        try:
            return await self._request(
                "GET",
                f"{self._tenant_prefix}/plant-instances/{plant_key}/nutrient-plan",
            )
        except KamerplanterApiError:
            return None

    async def async_get_run_nutrient_plan(self, run_key: str) -> dict[str, Any] | None:
        """Fetch the nutrient plan assigned to a planting run."""
        try:
            result = await self._request(
                "GET", f"{self._tenant_prefix}/planting-runs/{run_key}/nutrient-plan"
            )
            return result.get("plan") if result else None
        except KamerplanterApiError:
            return None

    async def async_get_plant_current_dosages(
        self, plant_key: str, current_week: int | None = None
    ) -> dict[str, Any]:
        """Fetch the plan phase entry that applies to a plant, with its dosages.

        Without ``current_week`` the backend derives the plan week itself; a week
        sent overrides that. Backends up to 0.6.1 require it (HTTP 422). The
        answer carries ``message`` instead of an entry when none applies.
        """
        return await self._request(
            "GET",
            f"{self._tenant_prefix}/plant-instances/{plant_key}/current-dosages",
            params=_week_params(current_week),
        )

    async def async_get_run_current_dosages(self, run_key: str) -> dict[str, Any]:
        """Fetch the plan phase entry that applies to a planting run.

        Backends up to 0.6.1 do not have this route.
        """
        return await self._request(
            "GET", f"{self._tenant_prefix}/planting-runs/{run_key}/current-dosages"
        )

    async def async_get_plant_active_channels(
        self, plant_key: str, current_week: int | None = None
    ) -> list[dict[str, Any]]:
        """Fetch active delivery channels for a plant instance.

        ``current_week`` as for ``async_get_plant_current_dosages``.
        """
        try:
            return await self._request(
                "GET",
                f"{self._tenant_prefix}/plant-instances/{plant_key}/active-channels",
                params=_week_params(current_week),
            )
        except KamerplanterApiError:
            return []

    async def async_get_plan_phase_entries(self, plan_key: str) -> list[dict[str, Any]]:
        """Fetch phase entries for a nutrient plan."""
        try:
            return await self._request(
                "GET", f"{self._tenant_prefix}/nutrient-plans/{plan_key}/entries"
            )
        except KamerplanterApiError:
            return []

    async def async_get_run_phase_timeline(self, run_key: str) -> list[dict[str, Any]]:
        """Fetch phase timeline for a planting run."""
        try:
            return await self._request(
                "GET", f"{self._tenant_prefix}/planting-runs/{run_key}/phase-timeline"
            )
        except KamerplanterApiError:
            return []

    async def async_get_fertilizers(self) -> PagedList:
        """Fetch all fertilizers (for name lookup)."""
        return await self._async_read_pages("fertilizers")

    async def async_get_planting_runs(self) -> PagedList:
        """Fetch all planting runs, including finished ones."""
        return await self._async_read_pages("planting-runs")

    async def async_get_open_tasks(self) -> list[dict[str, Any]]:
        """Fetch all open tasks: pending ones and those already started.

        Includes the tasks the backend merely proposes (``suggested``); they stay
        open until the user accepts or dismisses them.
        """
        tasks: list[dict[str, Any]] = []
        for status in _OPEN_TASK_STATUSES:
            tasks.extend(
                await self._async_read_pages(
                    "tasks", {"status": status}, label=f"{status} tasks"
                )
            )
        # A task started between the two reads must not appear twice. The later
        # read wins, so it carries the newer status.
        unique = {task.get("key", id(task)): task for task in tasks}
        return list(unique.values())

    async def async_get_runs_by_location(self, location_key: str) -> PagedList:
        """Fetch planting runs assigned to a location."""
        return await self._async_read_pages(
            "planting-runs", {"location_key": location_key}
        )

    async def async_get_run_watering_schedule(self, run_key: str) -> dict[str, Any]:
        """Fetch watering schedule for a planting run."""
        return await self._request(
            "GET",
            f"{self._tenant_prefix}/planting-runs/{run_key}/watering-schedule",
            params={"days_ahead": _WATERING_SCHEDULE_DAYS},
        )

    async def async_start_task(self, task_key: str) -> dict[str, Any]:
        """Mark a task as started via the start endpoint."""
        return await self._request(
            "POST",
            f"{self._tenant_prefix}/tasks/{task_key}/start",
            json={},
        )

    async def async_complete_task(self, task_key: str) -> dict[str, Any]:
        """Mark a task as completed via the complete endpoint.

        Raises ``KamerplanterPhotoRequiredError`` when the task still needs a
        photo, which this client cannot supply.
        """
        try:
            return await self._request(
                "POST",
                f"{self._tenant_prefix}/tasks/{task_key}/complete",
                json={},
            )
        except KamerplanterValidationError as err:
            if _PHOTO_REQUIRED_MESSAGE in str(err):
                raise KamerplanterPhotoRequiredError(str(err)) from err
            raise

    async def async_skip_task(self, task_key: str) -> dict[str, Any]:
        """Mark a task as skipped via the skip endpoint."""
        return await self._request(
            "POST",
            f"{self._tenant_prefix}/tasks/{task_key}/skip",
            json={},
        )

    async def async_accept_task_suggestion(self, task_key: str) -> dict[str, Any]:
        """Turn a suggested task into an ordinary open task."""
        return await self._request(
            "POST", f"{self._tenant_prefix}/tasks/{task_key}/accept-suggestion"
        )

    async def async_dismiss_task_suggestion(
        self, task_key: str, reason: str | None = None
    ) -> dict[str, Any]:
        """Close a suggested task as skipped, optionally with a reason."""
        return await self._request(
            "POST",
            f"{self._tenant_prefix}/tasks/{task_key}/dismiss-suggestion",
            json={"reason": reason} if reason else {},
        )

    async def async_reopen_task(
        self, task_key: str, undo: bool = False
    ) -> dict[str, Any]:
        """Reopen a completed or skipped task.

        ``undo`` also cancels the care the completion recorded.
        """
        return await self._request(
            "POST",
            f"{self._tenant_prefix}/tasks/{task_key}/reopen",
            json={"undo": undo},
        )

    async def async_get_tanks(self) -> PagedList:
        """Fetch all tanks."""
        return await self._async_read_pages("tanks")

    async def async_fill_tank(
        self, tank_key: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """Record a tank fill event."""
        return await self._request(
            "POST",
            f"{self._tenant_prefix}/tanks/{tank_key}/fills",
            json=payload,
        )

    async def async_get_tank_latest_fill(self, tank_key: str) -> dict[str, Any] | None:
        """Fetch the latest fill event for a tank."""
        try:
            return await self._request(
                "GET", f"{self._tenant_prefix}/tanks/{tank_key}/fills/latest"
            )
        except KamerplanterApiError:
            return None

    async def async_create_watering_log(
        self, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """Create a watering log entry."""
        return await self._request(
            "POST",
            f"{self._tenant_prefix}/watering-logs",
            json=payload,
        )

    async def async_get_tank_alerts(self, tank_key: str) -> list[dict[str, Any]]:
        """Fetch the alerts of a tank, computed from its latest stored state.

        Empty without a problem, but also for a tank without a stored state.
        """
        return await self._request(
            "GET", f"{self._tenant_prefix}/tanks/{tank_key}/alerts"
        )

    async def async_get_due_maintenance(self) -> list[dict[str, Any]]:
        """Fetch the next date of every active maintenance schedule of all tanks."""
        return await self._request(
            "GET", f"{self._tenant_prefix}/tanks/maintenance/due"
        )

    async def async_get_tank_sensors(self, tank_key: str) -> list[dict[str, Any]]:
        """Fetch HA sensor mappings linked to a tank."""
        try:
            return await self._request(
                "GET", f"{self._tenant_prefix}/tanks/{tank_key}/sensors"
            )
        except KamerplanterApiError:
            return []

    # --- Care reminders (REQ-022) ---

    async def async_get_care_profile(self, plant_key: str) -> dict[str, Any] | None:
        """Fetch care profile for a plant (auto-created if missing)."""
        try:
            return await self._request(
                "GET",
                f"{self.api_path}/v1/care-reminders/plants/{plant_key}/profile",
            )
        except KamerplanterApiError:
            return None

    async def async_get_care_history(
        self, plant_key: str, reminder_type: str = "watering", limit: int = 1
    ) -> list[dict[str, Any]]:
        """Fetch care confirmation history for a plant, newest first.

        Holds snoozed and skipped reminders too, told apart by ``action``.
        """
        try:
            return await self._request(
                "GET",
                f"{self.api_path}/v1/care-reminders/plants/{plant_key}/history",
                params={"reminder_type": reminder_type, "limit": limit},
            )
        except KamerplanterApiError:
            return []

    async def async_confirm_plant_care(
        self, plant_key: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """Record care of a plant, due or not, without a notification."""
        return await self._request(
            "POST",
            f"{self.api_path}/v1/care-reminders/plants/{plant_key}/confirm",
            json=payload,
        )

    async def async_snooze_plant_care(
        self, plant_key: str, reminder_type: str, snooze_days: int
    ) -> dict[str, Any]:
        """Postpone a plant's care reminder by 1 to 7 days."""
        return await self._request(
            "POST",
            f"{self.api_path}/v1/care-reminders/plants/{plant_key}/snooze",
            json={"reminder_type": reminder_type, "snooze_days": snooze_days},
        )

    # --- Notification endpoints (REQ-030) ---

    async def async_confirm_care_reminder(
        self,
        notification_key: str,
        action: str = "confirmed",
        task_key: str | None = None,
    ) -> dict[str, Any]:
        """Confirm (``confirmed``) or merely dismiss (``skipped``) a care reminder.

        ``task_key`` names the occurrence the notification announced. Backends
        up to v0.6.1 ignore it. Raises ``KamerplanterReminderNotDueError`` when
        the announced care task is not due yet.
        """
        params = {"action_id": _CARE_ACTION_IDS[action]}
        if task_key:
            params["task_key"] = task_key
        try:
            return await self._request(
                "POST",
                f"{self._tenant_prefix}/notifications/{notification_key}/act",
                params=params,
            )
        except KamerplanterValidationError as err:
            for detail in err.details:
                if detail.get("code") == "reminder_not_due" and detail.get("due_date"):
                    raise KamerplanterReminderNotDueError(
                        str(err), err.details, str(detail["due_date"])
                    ) from err
            raise

    # --- IPM / Integrated Pest Management (REQ-010) ---

    async def _async_read_ipm(
        self, plant_key: str, resource: str, expected: type
    ) -> Any | None:
        """Read one IPM resource of a plant; ``None`` means the read failed.

        The backend answers "nothing recorded" with HTTP 200 and an empty
        result. A 404 means it does not know the plant, which says nothing about
        its safety, so it counts as failed like any other error.
        """
        try:
            payload = await self._request(
                "GET", f"{self._tenant_prefix}/ipm/plants/{plant_key}/{resource}"
            )
        except KamerplanterApiError as err:
            _LOGGER.debug("Could not read IPM %s for %s: %s", resource, plant_key, err)
            return None
        return payload if isinstance(payload, expected) else None

    async def async_get_pest_inspections(
        self, plant_key: str
    ) -> list[dict[str, Any]] | None:
        """Fetch pest/disease inspections recorded for a plant, newest first.

        Each item carries ``pressure_level`` (none/low/medium/high/critical),
        ``inspected_at``, ``detected_pest_keys`` and ``symptoms_observed``.
        Empty when none is recorded, ``None`` when the read failed.
        """
        return await self._async_read_ipm(plant_key, "inspections", list)

    async def async_get_karenz(self, plant_key: str) -> list[dict[str, Any]] | None:
        """Fetch the active harvest-safety intervals (Karenz) for a plant.

        The backend returns a *list* of periods, each with ``active_ingredient``,
        ``treatment_name``, ``applied_at``, ``safety_interval_days`` and
        ``safe_date`` (empty list when no treatment imposes a waiting period).
        ``None`` when the read failed.
        """
        return await self._async_read_ipm(plant_key, "karenz", list)

    async def async_get_harvest_safety(self, plant_key: str) -> dict[str, Any] | None:
        """Fetch whether a plant may be harvested given active Karenz periods.

        Returns ``can_harvest`` (bool) and ``blocking_treatments`` (list), or
        ``None`` when the read failed. ``None`` must never be read as "safe".
        """
        return await self._async_read_ipm(plant_key, "harvest-safety", dict)

    # --- Home Assistant publishing (opt-in exposure selection) ---

    async def async_get_ha_published_keys(self, entity_type: str) -> list[str] | None:
        """Return the entity keys the tenant marked as HA-published, or None.

        ``entity_type`` is one of ``plant`` / ``tank`` / ``location``. The
        backend exposes HA publishing as opt-in: only keys explicitly enabled
        in Kamerplanter are returned (an empty list means "nothing published
        yet"). ``None`` is returned only when the backend predates the
        ha-publish feature (HTTP 404); callers then fall back to publishing
        everything for backwards compatibility. Genuine connection/auth errors
        propagate so the coordinator can surface them.
        """
        try:
            result = await self._request(
                "GET",
                f"{self._tenant_prefix}/ha-publish/enabled-keys/{entity_type}",
            )
        except KamerplanterNotFoundError:
            return None
        if not isinstance(result, dict):
            # "Nothing published" would remove every device.
            raise KamerplanterConnectionError(
                "Unexpected response for the published keys from Kamerplanter"
            )
        return result.get("entity_keys", [])
