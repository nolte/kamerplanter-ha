"""Water balance of sites and runs, from HTTP answer to entity state."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.kamerplanter.const import DOMAIN

from .test_backend_contract import UNKNOWN_ROUTE, Backend, _entry

FAILED = (500, {})
ROUTE = "sites/s1/water-balance"
TODAY = "2026-07-06"
DEMAND = "r1_net_demand_mm"
VOLUME = "r1_recommended_volume_liters"
RAIN = "site_s1_rain_yesterday"


def _day(
    date: str, demand: float | None, *, lookahead: bool = False, **values: Any
) -> dict[str, Any]:
    return {
        "demand_date": date,
        "is_lookahead": lookahead,
        "et0_mm": 4.8,
        "etc_mm": 5.0,
        "store_start_mm": 28.8,
        "store_end_mm": 28.0,
        "net_demand_mm": demand,
        "recommended_volume_liters": None if demand is None else demand * 2,
        **values,
    }


def _run(key: str, *days: dict[str, Any], **values: Any) -> dict[str, Any]:
    return {
        "run_key": key,
        "run_name": "Tomatoes",
        "run_status": "active",
        "location_key": "l1",
        "balance_tier": "soil_texture",
        "fallback_reason": None,
        "capacity_mm": 40.0,
        "days": list(days),
        **values,
    }


def _balance(
    *runs: dict[str, Any], rain: float | None = 3.4, today: str = TODAY
) -> tuple[int, dict[str, Any]]:
    """Return the backend's answer; without runs the computation has not run."""
    return 200, {
        "site_key": "s1",
        "timezone": "Europe/Berlin",
        "today": today,
        "runs": list(runs),
        "previous_day": {
            "day": "2026-07-05",
            "measured_mm": rain,
            "measured_source": None if rain is None else "ha_weather",
            "forecast_mm": 20.0,
            "forecast_source": "open-meteo",
            "forecast_fetched_at": "2026-07-05T18:00:04Z",
        },
    }


def _backend(answer: Any, *run_keys: str, **site: Any) -> Backend:
    backend = Backend(
        sites=[
            {
                "key": "s1",
                "name": "Garden",
                "type": "outdoor",
                "gps_coordinates": [52.5, 13.4],
                **site,
            }
        ],
        planting_runs=[
            {"key": key, "name": f"Run {key}", "status": "active"}
            for key in run_keys or ("r1",)
        ],
    )
    backend.answers |= {
        "sites/s1/location-tree": (200, []),
        "locations": (200, []),
        ROUTE: answer,
    }
    return backend


async def _setup(
    hass: HomeAssistant, backend: Backend, entry: MockConfigEntry | None = None
) -> MockConfigEntry:
    entry = entry or _entry()
    if not hass.config_entries.async_get_entry(entry.entry_id):
        entry.add_to_hass(hass)
    hass.http = MagicMock(async_register_static_paths=AsyncMock())
    with (
        patch(
            "custom_components.kamerplanter.async_get_clientsession",
            return_value=backend,
        ),
        patch("homeassistant.setup.async_process_deps_reqs"),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


def _state(hass: HomeAssistant, entry: MockConfigEntry, suffix: str) -> State | None:
    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{entry.entry_id}_kp_{suffix}"
    )
    return hass.states.get(entity_id) if entity_id else None


async def _poll(hass: HomeAssistant, entry: MockConfigEntry, *names: str) -> None:
    for name in names or ("weather",):
        await entry.runtime_data.coordinators[name].async_refresh()
    await hass.async_block_till_done()


async def test_states_right_after_setup(hass: HomeAssistant, caplog: Any) -> None:
    run = _run(
        "r1",
        # Not in order, to prove that the date decides.
        _day("2026-07-08", 0.0, lookahead=True),
        _day(TODAY, 20.0),
        _day("2026-07-07", 4.5, lookahead=True),
    )
    backend = _backend(_balance(run))
    entry = await _setup(hass, backend)

    demand = _state(hass, entry, DEMAND)
    assert float(demand.state) == 20.0
    assert demand.attributes["unit_of_measurement"] == "mm"
    assert demand.attributes["state_class"] == "measurement"
    assert demand.attributes["date"] == TODAY
    assert demand.attributes["capacity_mm"] == 40.0
    assert demand.attributes["store_end_mm"] == 28.0
    assert demand.attributes["lookahead"] == [
        {"date": "2026-07-07", "net_demand_mm": 4.5},
        {"date": "2026-07-08", "net_demand_mm": 0.0},
    ]
    volume = _state(hass, entry, VOLUME)
    assert float(volume.state) == 40.0
    assert volume.attributes["unit_of_measurement"] == "L"
    assert volume.attributes["device_class"] == "volume"
    assert "state_class" not in volume.attributes
    assert volume.attributes["lookahead"][0]["recommended_volume_liters"] == 9.0
    rain = _state(hass, entry, RAIN)
    assert float(rain.state) == 3.4
    assert rain.attributes["device_class"] == "precipitation"
    assert rain.attributes["date"] == "2026-07-05"
    assert rain.attributes["source"] == "ha_weather"
    assert rain.attributes["forecast_mm"] == 20.0

    # Home Assistant logs a unit or state class that does not fit.
    assert "is using" not in caplog.text
    assert [path for path, _ in backend.requests].count(ROUTE) == 1
    registry = er.async_get(hass)
    device = dr.async_get(hass).async_get(registry.async_get(demand.entity_id).device_id)
    assert device.name == "Run r1"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_fallback_has_no_store_but_a_demand(hass: HomeAssistant) -> None:
    day = _day(TODAY, 0.0, store_start_mm=None, store_end_mm=None)
    run = _run(
        "r1", day, balance_tier="fallback", fallback_reason="vessel", capacity_mm=None
    )
    entry = await _setup(hass, _backend(_balance(run, rain=None)))

    demand = _state(hass, entry, DEMAND)
    assert float(demand.state) == 0.0
    assert demand.attributes["fallback_reason"] == "vessel"
    assert demand.attributes["capacity_mm"] is None
    assert demand.attributes["store_start_mm"] is None
    assert demand.attributes["lookahead"] == []
    # Not measured is not "no rain".
    assert _state(hass, entry, RAIN).state == "unknown"
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(
    "days",
    [
        [_day(TODAY, None)],
        [_day(TODAY, 7.0, lookahead=True)],
        [_day("2026-07-05", 7.0), _day("2026-07-07", 7.0, lookahead=True)],
        [],
    ],
)
async def test_no_value_of_today_is_unknown(
    hass: HomeAssistant, days: list[dict[str, Any]]
) -> None:
    entry = await _setup(hass, _backend(_balance(_run("r1", _day(TODAY, 1.0)))))
    backend = entry.runtime_data.api.session
    backend.answers[ROUTE] = _balance(_run("r1", *days))
    await _poll(hass, entry)
    assert _state(hass, entry, DEMAND).state == "unknown"
    assert _state(hass, entry, VOLUME).state == "unknown"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_computation_never_ran(hass: HomeAssistant) -> None:
    """No sensors until the first computation, then without a reload."""
    backend = _backend(_balance(), "r1", "r2")
    entry = await _setup(hass, backend)
    assert _state(hass, entry, DEMAND) is None
    assert float(_state(hass, entry, RAIN).state) == 3.4

    backend.answers[ROUTE] = _balance(_run("r1", _day(TODAY, 2.0)))
    await _poll(hass, entry)
    assert float(_state(hass, entry, DEMAND).state) == 2.0
    # A run the backend computes nothing for, such as an indoor one.
    assert _state(hass, entry, "r2_net_demand_mm") is None

    # A new day whose computation is still due.
    backend.answers[ROUTE] = _balance(today="2026-07-07")
    await _poll(hass, entry)
    assert _state(hass, entry, DEMAND).state == "unknown"

    # Restarted at that moment, the sensor is there all the same.
    assert await hass.config_entries.async_unload(entry.entry_id)
    await _setup(hass, backend, entry)
    assert _state(hass, entry, DEMAND).state == "unknown"
    assert _state(hass, entry, "r2_net_demand_mm") is None
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_runs_appear_and_finish(hass: HomeAssistant, caplog: Any) -> None:
    """A run without a device gets no sensors; a finished one loses them."""
    day = _day(TODAY, 2.0)
    backend = _backend(
        _balance(
            _run("r1", day), _run("r2", day), _run("old", day, run_status="completed")
        )
    )
    backend.rows["planting-runs"].append({"key": "old", "status": "completed"})
    entry = await _setup(hass, backend)
    assert _state(hass, entry, "r2_net_demand_mm") is None
    assert _state(hass, entry, "old_net_demand_mm") is None

    backend.rows["planting-runs"].append(
        {"key": "r2", "name": "Run r2", "status": "active"}
    )
    await _poll(hass, entry, "runs")
    assert float(_state(hass, entry, "r2_net_demand_mm").state) == 2.0

    backend.rows["planting-runs"][0]["status"] = "completed"
    await _poll(hass, entry, "runs", "weather")
    assert _state(hass, entry, DEMAND) is None
    assert _state(hass, entry, "r2_net_demand_mm") is not None

    # Active again, its sensors are back without a reload.
    backend.rows["planting-runs"][0]["status"] = "active"
    await _poll(hass, entry, "runs")
    assert float(_state(hass, entry, DEMAND).state) == 2.0
    await _poll(hass, entry, "runs", "weather")
    assert "does not generate unique IDs" not in caplog.text
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("answer", [FAILED, (200, None)])
async def test_failed_read_is_unknown(
    hass: HomeAssistant, caplog: Any, answer: Any
) -> None:
    backend = _backend(_balance(_run("r1", _day(TODAY, 2.0))))
    backend.answers["sites/s1/weather-forecast"] = (
        200,
        {"forecast_frost_warning": False},
    )
    entry = await _setup(hass, backend)

    backend.answers[ROUTE] = answer
    for _ in range(2):
        await _poll(hass, entry)
        for suffix in (DEMAND, VOLUME, RAIN):
            assert _state(hass, entry, suffix).state == "unknown"
    assert caplog.text.count("Could not read the water balance of site s1") == 1
    [site] = entry.runtime_data.coordinators["weather"].data
    assert site["frost_warning"] is False

    backend.refuse = FAILED
    await _poll(hass, entry)
    assert _state(hass, entry, DEMAND).state == "unavailable"
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("requests", [0, 1])
async def test_site_without_a_balance(
    hass: HomeAssistant, caplog: Any, requests: int
) -> None:
    """A site without coordinates is not asked for, a missing route only once."""
    backend = _backend(
        (404, UNKNOWN_ROUTE), gps_coordinates=[52.5, 13.4] if requests else None
    )
    entry = await _setup(hass, backend)
    await _poll(hass, entry)

    for suffix in (DEMAND, VOLUME, RAIN):
        assert _state(hass, entry, suffix) is None
    assert _state(hass, entry, "r1_status").state == "active"
    assert entry.runtime_data.coordinators["weather"].data[0]["key"] == "s1"
    assert [path for path, _ in backend.requests].count(ROUTE) == requests
    assert "Could not read" not in caplog.text
    assert await hass.config_entries.async_unload(entry.entry_id)
