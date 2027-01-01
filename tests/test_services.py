"""Tests for the Kamerplanter services."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
import voluptuous as vol
import yaml
from aiohttp import ClientConnectionError, ClientResponseError
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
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
    CARE_REMINDER_TYPES,
    DOMAIN,
    SERVICE_ACCEPT_TASK_SUGGESTION,
    SERVICE_COMPLETE_TASK,
    SERVICE_CONFIRM_CARE,
    SERVICE_DISMISS_TASK_SUGGESTION,
    SERVICE_FILL_TANK,
    SERVICE_REOPEN_TASK,
    SERVICE_SKIP_TASK,
    SERVICE_SNOOZE_CARE,
    SERVICE_START_TASK,
    SERVICE_WATER_CHANNEL,
)
from custom_components.kamerplanter.entity import plant_device_info, run_device_info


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
        coordinators={"tasks": coordinator, "plants": _mock_coordinator()},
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


@pytest.mark.parametrize("unread", [True, False])
async def test_fill_tank_needs_known_dosages(hass, unread) -> None:
    """Unread dosages are not "no fertilizer"; a plan without an entry is."""
    request = await _setup_http(hass)
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    run = {"key": "r1", "_current_phase_entries": []}
    if unread:
        run["_phase_entry_unread"] = True
    # The tank of _setup_http names no location.
    entry.runtime_data.coordinators["locations"].data = [
        {"key": None, "_key": None, "_primary_run": run}
    ]

    if not unread:
        await _call(hass, SERVICE_FILL_TANK, {"tank_key": "t1"})
        assert _posts(request)[0][2]["fertilizers_used"] == []
        return
    with pytest.raises(HomeAssistantError) as err:
        await _call(hass, SERVICE_FILL_TANK, {"tank_key": "t1"})
    assert err.value.translation_key == "fill_tank_dosages_unread"
    assert err.value.translation_placeholders == {"tank": "t1"}
    assert _posts(request) == []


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


# --- confirm_care / snooze_care: by notification or by plant ---

_CARE_ROUTE = "http://host:8000/api/v1/care-reminders/plants/p_1"

# ``ReminderType`` in the backend's src/backend/app/common/enums.py.
_BACKEND_REMINDER_TYPES = {
    "watering",
    "fertilizing",
    "repotting",
    "pest_check",
    "location_check",
    "humidity_check",
    "deadheading",
    "tuber_dig",
    "storage_check",
    "spring_uncover",
    "winter_protection",
    "dormancy_health_check",
    "quarter_climate_check",
}


def _register_devices(hass) -> dict[str, dict[str, str]]:
    """Register a plant and a run; return the service target for each way."""
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    devices = dr.async_get(hass)
    plant = devices.async_get_or_create(
        config_entry_id=entry.entry_id,
        **_info(plant_device_info(entry, {"key": "p_1"})),
    )
    run = devices.async_get_or_create(
        config_entry_id=entry.entry_id, **_info(run_device_info(entry, {"key": "r1"}))
    )
    entity = er.async_get(hass).async_get_or_create(
        "sensor", DOMAIN, "phase", config_entry=entry, device_id=plant.id
    )
    return {
        "device": {"device_id": plant.id},
        "entity": {"entity_id": entity.entity_id},
        "run": {"device_id": run.id},
    }


def _info(info: dict[str, Any]) -> dict[str, Any]:
    """Drop the link to the hub device, which these tests do not register."""
    return {key: value for key, value in info.items() if key != "via_device"}


@pytest.mark.parametrize(
    ("task_key", "sent"),
    [
        ("t1", {"task_key": "t1"}),
        # A template turns a numeric key into a number.
        (4711, {"task_key": "4711"}),
        # The backend up to v0.6.1 sends no task key with its notifications.
        ("", {}),
        (None, {}),
    ],
)
async def test_confirm_care_passes_the_task_key(hass, task_key, sent) -> None:
    """The announced occurrence reaches the backend if it is known."""
    request = await _setup_http(hass)

    await _call(
        hass, SERVICE_CONFIRM_CARE, {"notification_key": "n1", "task_key": task_key}
    )

    assert _posts(request) == [
        (f"{_PREFIX}/notifications/n1/act", {"action_id": "confirm", **sent}, None)
    ]


async def test_confirm_care_not_due_names_the_date(hass) -> None:
    """A reminder that is not due yet is explained, not reported as a failure."""
    await _setup_http(
        hass,
        status=422,
        body={
            "message": "any text",
            "details": [
                {"field": "x", "code": "other"},
                {"code": "reminder_not_due", "due_date": "2027-01-09"},
            ],
        },
    )

    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, SERVICE_CONFIRM_CARE, {"notification_key": "n1"})

    assert err.value.translation_key == "confirm_care_not_due"
    assert err.value.translation_placeholders == {"due_date": "2027-01-09"}


@pytest.mark.parametrize("target", ["device", "entity"])
@pytest.mark.parametrize(
    "fields",
    [
        {"reminder_type": "pest_check"},
        {"reminder_type": "repotting", "notes": "new pot"},
        {
            "reminder_type": "watering",
            "notes": "dry",
            "volume_liters": 0.5,
            # 0 is a measured value like any other.
            "measured_ec": 0,
            "measured_ph": 6.1,
        },
    ],
)
async def test_confirm_care_by_plant(hass, target, fields) -> None:
    """Exactly the given fields are recorded for the targeted plant."""
    request = await _setup_http(hass)
    targets = _register_devices(hass)

    await _call(
        hass,
        SERVICE_CONFIRM_CARE,
        # Empty template results count as not given.
        {"notification_key": "", "task_key": None, **targets[target], **fields},
    )

    assert _posts(request) == [(f"{_CARE_ROUTE}/confirm", None, fields)]
    assert request.call_args.kwargs["headers"]["X-Active-Tenant"] == "garden"
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    for coordinator in entry.runtime_data.coordinators.values():
        coordinator.async_request_refresh.assert_awaited_once()


@pytest.mark.parametrize("target", ["device", "entity"])
@pytest.mark.parametrize(
    ("data", "days"), [({}, 1), ({"snooze_days": ""}, 1), ({"snooze_days": 7}, 7)]
)
async def test_snooze_care(hass, target, data, days) -> None:
    """The reminder is postponed by the given days, one by default."""
    request = await _setup_http(hass)
    targets = _register_devices(hass)

    await _call(
        hass,
        SERVICE_SNOOZE_CARE,
        {**targets[target], "reminder_type": "fertilizing", **data},
    )

    assert _posts(request) == [
        (
            f"{_CARE_ROUTE}/snooze",
            None,
            {"reminder_type": "fertilizing", "snooze_days": days},
        )
    ]


_N = {"notification_key": "n1"}


@pytest.mark.parametrize(
    ("service", "target", "data", "key"),
    [
        (SERVICE_CONFIRM_CARE, None, {}, "confirm_care_target_required"),
        (
            SERVICE_CONFIRM_CARE,
            None,
            {"notification_key": ""},
            "confirm_care_target_required",
        ),
        (
            SERVICE_CONFIRM_CARE,
            "device",
            {**_N, "reminder_type": "watering"},
            "confirm_care_target_conflict",
        ),
        (
            SERVICE_CONFIRM_CARE,
            "device",
            {"reminder_type": "watering", "entry_id": "other"},
            "care_plant_other_instance",
        ),
        (
            SERVICE_SNOOZE_CARE,
            "device",
            {"reminder_type": "watering", "entry_id": "other"},
            "care_plant_other_instance",
        ),
        (
            SERVICE_CONFIRM_CARE,
            None,
            {"entity_id": ["sensor.a", "sensor.b"], "reminder_type": "watering"},
            "care_plant_required",
        ),
        (
            SERVICE_SNOOZE_CARE,
            None,
            {"device_id": ["a", "b"], "reminder_type": "watering"},
            "care_plant_required",
        ),
        (
            SERVICE_CONFIRM_CARE,
            None,
            {**_N, "volume_liters": 1},
            "confirm_care_needs_plant",
        ),
        (
            SERVICE_CONFIRM_CARE,
            "device",
            {"reminder_type": "watering", "action": "skipped"},
            "confirm_care_dismiss_needs_notification",
        ),
        (
            SERVICE_CONFIRM_CARE,
            "device",
            {"reminder_type": "watering", "task_key": "t1"},
            "confirm_care_unknown_plant_fields",
        ),
        # The name other services use for the EC value.
        (
            SERVICE_CONFIRM_CARE,
            "device",
            {"reminder_type": "watering", "measured_ec_ms": 1},
            "confirm_care_unknown_plant_fields",
        ),
        (SERVICE_CONFIRM_CARE, "entity", {}, "confirm_care_reminder_type_required"),
        (
            SERVICE_CONFIRM_CARE,
            "entity",
            {"reminder_type": "repotting", "measured_ph": 6},
            "confirm_care_measurements_not_recorded",
        ),
        (
            SERVICE_CONFIRM_CARE,
            "run",
            {"reminder_type": "watering"},
            "care_plant_not_found",
        ),
        (
            SERVICE_CONFIRM_CARE,
            None,
            {"entity_id": "sensor.gone", "reminder_type": "watering"},
            "care_plant_not_found",
        ),
        (
            SERVICE_SNOOZE_CARE,
            None,
            {"reminder_type": "watering"},
            "care_plant_required",
        ),
        (
            SERVICE_SNOOZE_CARE,
            "device",
            {"entity_id": "sensor.x", "reminder_type": "watering"},
            "care_plant_required",
        ),
    ],
)
async def test_care_input_errors(hass, service, target, data, key) -> None:
    """Missing, contradicting and ineffective input fails before any request."""
    request = await _setup_http(hass)
    targets = _register_devices(hass)

    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, service, {**(targets[target] if target else {}), **data})

    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == key
    request.assert_not_called()


@pytest.mark.parametrize(
    ("service", "data", "text"),
    [
        (SERVICE_CONFIRM_CARE, {"reminder_type": "singing"}, "must be one of"),
        (SERVICE_CONFIRM_CARE, {"volume_liters": 0}, "must be higher than 0"),
        (SERVICE_CONFIRM_CARE, {"volume_liters": "much"}, "expected float"),
        (SERVICE_CONFIRM_CARE, {"measured_ec": -1}, "must be at least 0"),
        (SERVICE_CONFIRM_CARE, {"measured_ph": 15}, "must be at most 14"),
        (SERVICE_SNOOZE_CARE, {"reminder_type": ""}, "must be one of"),
        (SERVICE_SNOOZE_CARE, {"snooze_days": 0}, "must be at least 1"),
        (SERVICE_SNOOZE_CARE, {"snooze_days": 8}, "must be at most 7"),
        (SERVICE_SNOOZE_CARE, {"snooze_days": "soon"}, "expected int"),
    ],
)
async def test_care_values_outside_the_contract(hass, service, data, text) -> None:
    """Values the backend rejects cause no request, and the error says why."""
    request = await _setup_http(hass)
    targets = _register_devices(hass)

    with pytest.raises(vol.Invalid, match=text):
        await _call(
            hass, service, {**targets["device"], "reminder_type": "watering", **data}
        )

    request.assert_not_called()


@pytest.mark.parametrize("service", [SERVICE_CONFIRM_CARE, SERVICE_SNOOZE_CARE])
@pytest.mark.parametrize(
    ("status", "message", "key"),
    [
        (403, "Role grower required.", "confirm_care_forbidden"),
        (403, "You do not have access to the requested tenant.", "plant_care_failed"),
        (404, "Plant not found", "plant_care_failed"),
        (422, "bad input", "plant_care_failed"),
    ],
)
async def test_plant_care_backend_errors(hass, service, status, message, key) -> None:
    """A missing role is named; anything else reports the plant and the reason."""
    await _setup_http(hass, status=status, body={"message": message})
    targets = _register_devices(hass)

    with pytest.raises(HomeAssistantError) as err:
        await _call(hass, service, {**targets["device"], "reminder_type": "watering"})

    assert err.value.translation_key == key
    if key == "plant_care_failed":
        assert err.value.translation_placeholders["plant"] == "p_1"


async def test_plant_selects_the_instance(hass) -> None:
    """With several instances the plant's own one gets the request."""
    request = await _setup_http(hass)
    targets = _register_devices(hass)
    MockConfigEntry(domain=DOMAIN, data={}).add_to_hass(hass)

    await _call(
        hass,
        SERVICE_CONFIRM_CARE,
        {**targets["device"], "reminder_type": "watering"},
    )
    assert len(_posts(request)) == 1

    # A notification key does not tell the instance.
    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, SERVICE_CONFIRM_CARE, _N)
    assert err.value.translation_key == "instance_not_resolved"


@pytest.mark.parametrize("service", [SERVICE_CONFIRM_CARE, SERVICE_SNOOZE_CARE])
def test_reminder_types_match_backend(service) -> None:
    """The UI offers and the schema accepts exactly the backend's types."""
    field = yaml.safe_load(_SERVICES_YAML.read_text())[service]["fields"][
        "reminder_type"
    ]
    offered = {option["value"] for option in field["selector"]["select"]["options"]}
    assert offered == set(CARE_REMINDER_TYPES) == _BACKEND_REMINDER_TYPES


@pytest.mark.parametrize("service", [SERVICE_CONFIRM_CARE, SERVICE_SNOOZE_CARE])
@pytest.mark.parametrize("target", ["device", "entity"])
async def test_care_target_as_list_with_entry_id(hass, service, target) -> None:
    """YAML ``target:`` delivers lists; the plant's own entry_id is accepted."""
    request = await _setup_http(hass)
    targets = _register_devices(hass)
    (entry,) = hass.config_entries.async_entries(DOMAIN)

    await hass.services.async_call(
        DOMAIN,
        service,
        {"reminder_type": "watering", "entry_id": entry.entry_id},
        target={field: [value] for field, value in targets[target].items()},
        blocking=True,
    )

    ((url, _, _),) = _posts(request)
    assert url.startswith(_CARE_ROUTE)


@pytest.mark.parametrize("way", ["entity", "entity_list", "entry_id"])
async def test_notification_instance_is_selected(hass, way) -> None:
    """Next to a notification key, an entity or entry_id selects the instance."""
    request = await _setup_http(hass)
    targets = _register_devices(hass)
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    MockConfigEntry(domain=DOMAIN, data={}).add_to_hass(hass)
    entity_id = targets["entity"]["entity_id"]
    selector = {
        "entity": {"entity_id": entity_id},
        "entity_list": {"entity_id": [entity_id]},
        "entry_id": {"entry_id": entry.entry_id},
    }[way]

    await _call(hass, SERVICE_CONFIRM_CARE, {**_N, **selector})

    assert _posts(request) == [
        (f"{_PREFIX}/notifications/n1/act", {"action_id": "confirm"}, None)
    ]


@pytest.mark.parametrize(
    "extra",
    [
        {"entity_id": ""},
        {"entity_id": []},
        {"entity_id": None, "device_id": []},
        {"entity_id": ["sensor.a", "sensor.b"]},
        {"device_id": "any"},
    ],
)
async def test_notification_ignores_other_targets(hass, extra) -> None:
    """Targets that select nothing do not break a call with a key."""
    request = await _setup_http(hass)

    await _call(hass, SERVICE_CONFIRM_CARE, {**_N, **extra})

    assert len(_posts(request)) == 1


async def test_plant_target_with_foreign_identifiers(hass) -> None:
    """Identifiers of another integration may have any length."""
    request = await _setup_http(hass)
    targets = _register_devices(hass)
    devices = dr.async_get(hass)
    device_id = targets["device"]["device_id"]
    devices.async_update_device(
        device_id,
        new_identifiers={
            *devices.async_get(device_id).identifiers,
            ("other", "a", "b"),
            ("single",),
        },
    )
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    foreign = devices.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={("other", "x", "y")}
    )
    data = {"reminder_type": "watering"}

    await _call(hass, SERVICE_CONFIRM_CARE, {**targets["device"], **data})
    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, SERVICE_CONFIRM_CARE, {"device_id": foreign.id, **data})

    assert err.value.translation_key == "care_plant_not_found"
    assert len(_posts(request)) == 1


@pytest.mark.parametrize(
    "failure",
    [
        TimeoutError(),
        ClientConnectionError(),
        ClientResponseError(MagicMock(), (), status=504),
    ],
)
@pytest.mark.parametrize("way", ["confirm", "snooze", "notification"])
async def test_missing_answer_warns_before_a_retry(hass, failure, way) -> None:
    """Without an answer the care may be recorded, so nothing says it was not."""
    request = await _setup_http(hass)
    plant = {**_register_devices(hass)["device"], "reminder_type": "watering"}
    request.side_effect = failure
    service, data = {
        "confirm": (SERVICE_CONFIRM_CARE, plant),
        "snooze": (SERVICE_SNOOZE_CARE, plant),
        "notification": (SERVICE_CONFIRM_CARE, _N),
    }[way]

    with pytest.raises(HomeAssistantError) as err:
        await _call(hass, service, data)

    assert err.value.translation_key == "care_outcome_unknown"


# --- Task suggestions and reopening ---

_ACCEPT = SERVICE_ACCEPT_TASK_SUGGESTION
_DISMISS = SERVICE_DISMISS_TASK_SUGGESTION
_REOPEN = SERVICE_REOPEN_TASK


@pytest.mark.parametrize(
    ("service", "data", "route", "body"),
    [
        (_ACCEPT, {}, "accept-suggestion", None),
        (_DISMISS, {}, "dismiss-suggestion", {}),
        (_DISMISS, {"reason": ""}, "dismiss-suggestion", {}),
        (_DISMISS, {"reason": "rain"}, "dismiss-suggestion", {"reason": "rain"}),
        (_REOPEN, {}, "reopen", {"undo": False}),
        (_REOPEN, {"undo": True}, "reopen", {"undo": True}),
    ],
)
async def test_task_decision_request(hass, service, data, route, body) -> None:
    """Each service calls its route and refreshes; a numeric key is accepted."""
    request = await _setup_http(hass)
    [entry] = hass.config_entries.async_entries(DOMAIN)

    await _call(hass, service, {"task_key": 42, **data})

    assert _posts(request) == [(f"{_PREFIX}/tasks/42/{route}", None, body)]
    for coordinator in entry.runtime_data.coordinators.values():
        coordinator.async_request_refresh.assert_awaited_once()


@pytest.mark.parametrize(
    ("service", "data"),
    [
        (_ACCEPT, {}),
        (_REOPEN, {"task_key": " "}),
        (_DISMISS, {"task_key": "t", "reason": "x" * 501}),
        (_REOPEN, {"task_key": "t", "undo": "maybe"}),
    ],
)
async def test_task_decision_input_is_validated(hass, service, data) -> None:
    request = await _setup_http(hass)
    with pytest.raises(vol.Invalid):
        await _call(hass, service, data)
    request.assert_not_called()


_ROLE = {"error_code": "FORBIDDEN", "message": "Role grower required."}
_NO_TENANT = {"message": "You do not have access to the requested tenant."}


@pytest.mark.parametrize(
    ("service", "data", "status", "body", "key"),
    [
        (
            _ACCEPT,
            {},
            409,
            {"error_code": "task.not_a_suggestion"},
            "task_not_a_suggestion",
        ),
        (
            _DISMISS,
            {},
            409,
            {"error_code": "task.suggestion_closed"},
            "task_not_a_suggestion",
        ),
        (_ACCEPT, {}, 409, {"error_code": "WRITE_CONFLICT"}, "task_conflict"),
        (_ACCEPT, {}, 403, _ROLE, "task_action_forbidden"),
        (_REOPEN, {}, 403, _ROLE, "task_action_forbidden"),
        (_REOPEN, {"undo": True}, 403, _ROLE, "task_undo_forbidden"),
        (_REOPEN, {"undo": True}, 403, _NO_TENANT, "task_action_failed"),
        # An open task is refused as invalid input.
        (_REOPEN, {}, 422, {"message": "status 'pending'"}, "task_not_closed"),
        (_DISMISS, {}, 422, {"message": "bad"}, "task_action_failed"),
        (_REOPEN, {}, 404, {"message": "gone"}, "task_not_found"),
        # The web framework's answer: this backend has no such route.
        (_DISMISS, {}, 404, {"detail": "Not Found"}, "task_action_unsupported"),
        (_ACCEPT, {}, 401, {}, "task_action_failed"),
    ],
)
async def test_task_decision_errors(hass, service, data, status, body, key) -> None:
    await _setup_http(hass, status=status, body=body)

    with pytest.raises(HomeAssistantError) as err:
        await _call(hass, service, {"task_key": "t1", **data})

    assert err.value.translation_key == key
    assert err.value.translation_placeholders["task"] == "t1"


async def test_task_decision_without_an_answer(hass) -> None:
    request = await _setup_http(hass)
    request.side_effect = TimeoutError()
    with pytest.raises(HomeAssistantError) as err:
        await _call(hass, _REOPEN, {"task_key": "t1"})
    assert err.value.translation_key == "task_outcome_unknown"


async def test_task_decision_selects_the_instance(hass) -> None:
    """Two instances may hold the same key, so the call must name one."""
    request = await _setup_http(hass)
    [entry] = hass.config_entries.async_entries(DOMAIN)
    MockConfigEntry(domain=DOMAIN, data={}).add_to_hass(hass)

    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, _ACCEPT, {"task_key": "t1"})
    assert err.value.translation_key == "instance_not_resolved"
    request.assert_not_called()

    await _call(hass, _ACCEPT, {"task_key": "t1", "entry_id": entry.entry_id})
    assert len(_posts(request)) == 1
