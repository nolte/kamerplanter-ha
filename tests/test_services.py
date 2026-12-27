"""Tests for the Kamerplanter services."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
import voluptuous as vol
import yaml
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.kamerplanter import (
    KamerplanterRuntimeData,
    _async_register_services,
)
from custom_components.kamerplanter.api import (
    KamerplanterApi,
    KamerplanterPhotoRequiredError,
)
from custom_components.kamerplanter.const import (
    DOMAIN,
    SERVICE_COMPLETE_TASK,
    SERVICE_CONFIRM_CARE,
    SERVICE_FILL_TANK,
    SERVICE_SKIP_TASK,
    SERVICE_START_TASK,
    SERVICE_WATER_CHANNEL,
)


def _mock_api() -> MagicMock:
    api = MagicMock()
    api.async_start_task = AsyncMock(return_value={"status": "in_progress"})
    api.async_complete_task = AsyncMock(return_value={"status": "completed"})
    api.async_skip_task = AsyncMock(return_value={"status": "skipped"})
    return api


def _mock_coordinator() -> MagicMock:
    coord = MagicMock()
    coord.async_request_refresh = AsyncMock()
    return coord


async def _setup_entry(hass) -> tuple[MockConfigEntry, MagicMock, MagicMock]:
    """Register services and attach a config entry with mock runtime_data."""
    entry = MockConfigEntry(domain=DOMAIN, data={})
    entry.add_to_hass(hass)
    api = _mock_api()
    coordinator = _mock_coordinator()
    entry.runtime_data = KamerplanterRuntimeData(
        api=api,
        coordinators={"tasks": coordinator, "alerts": _mock_coordinator()},
    )
    await _async_register_services(hass)
    return entry, api, coordinator


@pytest.mark.parametrize(
    ("service", "api_attr"),
    [
        (SERVICE_START_TASK, "async_start_task"),
        (SERVICE_COMPLETE_TASK, "async_complete_task"),
        (SERVICE_SKIP_TASK, "async_skip_task"),
    ],
)
async def test_task_service_registered(hass, service, api_attr) -> None:
    """Each task service is registered under the kamerplanter domain."""
    await _setup_entry(hass)
    assert hass.services.has_service(DOMAIN, service)


@pytest.mark.parametrize(
    ("service", "api_attr"),
    [
        (SERVICE_START_TASK, "async_start_task"),
        (SERVICE_COMPLETE_TASK, "async_complete_task"),
        (SERVICE_SKIP_TASK, "async_skip_task"),
    ],
)
async def test_task_service_calls_api_by_task_key(hass, service, api_attr) -> None:
    """Calling the service with a task_key triggers the matching API call."""
    _entry, api, coordinator = await _setup_entry(hass)

    await hass.services.async_call(
        DOMAIN, service, {"task_key": "task-42"}, blocking=True
    )

    getattr(api, api_attr).assert_awaited_once_with("task-42")
    coordinator.async_request_refresh.assert_awaited()


async def test_task_service_targets_by_entity_id(hass) -> None:
    """The service resolves the task_key from a targeted entity's attributes."""
    _entry, api, coordinator = await _setup_entry(hass)

    hass.states.async_set("sensor.kp_task", "1", {"task_key": "task-from-entity"})

    await hass.services.async_call(
        DOMAIN,
        SERVICE_COMPLETE_TASK,
        {"entity_id": "sensor.kp_task"},
        blocking=True,
    )

    api.async_complete_task.assert_awaited_once_with("task-from-entity")
    coordinator.async_request_refresh.assert_awaited()


async def test_task_service_without_target_is_noop(hass) -> None:
    """Without task_key or entity_id no API call is made."""
    _entry, api, coordinator = await _setup_entry(hass)

    await hass.services.async_call(DOMAIN, SERVICE_START_TASK, {}, blocking=True)

    api.async_start_task.assert_not_awaited()
    coordinator.async_request_refresh.assert_not_awaited()


async def test_task_service_raises_on_api_error(hass) -> None:
    """An API failure propagates as HomeAssistantError instead of a silent log."""
    _entry, api, coordinator = await _setup_entry(hass)
    api.async_complete_task = AsyncMock(side_effect=RuntimeError("backend down"))

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN, SERVICE_COMPLETE_TASK, {"task_key": "task-1"}, blocking=True
        )

    # The refresh must not run when the action itself failed.
    coordinator.async_request_refresh.assert_not_awaited()


@pytest.mark.parametrize("in_coordinator", [True, False])
async def test_complete_task_without_required_photo(hass, in_coordinator) -> None:
    """A missing photo raises the translated error, known upfront or not."""
    _entry, api, coordinator = await _setup_entry(hass)
    api.async_complete_task = AsyncMock(side_effect=KamerplanterPhotoRequiredError)
    if in_coordinator:
        coordinator.data = [{"key": "t", "name": "Check", "requires_photo": True}]

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN, SERVICE_COMPLETE_TASK, {"task_key": "t"}, blocking=True
        )

    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == "photo_required"
    assert err.value.translation_placeholders == {
        "task": "Check" if in_coordinator else "t"
    }
    # The backend decides: the coordinator data may predate an uploaded photo.
    api.async_complete_task.assert_awaited_once_with("t")
    coordinator.async_request_refresh.assert_not_awaited()


async def test_complete_photo_task_the_backend_accepts(hass) -> None:
    """A photo added since the last poll is not held against the task."""
    _entry, api, coordinator = await _setup_entry(hass)
    coordinator.data = [{"key": "t", "requires_photo": True}]

    await hass.services.async_call(
        DOMAIN, SERVICE_COMPLETE_TASK, {"task_key": "t"}, blocking=True
    )

    api.async_complete_task.assert_awaited_once_with("t")


# --- fill_tank / water_channel / confirm_care: the request the backend gets ---

_PREFIX = "http://host:8000/api/v1/t/garden"
_SERVICES_YAML = (
    Path(__file__).resolve().parent.parent
    / "custom_components"
    / "kamerplanter"
    / "services.yaml"
)

# Verified against the backend: ``ApplicationMethod`` and ``FillType`` in
# src/backend/app/common/enums.py. The watering-log route types its field as
# the full ``ApplicationMethod`` (api/v1/watering_logs/schemas.py).
_BACKEND_APPLICATION_METHODS = {"fertigation", "drench", "foliar", "top_dress", "any"}
_BACKEND_FILL_TYPES = {"full_change", "top_up", "adjustment"}


def _response(status: int, body: Any) -> MagicMock:
    response = MagicMock(status=status)
    response.json = AsyncMock(return_value=body)
    context = MagicMock()
    context.__aenter__ = AsyncMock(return_value=response)
    context.__aexit__ = AsyncMock(return_value=None)
    return context


def _plant(
    method_params: dict[str, Any] | None, channel_method: str | None = None
) -> dict[str, Any]:
    """Return a plant as the plant coordinator holds it.

    The plan has a second phase entry with the same channel, so reading the
    volume from the wrong entry shows up.
    """

    def _entry(key: str, params: dict[str, Any] | None) -> dict[str, Any]:
        return {
            "key": key,
            "delivery_channels": [
                {"channel_id": "other", "method_params": None},
                # The number in the label is a container size, not a volume.
                {"channel_id": "can", "label": "10L can", "method_params": params},
            ],
        }

    return {
        "key": "p1",
        "_nutrient_plan": {
            "key": "plan",
            "phase_entries": [
                _entry("past", {"method": "drench", "volume_per_feeding_liters": 9.0}),
                _entry("now", method_params),
            ],
        },
        "_current_dosages": {
            "entry_key": "now",
            "channels": [
                {"channel_id": "other", "dosages": []},
                {
                    "channel_id": "can",
                    **(
                        {"application_method": channel_method} if channel_method else {}
                    ),
                    "dosages": [{"fertilizer_key": "f1", "ml_per_liter": 2.0}],
                },
            ],
        },
    }


async def _setup_http(
    hass, *, plant: dict[str, Any] | None = None, status: int = 200, body: Any = None
) -> MagicMock:
    """Register the services on a real API client; return its request mock."""

    def _answer(method: str, url: str, **_: Any) -> MagicMock:
        if method == "GET" and url.endswith("/tanks"):
            return _response(200, [{"key": "t1", "name": "Tank", "volume_liters": 50}])
        return _response(status, body or {})

    session = MagicMock()
    session.request = MagicMock(side_effect=_answer)
    plants = _mock_coordinator()
    plants.data = [plant] if plant else []
    locations = _mock_coordinator()
    locations.data = []
    entry = MockConfigEntry(domain=DOMAIN, data={})
    entry.add_to_hass(hass)
    entry.runtime_data = KamerplanterRuntimeData(
        api=KamerplanterApi(
            base_url="http://host:8000", session=session, tenant_slug="garden"
        ),
        coordinators={"plants": plants, "locations": locations},
    )
    await _async_register_services(hass)
    return session.request


def _posts(request: MagicMock) -> list[tuple[str, Any, Any]]:
    """Return (url, params, json body) of every POST."""
    return [
        (call.args[1], call.kwargs.get("params"), call.kwargs.get("json"))
        for call in request.call_args_list
        if call.args[0] == "POST"
    ]


async def _call(hass, service: str, data: dict[str, Any]) -> None:
    await hass.services.async_call(DOMAIN, service, data, blocking=True)


@pytest.mark.parametrize(
    ("data", "action_id"),
    [
        ({}, "confirm"),
        ({"action": "confirmed"}, "confirm"),
        # Not one of the backend's confirming ids: the care task stays open.
        ({"action": "skipped"}, "dismiss"),
    ],
)
async def test_confirm_care_request(hass, data, action_id) -> None:
    """Each action sends the id the backend maps to it, and no body."""
    request = await _setup_http(hass)

    await _call(hass, SERVICE_CONFIRM_CARE, {"notification_key": "n1", **data})

    assert _posts(request) == [
        (f"{_PREFIX}/notifications/n1/act", {"action_id": action_id}, None)
    ]


async def test_confirm_care_unknown_action_is_rejected(hass) -> None:
    """An unknown action neither confirms nor dismisses."""
    request = await _setup_http(hass)

    with pytest.raises(vol.Invalid):
        await _call(
            hass, SERVICE_CONFIRM_CARE, {"notification_key": "n1", "action": "done"}
        )

    request.assert_not_called()


@pytest.mark.parametrize(
    ("message", "key"),
    [
        (
            "Your role 'viewer' may not confirm a care reminder in this tenant.",
            "confirm_care_forbidden",
        ),
        ("You do not have access to the requested tenant.", "confirm_care_failed"),
    ],
)
async def test_confirm_care_forbidden(hass, message, key) -> None:
    """A role that may not confirm is told so; a lost tenant is not a role issue."""
    await _setup_http(hass, status=403, body={"message": message})

    with pytest.raises(HomeAssistantError) as err:
        await _call(hass, SERVICE_CONFIRM_CARE, {"notification_key": "n1"})

    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == key


@pytest.mark.parametrize(
    ("data", "method_params", "volume"),
    [
        (
            {"volume_liters": 2.5},
            {"method": "drench", "volume_per_feeding_liters": 1.5},
            2.5,
        ),
        ({"volume_liters": 2.5}, None, 2.5),
        ({}, {"method": "drench", "volume_per_feeding_liters": 1.5}, 1.5),
        ({}, {"method": "foliar", "volume_per_spray_liters": 0.5}, 0.5),
    ],
)
async def test_water_channel_request(hass, data, method_params, volume) -> None:
    """The explicit volume wins; otherwise the current plan entry supplies it."""
    request = await _setup_http(hass, plant=_plant(method_params))

    await _call(
        hass, SERVICE_WATER_CHANNEL, {"plant_key": "p1", "channel_id": "can", **data}
    )

    assert _posts(request) == [
        (
            f"{_PREFIX}/watering-logs",
            None,
            {
                "application_method": "drench",
                "volume_liters": volume,
                "plant_keys": ["p1"],
                "channel_id": "can",
                "fertilizers_used": [{"fertilizer_key": "f1", "ml_per_liter": 2.0}],
                "performed_by": "home_assistant",
            },
        )
    ]


@pytest.mark.parametrize(
    ("data", "channel_method", "sent"),
    [
        ({}, "foliar", "foliar"),
        ({}, "top_dress", "top_dress"),
        # "any" describes a channel, not one application.
        ({}, "any", "drench"),
        ({}, None, "drench"),
        ({"application_method": "fertigation"}, "foliar", "fertigation"),
    ],
)
async def test_water_channel_logs_the_channel_method(
    hass, data, channel_method, sent
) -> None:
    """Without an explicit method the channel's own one is logged."""
    request = await _setup_http(
        hass, plant=_plant({"method": "drench"}, channel_method=channel_method)
    )

    await _call(
        hass,
        SERVICE_WATER_CHANNEL,
        {"plant_key": "p1", "channel_id": "can", "volume_liters": 1, **data},
    )

    ((_, _, payload),) = _posts(request)
    assert payload["application_method"] == sent


async def test_confirm_care_of_another_account_names_the_cause(hass) -> None:
    """The backend answers 404 for a notification of another user."""
    await _setup_http(hass, status=404, body={"message": "Notification not found"})

    with pytest.raises(HomeAssistantError) as err:
        await _call(hass, SERVICE_CONFIRM_CARE, {"notification_key": "n1"})

    assert err.value.translation_key == "confirm_care_not_found"
    assert err.value.translation_placeholders == {"notification": "n1"}


@pytest.mark.parametrize(
    ("data", "key", "placeholders"),
    [
        (
            {"plant_key": "p1", "channel_id": "can"},
            "water_volume_required",
            {"plant": "p1", "channel": "can"},
        ),
        (
            {"plant_key": "p1", "channel_id": "can", "volume_liters": 0},
            "water_volume_required",
            {"plant": "p1", "channel": "can"},
        ),
        (
            {"plant_key": "gone"},
            "water_volume_required",
            {"plant": "gone", "channel": "-"},
        ),
        ({}, "water_channel_target_required", None),
        ({"plant_key": "p1", "entry_id": "gone"}, "instance_not_resolved", None),
    ],
)
async def test_water_channel_error(hass, data, key, placeholders) -> None:
    """A call that cannot water raises instead of returning silently."""
    request = await _setup_http(
        hass, plant=_plant({"method": "fertigation", "runs_per_day": 2})
    )

    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, SERVICE_WATER_CHANNEL, data)

    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == key
    assert err.value.translation_placeholders == placeholders
    request.assert_not_called()


@pytest.mark.parametrize(
    ("data", "sent"),
    [
        ({}, {"fill_type": "full_change"}),
        ({"fill_type": "top_up"}, {"fill_type": "top_up"}),
        (
            {"fill_type": "adjustment", "target_ec_ms": 1.4},
            {"fill_type": "adjustment", "target_ec_ms": 1.4},
        ),
        # 0 is a target like any other.
        (
            {"fill_type": "adjustment", "target_ec_ms": 0},
            {"fill_type": "adjustment", "target_ec_ms": 0},
        ),
        (
            {"fill_type": "adjustment", "target_ph": 6.0},
            {"fill_type": "adjustment", "target_ph": 6.0},
        ),
        (
            {"fill_type": "adjustment", "target_ec_ms": 1.4, "target_ph": 6.0},
            {"fill_type": "adjustment", "target_ec_ms": 1.4, "target_ph": 6.0},
        ),
        # An empty template result is "not given", not a rejected value.
        (
            {"fill_type": "top_up", "target_ec_ms": None, "target_ph": None},
            {"fill_type": "top_up"},
        ),
    ],
)
async def test_fill_tank_request(hass, data, sent) -> None:
    """The fill type and the given targets reach the backend."""
    request = await _setup_http(hass)

    await _call(hass, SERVICE_FILL_TANK, {"tank_key": "t1", **data})

    assert _posts(request) == [
        (
            f"{_PREFIX}/tanks/t1/fills",
            None,
            {
                "volume_liters": 50,
                "fertilizers_used": [],
                "performed_by": "home_assistant",
                **sent,
            },
        )
    ]


async def test_fill_tank_adjustment_without_target(hass) -> None:
    """The backend answers this with HTTP 500, so it must not be asked."""
    request = await _setup_http(hass)

    with pytest.raises(ServiceValidationError) as err:
        await _call(
            hass,
            SERVICE_FILL_TANK,
            {"tank_key": "t1", "fill_type": "adjustment", "target_ph": None},
        )

    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == "adjustment_target_required"
    assert err.value.translation_placeholders is None
    request.assert_not_called()


@pytest.mark.parametrize(
    "data",
    [
        {"fill_type": "drain"},
        {"fill_type": "adjustment", "target_ph": 15},
        {"fill_type": "adjustment", "target_ec_ms": -1},
    ],
)
async def test_fill_tank_invalid_value_is_rejected(hass, data) -> None:
    """Values outside the backend contract never cause a request."""
    request = await _setup_http(hass)

    with pytest.raises(vol.Invalid):
        await _call(hass, SERVICE_FILL_TANK, {"tank_key": "t1", **data})

    request.assert_not_called()


@pytest.mark.parametrize(
    ("service", "data", "key", "placeholder"),
    [
        (SERVICE_FILL_TANK, {"tank_key": "t1"}, "fill_tank_failed", ("tank", "t1")),
        (
            SERVICE_WATER_CHANNEL,
            {"plant_key": "p1", "volume_liters": 1},
            "water_channel_failed",
            ("plant", "p1"),
        ),
        (
            SERVICE_CONFIRM_CARE,
            {"notification_key": "n1"},
            "confirm_care_failed",
            ("notification", "n1"),
        ),
    ],
)
async def test_backend_rejection_is_reported(
    hass, service, data, key, placeholder
) -> None:
    """The backend's reason ends up in the translated error."""
    await _setup_http(hass, status=422, body={"message": "bad input"})

    with pytest.raises(HomeAssistantError) as err:
        await _call(hass, service, data)

    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == key
    placeholders = err.value.translation_placeholders
    assert placeholders[placeholder[0]] == placeholder[1]
    assert "bad input" in placeholders["error"]


@pytest.mark.parametrize(
    ("service", "field", "backend_values"),
    [
        (SERVICE_WATER_CHANNEL, "application_method", _BACKEND_APPLICATION_METHODS),
        (SERVICE_FILL_TANK, "fill_type", _BACKEND_FILL_TYPES),
    ],
)
def test_offered_options_match_backend(service, field, backend_values) -> None:
    """The UI offers exactly the values the backend accepts."""
    select = yaml.safe_load(_SERVICES_YAML.read_text())[service]["fields"][field][
        "selector"
    ]["select"]
    assert {option["value"] for option in select["options"]} == backend_values
