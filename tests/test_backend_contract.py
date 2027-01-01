"""Paging, incomplete lists and refused requests, from HTTP answer to coordinator."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import urlsplit

import pytest
from aiohttp import ClientResponseError
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_URL
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import UpdateFailed
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.kamerplanter import async_remove_entry
from custom_components.kamerplanter.api import (
    KamerplanterApi,
    KamerplanterAuthError,
    KamerplanterConnectionError,
    KamerplanterPermissionError,
    KamerplanterTenantAccessError,
)
from custom_components.kamerplanter.const import (
    CONF_API_KEY,
    CONF_TENANT_SLUG,
    DOMAIN,
)
from custom_components.kamerplanter.coordinator import (
    KamerplanterIpmCoordinator,
    KamerplanterLocationCoordinator,
    KamerplanterPlantCoordinator,
    KamerplanterRunCoordinator,
    KamerplanterTaskCoordinator,
    KamerplanterWeatherCoordinator,
)

PREFIX = "/api/v1/t/garden/"
LISTS = ("plant-instances", "planting-runs", "sites", "tanks", "fertilizers", "tasks")
COORDINATORS = (
    KamerplanterPlantCoordinator,
    KamerplanterLocationCoordinator,
    KamerplanterRunCoordinator,
    KamerplanterTaskCoordinator,
    KamerplanterIpmCoordinator,
    KamerplanterWeatherCoordinator,
)

# Bodies as sent by the backend's ``app_error_response``.
TENANT_DENIED = {
    "error_code": "FORBIDDEN",
    "message": "You do not have access to the requested tenant.",
}
ROLE_DENIED = {
    "error_code": "FORBIDDEN",
    "message": "Requires at least grower role.",
}

# The web framework's answer to a path without a route.
UNKNOWN_ROUTE = {"detail": "Not Found"}

Answer = tuple[int, Any]


class Response:
    """What the API client uses of an aiohttp response and its context manager.

    No mocks: a test may send thousands of requests within a real timeout.
    """

    def __init__(self, status: int, body: Any) -> None:
        self.status = status
        self._body = body

    async def __aenter__(self) -> Response:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        return None

    async def json(self, *, content_type: str | None = "application/json") -> Any:
        return self._body

    def raise_for_status(self) -> None:
        if self.status >= 400:
            raise ClientResponseError(MagicMock(), (), status=self.status)


class Backend:
    """A minimal backend behind an aiohttp-like session.

    ``rows`` holds the list routes, paged as in the backend's
    ``get_pagination``. ``answers`` overrides a path below the tenant prefix, as
    an answer or a function of the query;
    ``refuse`` answers every request.
    """

    def __init__(self, **rows: list[dict[str, Any]]) -> None:
        self.rows = {name.replace("_", "-"): data for name, data in rows.items()}
        self.answers: dict[str, Answer | Callable[[dict[str, Any]], Answer]] = {}
        self.refuse: Answer | None = None
        self.requests: list[tuple[str, dict[str, Any]]] = []
        self.on_request: Callable[[], None] = lambda: None

    def _answer(self, path: str, params: dict[str, Any]) -> Answer:
        if self.refuse:
            return self.refuse
        name = path.removeprefix(PREFIX)
        if name in self.answers:
            answer = self.answers[name]
            return answer(params) if callable(answer) else answer
        if name in LISTS:
            assert 1 <= params.get("limit", 50) <= 200  # above: HTTP 422
            start = params.get("offset", 0)
            page = self.rows.get(name, [])[start : start + params.get("limit", 50)]
            return 200, [dict(row) for row in page]
        return 404, {"error_code": "ENTITY_NOT_FOUND", "message": "not found"}

    def request(self, method: str, url: str, **kwargs: Any) -> Response:
        params = kwargs.get("params") or {}
        path = urlsplit(url).path
        status, body = self._answer(path, params)
        self.requests.append((path.removeprefix(PREFIX), params))
        self.on_request()
        return Response(status, body)

    def offsets(self, name: str) -> list[int]:
        return [p.get("offset", 0) for n, p in self.requests if n == name]


def _api(backend: Backend) -> KamerplanterApi:
    return KamerplanterApi(
        base_url="http://host:8000", session=backend, tenant_slug="garden"
    )


def _entry() -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_URL: "http://host:8000",
            CONF_API_KEY: "kp_x",
            CONF_TENANT_SLUG: "garden",
        },
    )


def _keys(count: int, prefix: str = "k") -> list[dict[str, Any]]:
    return [{"key": f"{prefix}{i:05}"} for i in range(count)]


# --- Paging ---


@pytest.mark.parametrize(
    ("method", "collection"),
    [
        ("async_get_plants", "plant-instances"),
        ("async_get_planting_runs", "planting-runs"),
        ("async_get_sites", "sites"),
        ("async_get_tanks", "tanks"),
        ("async_get_fertilizers", "fertilizers"),
    ],
)
async def test_every_list_reads_all_pages(method: str, collection: str) -> None:
    backend = Backend(**{collection: _keys(450)})

    rows = await getattr(_api(backend), method)()

    assert list(rows) == _keys(450)
    assert rows.truncated is False
    assert backend.offsets(collection) == [0, 200, 400]


@pytest.mark.parametrize(
    ("count", "offsets"), [(0, [0]), (199, [0]), (200, [0, 200]), (201, [0, 200])]
)
async def test_short_page_ends_the_read(count: int, offsets: list[int]) -> None:
    backend = Backend(tanks=_keys(count))
    assert len(await _api(backend).async_get_tanks()) == count
    assert backend.offsets("tanks") == offsets


async def test_runs_by_location_keep_the_filter_on_every_page() -> None:
    backend = Backend(planting_runs=_keys(250))
    assert len(await _api(backend).async_get_runs_by_location("loc")) == 250
    assert [p["location_key"] for _, p in backend.requests] == ["loc", "loc"]


async def test_row_shifted_onto_the_next_page_appears_once() -> None:
    """A row inserted between two reads pushes the last one onto the next page."""
    backend = Backend(tanks=_keys(250))

    def _insert() -> None:
        backend.on_request = lambda: None
        backend.rows["tanks"] = [{"key": "a-new"}, *backend.rows["tanks"]]

    backend.on_request = _insert
    rows = await _api(backend).async_get_tanks()

    assert [r["key"] for r in rows] == [r["key"] for r in _keys(250)]


async def test_page_bound_marks_the_list_truncated(caplog) -> None:
    backend = Backend(sites=_keys(2001), plant_instances=_keys(1999))
    api = _api(backend)

    sites = await api.async_get_sites()

    assert (len(sites), sites.truncated) == (2000, True)
    assert "2000 sites" in caplog.text
    assert (await api.async_get_plants()).truncated is False


async def test_non_list_answer_is_an_error() -> None:
    backend = Backend()
    backend.answers["tanks"] = (200, None)
    with pytest.raises(KamerplanterConnectionError, match="tanks"):
        await _api(backend).async_get_tanks()


async def test_unusable_published_keys_are_an_error() -> None:
    """An unreadable selection is not "nothing published" (removes all devices)."""
    backend = Backend()
    backend.answers["ha-publish/enabled-keys/plant"] = (200, None)
    with pytest.raises(KamerplanterConnectionError):
        await _api(backend).async_get_ha_published_keys("plant")


async def test_timeout_is_a_connection_error() -> None:
    session = MagicMock()
    session.request.return_value.__aenter__ = AsyncMock(side_effect=TimeoutError)
    with pytest.raises(KamerplanterConnectionError, match="timed out"):
        await _api(session).async_get_tanks()


async def test_all_active_plants_reach_the_coordinator(hass: HomeAssistant) -> None:
    """Removed plants fill the pages too, but no active plant is lost."""
    plants = [
        {**row, "removed_on": "2026-01-01" if i % 3 else None}
        for i, row in enumerate(_keys(450))
    ]
    coord = KamerplanterPlantCoordinator(
        hass, _entry(), _api(Backend(plant_instances=plants))
    )

    data = await coord._async_update_data()

    assert [p["key"] for p in data] == [p["key"] for p in plants if not p["removed_on"]]
    assert coord.data_complete is True


# --- Completeness signal ---


@pytest.mark.parametrize(
    ("cls", "collection"),
    [
        (KamerplanterPlantCoordinator, "plant-instances"),
        (KamerplanterRunCoordinator, "planting-runs"),
        (KamerplanterWeatherCoordinator, "sites"),
    ],
)
async def test_coordinator_reports_truncation(
    hass: HomeAssistant, cls: type, collection: str
) -> None:
    # asyncio's debug mode stores a stack trace for every task, and each row starts
    # at least one: that alone could take longer than the coordinator's timeout.
    hass.loop.set_debug(False)
    # Removed / finished rows skip the enrichment and keep this test fast.
    rows = [
        {**row, "removed_on": "2026-01-01", "status": "completed"}
        for row in _keys(2000)
    ]
    backend = Backend(**{collection: rows})
    coord = cls(hass, _entry(), _api(backend))

    await coord._async_update_data()
    assert coord.data_complete is False

    backend.rows[collection].pop()
    await coord._async_update_data()
    assert coord.data_complete is True


@pytest.mark.parametrize("truncated", ["sites", "tanks"])
async def test_location_coordinator_reports_truncation(
    hass: HomeAssistant, truncated: str
) -> None:
    backend = Backend(**{truncated: [{} for _ in range(2000)]})
    # Keyless rows need no further reads; tanks are hidden for the same reason.
    backend.answers["ha-publish/enabled-keys/tank"] = (200, {"entity_keys": []})
    coord = KamerplanterLocationCoordinator(hass, _entry(), _api(backend))
    await coord._async_setup()
    await coord._async_update_data()
    assert coord.data_complete is False


async def test_unread_tanks_are_incomplete_and_read_again(hass: HomeAssistant) -> None:
    """A failed tank read at startup is not "no tanks"."""
    backend = Backend(tanks=[{"key": "t1"}])
    backend.answers["tanks"] = (404, None)
    coord = KamerplanterLocationCoordinator(hass, _entry(), _api(backend))

    await coord._async_setup()
    assert await coord._async_update_data() == []
    assert coord.data_complete is False

    del backend.answers["tanks"]
    [holder] = await coord._async_update_data()
    assert [t["key"] for t in holder["_tanks"]] == ["t1"]
    assert coord.data_complete is True


async def test_plants_are_assigned_to_their_own_location(hass: HomeAssistant) -> None:
    """With or without a slot, from the one plant list read per update."""
    slot = {"slot_id": "A-1", "location_key": "a"}
    backend = Backend(
        sites=[{"key": "s"}],
        plant_instances=[
            {"key": "slotted", "location_key": "a", "slot_key": "1", "slot": slot},
            {"key": "slotless", "location_key": "a", "slot_key": None, "slot": None},
            {"key": "old", "location_key": None, "slot_key": "1", "slot": slot},
            {"key": "gone", "location_key": "a", "removed_on": "2026-01-01"},
            {"key": "b1", "location_key": "b"},
            {"key": "nowhere", "location_key": None, "slot": None},
        ],
    )
    beds = [{"key": "a"}, {"key": "b"}, {"key": "c"}]
    backend.answers |= {
        "sites/s/location-tree": (200, beds),
        "locations": (200, beds),
    }
    coord = KamerplanterLocationCoordinator(hass, _entry(), _api(backend))

    data = await coord._async_update_data()

    assert [[p["key"] for p in loc["_active_plants"]] for loc in data] == [
        ["slotted", "slotless", "old"],
        ["b1"],
        [],
    ]
    assert [loc["_active_plant_count"] for loc in data] == [3, 1, 0]
    assert backend.offsets("plant-instances") == [0]
    assert backend.offsets("slots") == []


# --- Watering data ---


async def test_run_schedule_is_requested_for_the_longest_window(
    hass: HomeAssistant,
) -> None:
    backend = Backend(planting_runs=[{"key": "r1", "status": "active"}])
    schedule = {"run_key": "r1", "has_schedule": False, "dates": []}
    backend.answers["planting-runs/r1/watering-schedule"] = (200, schedule)

    [run] = await KamerplanterRunCoordinator(
        hass, _entry(), _api(backend)
    )._async_update_data()

    assert run["_watering_schedule"] == schedule
    assert [p for n, p in backend.requests if n.endswith("watering-schedule")] == [
        {"days_ahead": 90}
    ]


def _confirmation(action: str, day: int) -> dict[str, Any]:
    return {"action": action, "confirmed_at": f"2026-06-{day:02}T08:00:00Z"}


@pytest.mark.parametrize(
    ("history", "last"),
    [
        ([_confirmation("confirmed", 5)], "2026-06-05"),
        (
            [
                _confirmation("snoozed", 9),
                _confirmation("skipped", 8),
                _confirmation("confirmed", 5),
            ],
            "2026-06-05",
        ),
        ([_confirmation("snoozed", 9)], None),
        ([], None),
    ],
)
async def test_last_watered_ignores_snoozed_and_skipped(
    hass: HomeAssistant, history: list[dict[str, Any]], last: str | None
) -> None:
    care = "/api/v1/care-reminders/plants/p1"
    backend = Backend(plant_instances=[{"key": "p1", "current_phase_key": "e1"}])
    backend.answers |= {
        f"{care}/profile": (
            200,
            {"watering_interval_days": 7, "watering_interval_learned": 5},
        ),
        f"{care}/history": (200, history),
    }

    [plant] = await KamerplanterPlantCoordinator(
        hass, _entry(), _api(backend)
    )._async_update_data()

    assert plant["_watering_last_date"] == last
    assert plant["_watering_interval_days"] == 5
    assert not [n for n, _ in backend.requests if "growth-phases" in n]


# --- IPM answers ---


@pytest.mark.parametrize("status", [401, 403, 404])
async def test_ipm_failed_read_is_none(status: int) -> None:
    """A 404 means "unknown plant" in the backend, not "nothing recorded"."""
    backend = Backend()
    backend.refuse = (status, ROLE_DENIED)
    api = _api(backend)
    assert await api.async_get_pest_inspections("p") is None
    assert await api.async_get_karenz("p") is None
    assert await api.async_get_harvest_safety("p") is None


async def test_ipm_answers_are_passed_through() -> None:
    backend = Backend()
    safe = {"can_harvest": True, "blocking_treatments": []}
    backend.answers = {
        "ipm/plants/p/inspections": (200, []),
        "ipm/plants/p/karenz": (200, None),  # not JSON: no answer
        "ipm/plants/p/harvest-safety": (200, safe),
    }
    api = _api(backend)
    assert await api.async_get_pest_inspections("p") == []
    assert await api.async_get_karenz("p") is None
    assert await api.async_get_harvest_safety("p") == safe


# --- 401 and 403 ---


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        ((401, None), KamerplanterAuthError),
        ((403, TENANT_DENIED), KamerplanterTenantAccessError),
        ((403, ROLE_DENIED), KamerplanterPermissionError),
        ((403, None), KamerplanterPermissionError),
    ],
)
async def test_error_mapping(answer: Answer, error: type[Exception]) -> None:
    backend = Backend()
    backend.refuse = answer
    with pytest.raises(error) as err:
        await _api(backend).async_check_tenant_access()
    assert type(err.value) is error


@pytest.mark.parametrize("cls", COORDINATORS)
async def test_coordinator_401_starts_reauth(hass: HomeAssistant, cls: type) -> None:
    backend = Backend()
    backend.refuse = (401, None)
    with pytest.raises(ConfigEntryAuthFailed):
        await cls(hass, _entry(), _api(backend))._async_update_data()


@pytest.mark.parametrize("cls", COORDINATORS)
async def test_coordinator_tenant_403_raises_and_clears_issue(
    hass: HomeAssistant, cls: type
) -> None:
    """No reauth; a repair issue names the tenant until access works again."""
    backend = Backend()
    backend.refuse = (403, TENANT_DENIED)
    entry = _entry()
    coord = cls(hass, entry, _api(backend))

    with pytest.raises(UpdateFailed, match="No access to Kamerplanter tenant 'garden'"):
        await coord._async_update_data()

    issue_id = f"tenant_access_denied_{entry.entry_id}"
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    assert issue.translation_placeholders == {"tenant": "garden"}

    backend.refuse = None
    await coord._async_update_data()
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None


async def test_role_403_raises_no_issue(hass: HomeAssistant) -> None:
    backend = Backend()
    backend.refuse = (403, ROLE_DENIED)
    with pytest.raises(UpdateFailed, match="Requires at least grower role"):
        await KamerplanterRunCoordinator(
            hass, _entry(), _api(backend)
        )._async_update_data()
    assert not ir.async_get(hass).issues


async def test_403_in_best_effort_reads_is_not_fatal(hass: HomeAssistant) -> None:
    """Fertilizer names and enrichment are optional, whatever refuses them."""
    backend = Backend(planting_runs=[{"key": "r1", "status": "active"}])
    denied = (403, ROLE_DENIED)
    backend.answers = {
        "fertilizers": denied,
        "planting-runs/r1/nutrient-plan": denied,
        "planting-runs/r1/phase-timeline": denied,
        "planting-runs/r1/watering-schedule": denied,
    }
    coord = KamerplanterRunCoordinator(hass, _entry(), _api(backend))

    await coord._async_setup()
    [run] = await coord._async_update_data()

    assert run["key"] == "r1"
    assert run["_watering_schedule"] is None


@pytest.mark.parametrize(
    ("answer", "reauth"), [((401, None), True), ((403, TENANT_DENIED), False)]
)
async def test_entry_setup(hass: HomeAssistant, answer: Answer, reauth: bool) -> None:
    """At startup a 401 asks for a new key; a tenant 403 retries and explains."""
    backend = Backend()
    backend.refuse = answer
    entry = _entry()
    entry.add_to_hass(hass)

    with (
        patch(
            "custom_components.kamerplanter.async_get_clientsession",
            return_value=backend,
        ),
        patch("homeassistant.setup.async_process_deps_reqs"),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is (
        ConfigEntryState.SETUP_ERROR if reauth else ConfigEntryState.SETUP_RETRY
    )
    assert bool(list(entry.async_get_active_flows(hass, {"reauth"}))) is reauth
    issue_id = f"tenant_access_denied_{entry.entry_id}"
    issues = ir.async_get(hass)
    assert bool(issues.async_get_issue(DOMAIN, issue_id)) is not reauth

    await async_remove_entry(hass, entry)
    assert issues.async_get_issue(DOMAIN, issue_id) is None
