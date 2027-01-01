"""Unit tests for the KamerplanterApi HTTP client."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import ClientTimeout

from custom_components.kamerplanter.api import (
    DEFAULT_REQUEST_TIMEOUT,
    KamerplanterApi,
    KamerplanterConnectionError,
    KamerplanterPhotoRequiredError,
    KamerplanterValidationError,
)


def _make_session() -> MagicMock:
    """Build an aiohttp.ClientSession mock that records the requested URL."""
    session = MagicMock()
    response = MagicMock()
    response.status = 200
    response.json = AsyncMock(return_value={})
    response.raise_for_status = MagicMock()
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=response)
    cm.__aexit__ = AsyncMock(return_value=None)
    session.request = MagicMock(return_value=cm)
    return session


def test_api_path_default() -> None:
    """Default api_path is /api with no trailing slash."""
    api = KamerplanterApi(base_url="http://host:8000", session=MagicMock())

    assert api.api_path == "/api"
    assert api._tenant_prefix == "/api/v1"


def test_api_path_custom_normalised() -> None:
    """Leading slash is enforced, trailing slash stripped."""
    api = KamerplanterApi(
        base_url="http://host:8000",
        session=MagicMock(),
        api_path="kamerplanter/api/",
    )

    assert api.api_path == "/kamerplanter/api"
    assert api._tenant_prefix == "/kamerplanter/api/v1"


def test_api_path_with_tenant_prefix() -> None:
    """Tenant prefix nests under the configured api_path."""
    api = KamerplanterApi(
        base_url="http://host:8000",
        session=MagicMock(),
        tenant_slug="garden",
        api_path="/proxy/api",
    )

    assert api._tenant_prefix == "/proxy/api/v1/t/garden"


def test_api_path_traversal_falls_back_to_default(caplog) -> None:
    """A `..` segment never reaches the wire — fallback to DEFAULT_API_PATH."""
    api = KamerplanterApi(
        base_url="http://host:8000",
        session=MagicMock(),
        api_path="/api/../admin",
    )

    assert api.api_path == "/api"
    assert any("Rejecting api_path" in rec.message for rec in caplog.records)


def test_api_path_query_string_falls_back_to_default(caplog) -> None:
    """Query-string injection in api_path is rejected at construction time."""
    api = KamerplanterApi(
        base_url="http://host:8000",
        session=MagicMock(),
        api_path="/api?inject=1",
    )

    assert api.api_path == "/api"


def test_api_path_double_slash_falls_back_to_default(caplog) -> None:
    """A protocol-relative leading `//host` is rejected."""
    api = KamerplanterApi(
        base_url="http://host:8000",
        session=MagicMock(),
        api_path="//evil.example.com/api",
    )

    assert api.api_path == "/api"


@pytest.mark.asyncio
async def test_health_url_uses_custom_api_path() -> None:
    """async_get_health hits {api_path}/health, not the hardcoded /api/health."""
    session = _make_session()
    api = KamerplanterApi(
        base_url="http://host:8000/",
        session=session,
        api_path="/kamerplanter/api",
    )

    await api.async_get_health()

    method, url = session.request.call_args.args[:2]
    assert method == "GET"
    assert url == "http://host:8000/kamerplanter/api/health"


@pytest.mark.asyncio
async def test_tenants_url_uses_custom_api_path() -> None:
    """async_get_tenants hits {api_path}/v1/tenants (no trailing slash: the
    backend answers the slashed form with a 307 the client does not follow)."""
    session = _make_session()
    api = KamerplanterApi(
        base_url="http://host:8000",
        session=session,
        api_path="/proxy/api",
    )

    await api.async_get_tenants()

    _, url = session.request.call_args.args[:2]
    assert url == "http://host:8000/proxy/api/v1/tenants"


@pytest.mark.asyncio
async def test_site_weather_forecast_hits_endpoint() -> None:
    """async_get_site_weather_forecast GETs {tenant}/sites/{key}/weather-forecast."""
    session = _make_session()
    api = KamerplanterApi(
        base_url="http://host:8000",
        session=session,
        tenant_slug="garden",
    )

    await api.async_get_site_weather_forecast("site-1")

    method, url = session.request.call_args.args[:2]
    assert method == "GET"
    assert url == "http://host:8000/api/v1/t/garden/sites/site-1/weather-forecast"


@pytest.mark.asyncio
async def test_start_task_hits_start_endpoint() -> None:
    """async_start_task POSTs to {tenant}/tasks/{key}/start."""
    session = _make_session()
    api = KamerplanterApi(
        base_url="http://host:8000",
        session=session,
        tenant_slug="garden",
    )

    await api.async_start_task("task-1")

    method, url = session.request.call_args.args[:2]
    assert method == "POST"
    assert url == "http://host:8000/api/v1/t/garden/tasks/task-1/start"


@pytest.mark.asyncio
async def test_complete_task_hits_complete_endpoint() -> None:
    """async_complete_task POSTs to {tenant}/tasks/{key}/complete."""
    session = _make_session()
    api = KamerplanterApi(
        base_url="http://host:8000",
        session=session,
        tenant_slug="garden",
    )

    await api.async_complete_task("task-1")

    method, url = session.request.call_args.args[:2]
    assert method == "POST"
    assert url == "http://host:8000/api/v1/t/garden/tasks/task-1/complete"


@pytest.mark.asyncio
async def test_skip_task_hits_skip_endpoint() -> None:
    """async_skip_task POSTs to {tenant}/tasks/{key}/skip."""
    session = _make_session()
    api = KamerplanterApi(
        base_url="http://host:8000",
        session=session,
        tenant_slug="garden",
    )

    await api.async_skip_task("task-1")

    method, url = session.request.call_args.args[:2]
    assert method == "POST"
    assert url == "http://host:8000/api/v1/t/garden/tasks/task-1/skip"


def _make_session_with_status(status: int, *, json_side_effect=None) -> MagicMock:
    """Build a session mock whose response carries a specific status code."""
    session = MagicMock()
    response = MagicMock()
    response.status = status
    response.raise_for_status = MagicMock()
    if json_side_effect is not None:
        response.json = AsyncMock(side_effect=json_side_effect)
    else:
        response.json = AsyncMock(return_value={"ok": True})
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=response)
    cm.__aexit__ = AsyncMock(return_value=None)
    session.request = MagicMock(return_value=cm)
    return session


@pytest.mark.asyncio
async def test_request_tolerates_204_no_content() -> None:
    """A 204 response (task actions) returns None instead of failing on json()."""
    session = _make_session_with_status(
        204, json_side_effect=AssertionError("json() must not be called on 204")
    )
    api = KamerplanterApi(
        base_url="http://host:8000", session=session, tenant_slug="garden"
    )

    result = await api.async_complete_task("task-1")

    assert result is None


@pytest.mark.asyncio
async def test_request_tolerates_non_json_body() -> None:
    """A 200 with an empty/non-JSON body decodes to None, not a connection error."""
    session = _make_session_with_status(200, json_side_effect=ValueError("no json"))
    api = KamerplanterApi(
        base_url="http://host:8000", session=session, tenant_slug="garden"
    )

    result = await api.async_start_task("task-1")

    assert result is None


@pytest.mark.asyncio
async def test_request_disables_redirects_by_default() -> None:
    """Bearer-token leaks via cross-host redirects are blocked at the client level."""
    session = _make_session()
    api = KamerplanterApi(base_url="http://host:8000", session=session)

    await api.async_get_health()

    kwargs = session.request.call_args.kwargs
    assert kwargs["allow_redirects"] is False


@pytest.mark.asyncio
async def test_request_applies_default_timeout() -> None:
    """Direct API callers (service handlers) get a per-request timeout."""
    session = _make_session()
    api = KamerplanterApi(base_url="http://host:8000", session=session)

    await api.async_get_health()

    kwargs = session.request.call_args.kwargs
    assert kwargs["timeout"] is DEFAULT_REQUEST_TIMEOUT


@pytest.mark.asyncio
async def test_request_respects_caller_overrides() -> None:
    """Explicit timeout / allow_redirects from callers are not clobbered."""
    session = _make_session()
    api = KamerplanterApi(base_url="http://host:8000", session=session)
    custom_timeout = ClientTimeout(total=5)

    await api._request(
        "GET", "/api/health", allow_redirects=True, timeout=custom_timeout
    )

    kwargs = session.request.call_args.kwargs
    assert kwargs["allow_redirects"] is True
    assert kwargs["timeout"] is custom_timeout


@pytest.mark.asyncio
async def test_request_sends_active_tenant_header() -> None:
    """The tenant slug travels as X-Active-Tenant so global plant routes resolve."""
    session = _make_session()
    api = KamerplanterApi(
        base_url="http://host:8000", session=session, tenant_slug="t1"
    )

    await api.async_get_plant_phase_history("p1")

    assert session.request.call_args.kwargs["headers"]["X-Active-Tenant"] == "t1"


@pytest.mark.asyncio
async def test_request_omits_active_tenant_header_without_tenant() -> None:
    """Without a tenant slug no X-Active-Tenant header is sent."""
    session = _make_session()
    api = KamerplanterApi(base_url="http://host:8000", session=session)

    await api.async_get_health()

    assert "X-Active-Tenant" not in session.request.call_args.kwargs["headers"]


def _task_session(
    pending: list | None = None, in_progress: list | None = None
) -> MagicMock:
    """Session whose ``/tasks`` route pages through one list per status."""
    by_status = {"pending": pending or [], "in_progress": in_progress or []}
    session = _make_session()
    respond = session.request.return_value.__aenter__.return_value

    async def _json(**_: Any) -> list:
        params = session.request.call_args.kwargs["params"]
        start = params["offset"]
        return by_status[params["status"]][start : start + params["limit"]]

    respond.json = _json
    return session


def _task_api(session: MagicMock) -> KamerplanterApi:
    return KamerplanterApi(
        base_url="http://host:8000", session=session, tenant_slug="t1"
    )


def _reads(session: MagicMock) -> list[tuple[str, int]]:
    params = [c.kwargs["params"] for c in session.request.call_args_list]
    return [(p["status"], p["offset"]) for p in params]


@pytest.mark.asyncio
async def test_open_tasks_drop_suggested_tasks() -> None:
    """Suggested tasks are proposals, not open work, and are filtered out."""
    session = _task_session(
        [{"key": "a", "suggested": False}, {"key": "b", "suggested": True}],
        [{"key": "c"}],
    )

    tasks = await _task_api(session).async_get_open_tasks()

    assert [t["key"] for t in tasks] == ["a", "c"]


@pytest.mark.asyncio
async def test_open_tasks_read_one_status_per_call() -> None:
    """Pending is read first, so a task started in between is never missed."""
    session = _task_session()

    assert await _task_api(session).async_get_open_tasks() == []

    assert _reads(session) == [("pending", 0), ("in_progress", 0)]


@pytest.mark.asyncio
async def test_open_tasks_dedupe_task_started_between_reads() -> None:
    """A key in both reads appears once, with the status of the later read."""
    session = _task_session(
        [{"key": "a", "status": "pending"}, {"key": "b", "status": "pending"}],
        [{"key": "a", "status": "in_progress"}],
    )

    tasks = await _task_api(session).async_get_open_tasks()

    assert {t["key"]: t["status"] for t in tasks} == {
        "a": "in_progress",
        "b": "pending",
    }
    assert len(tasks) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["pending", "in_progress"])
async def test_open_tasks_read_every_page_before_filtering(status: str) -> None:
    """A full page triggers the next read; suggestions are filtered afterwards."""
    listed = [{"key": f"s{i}", "suggested": True} for i in range(200)]
    session = _task_session(**{status: [*listed, {"key": "real"}]})

    tasks = await _task_api(session).async_get_open_tasks()

    assert [t["key"] for t in tasks] == ["real"]
    assert [r for r in _reads(session) if r[0] == status] == [
        (status, 0),
        (status, 200),
    ]
    assert session.request.call_args.kwargs["params"]["limit"] == 200


@pytest.mark.asyncio
async def test_open_tasks_deduplicate_across_pages() -> None:
    """A task that shifted onto the next page between reads appears once."""
    first = [{"key": f"k{i}"} for i in range(200)]
    session = _task_session([*first, {"key": "k199"}, {"key": "new"}])

    tasks = await _task_api(session).async_get_open_tasks()

    assert len(tasks) == 201
    assert tasks[-1]["key"] == "new"


@pytest.mark.asyncio
async def test_open_tasks_reject_non_list_response() -> None:
    """A non-list body is an error, not an empty task list."""
    with pytest.raises(KamerplanterConnectionError):
        await _task_api(_make_session()).async_get_open_tasks()


@pytest.mark.asyncio
async def test_open_tasks_bound_each_page_read() -> None:
    """Every page read carries its own 10 s budget."""
    session = _task_session()

    await _task_api(session).async_get_open_tasks()

    assert [c.kwargs["timeout"] for c in session.request.call_args_list] == [
        ClientTimeout(total=10)
    ] * 2


@pytest.mark.asyncio
async def test_open_tasks_warn_when_truncated(caplog) -> None:
    """Hitting the page bound with a full last page is logged, not silent."""
    session = _task_session([{"key": f"k{i}"} for i in range(2000)])

    with caplog.at_level("WARNING"):
        await _task_api(session).async_get_open_tasks()

    assert len([r for r in _reads(session) if r[0] == "pending"]) == 10
    assert "2000 pending tasks" in caplog.text
    assert "truncated" in caplog.text


def _rejecting_session(body: Any) -> MagicMock:
    session = _make_session()
    response = session.request.return_value.__aenter__.return_value
    response.status = 422
    response.json = AsyncMock(
        side_effect=body if isinstance(body, Exception) else None, return_value=body
    )
    return session


@pytest.mark.asyncio
async def test_complete_task_maps_missing_photo() -> None:
    """The backend's photo rejection is told apart from other 422 answers."""
    session = _rejecting_session(
        {
            "error_code": "VALIDATION_ERROR",
            "message": "This task requires at least one photo before completion.",
        }
    )

    with pytest.raises(KamerplanterPhotoRequiredError):
        await _task_api(session).async_complete_task("t")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "text"),
    [
        ({"message": "Cannot complete task in status 'dormant'."}, "dormant"),
        (["unexpected"], "422"),
        (ValueError("not json"), "422"),
    ],
)
async def test_complete_task_keeps_other_rejections(body: Any, text: str) -> None:
    """Any other 422 stays a connection-class error and names the reason."""
    with pytest.raises(KamerplanterConnectionError, match=text) as err:
        await _task_api(_rejecting_session(body)).async_complete_task("t")

    assert not isinstance(err.value, KamerplanterPhotoRequiredError)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("details", "expected"),
    [
        ([{"code": "a", "field": "f"}, "junk"], [{"code": "a", "field": "f"}]),
        # No due date: nothing to name, so it stays a general rejection.
        ([{"code": "reminder_not_due"}], [{"code": "reminder_not_due"}]),
        ("junk", []),
        (None, []),
    ],
)
async def test_rejection_exposes_structured_details(
    details: Any, expected: list[dict[str, Any]]
) -> None:
    """Callers can read the error codes without parsing the message."""
    session = _rejecting_session({"message": "m", "details": details})

    with pytest.raises(KamerplanterValidationError) as err:
        await _task_api(session).async_confirm_care_reminder("n")

    assert type(err.value) is KamerplanterValidationError
    assert err.value.details == expected
