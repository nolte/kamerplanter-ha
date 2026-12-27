"""Phase timeline and next phase of plants and runs, as the plant card reads them."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock

import pytest

from custom_components.kamerplanter.sensor import (
    PlantNextPhaseSensor,
    LocationRunNextPhaseSensor,
    LocationRunPhaseSensor,
    LocationRunPhaseTimelineSensor,
    PlantPhaseTimelineSensor,
    RunNextPhaseSensor,
    RunPhaseTimelineSensor,
)

from .test_sensor_available import _coord, _entry

STEP_KEYS = {"status", "started", "date", "days"}


def _days_ago(days: int) -> str:
    return (datetime.now(tz=timezone.utc) - timedelta(days=days)).isoformat()


def _row(name: str, label: str, status: str, **values: Any) -> dict[str, Any]:
    """A row of the backend's phase timeline."""
    return {
        "phase_name": name,
        "display_name": label,
        "status": status,
        "typical_duration_days": 21,
        "actual_entered_at": None,
        "actual_duration_days": None,
        "projected_start": None,
        **values,
    }


def _run(**next_phase: Any) -> dict[str, Any]:
    return {
        "key": "r1",
        "status": "active",
        "_timeline": [
            {
                "phases": [
                    _row(
                        "seedling",
                        "Sämling",
                        "completed",
                        actual_entered_at=_days_ago(24),
                        actual_duration_days=14,
                    ),
                    _row(
                        "vegetative",
                        "Vegetative Phase",
                        "current",
                        actual_entered_at=_days_ago(10),
                    ),
                    _row("flowering", "Blüte", "projected", **next_phase),
                ]
            }
        ],
    }


def _plant(
    entries: list[dict[str, Any]] | None = None, next_phase: str | None = "flowering"
) -> dict[str, Any]:
    return {
        "key": "p1",
        "_next_phase": next_phase,
        "current_phase": "vegetative",
        "current_phase_started_at": _days_ago(10),
        "_phase_history": [
            {
                "phase_name": "seedling",
                "entered_at": _days_ago(24),
                "exited_at": _days_ago(10),
                "actual_duration_days": 14,
            },
            {"phase_name": "vegetative", "entered_at": _days_ago(10)},
        ],
        "_nutrient_plan": {"key": "plan", "phase_entries": entries or []},
    }


def _run_attrs(run: dict[str, Any]) -> dict[str, Any]:
    sensor = RunPhaseTimelineSensor(_coord([run]), _entry(), "r1", MagicMock())
    return sensor.extra_state_attributes


def _plant_attrs(plant: dict[str, Any]) -> dict[str, Any]:
    sensor = PlantPhaseTimelineSensor(_coord([plant]), _entry(), "p1", MagicMock())
    return sensor.extra_state_attributes


def _steps(attrs: dict[str, Any]) -> dict[str, Any]:
    return {name: step for name, step in attrs.items() if isinstance(step, dict)}


def test_run_and_plant_timelines_have_the_same_shape() -> None:
    """Both are keyed by the phase slug, never by the backend's display name."""
    run, plant = _steps(_run_attrs(_run())), _steps(_plant_attrs(_plant()))

    assert list(run) == ["seedling", "vegetative", "flowering"]
    assert list(plant) == ["seedling", "vegetative"]
    assert all(set(step) == STEP_KEYS for step in (*run.values(), *plant.values()))
    assert run["seedling"] == plant["seedling"]
    assert run["vegetative"] == plant["vegetative"]


def test_run_phase_states_are_slugs() -> None:
    coord = _coord([_run()])
    timeline = RunPhaseTimelineSensor(coord, _entry(), "r1", MagicMock())
    next_phase = RunNextPhaseSensor(coord, _entry(), "r1", MagicMock())

    assert timeline.native_value == "vegetative"
    assert timeline.extra_state_attributes["current_phase_name"] == "vegetative"
    assert next_phase.native_value == "flowering"


@pytest.mark.parametrize(
    ("sensor_class", "state"),
    [
        (LocationRunPhaseSensor, "vegetative"),
        (LocationRunPhaseTimelineSensor, "vegetative"),
        (LocationRunNextPhaseSensor, "flowering"),
    ],
)
def test_location_run_phase_states_are_slugs(sensor_class: Any, state: str) -> None:
    coord = _coord([{"key": "l1", "_primary_run": _run()}])
    sensor = sensor_class(coord, _entry(), "l1", MagicMock())
    sensor.async_write_ha_state = MagicMock()
    sensor._handle_coordinator_update()

    assert sensor.native_value == state


def test_plant_next_phase_without_planned_duration() -> None:
    """No plan entry means no duration and no countdown, not zero weeks."""
    attrs = _plant_attrs(_plant())

    assert attrs["next_plan_phase"] == "flowering"
    assert attrs["next_plan_phase_weeks"] is None
    assert attrs["weeks_until_next_phase"] is None


def test_plant_next_phase_entry_without_weeks() -> None:
    attrs = _plant_attrs(
        _plant(
            [
                {"phase_name": "vegetative", "week_start": 1, "week_end": 2},
                {"phase_name": "flowering"},
            ]
        )
    )

    assert attrs["next_plan_phase_weeks"] is None
    assert attrs["weeks_until_next_phase"] == 0  # last planned week, a real zero


@pytest.mark.parametrize(("typical_days", "weeks"), [(21, 3), (0, None)])
def test_run_next_phase_duration(typical_days: int, weeks: int | None) -> None:
    attrs = _run_attrs(_run(typical_duration_days=typical_days))

    assert attrs["next_plan_phase"] == "flowering"
    assert attrs["next_plan_phase_weeks"] == weeks
    assert attrs["weeks_until_next_phase"] == 1


@pytest.mark.parametrize("next_phase", ["fruiting", "flushing", None])
def test_plant_next_phase_is_the_backend_successor(next_phase: str | None) -> None:
    """No built-in phase order: the state is what the backend resolved."""
    sensor = PlantNextPhaseSensor(
        _coord([_plant(next_phase=next_phase)]), _entry(), "p1", MagicMock()
    )

    assert sensor.native_value == next_phase


def test_plant_timeline_names_the_backend_successor_with_its_plan_weeks() -> None:
    """The plan lists flowering next, the sequence says flushing: the sequence wins."""
    attrs = _plant_attrs(
        _plant(
            [
                {"phase_name": "vegetative", "week_start": 1, "week_end": 4},
                {"phase_name": "flowering", "week_start": 5, "week_end": 12},
                {"phase_name": "flushing", "week_start": 13, "week_end": 14},
            ],
            next_phase="flushing",
        )
    )

    assert attrs["next_plan_phase"] == "flushing"
    assert attrs["next_plan_phase_weeks"] == 2


def test_plant_timeline_falls_back_to_the_plan_without_a_backend_successor() -> None:
    attrs = _plant_attrs(
        _plant(
            [
                {"phase_name": "vegetative", "week_start": 1, "week_end": 4},
                {"phase_name": "flowering", "week_start": 5, "week_end": 12},
            ],
            next_phase=None,
        )
    )

    assert attrs["next_plan_phase"] == "flowering"


def test_plant_timeline_without_any_successor_names_none() -> None:
    assert "next_plan_phase" not in _plant_attrs(_plant(next_phase=None))


def test_plant_next_phase_falls_back_to_the_plan() -> None:
    """The backend answers null for a sequence-driven plant; the plan stands in."""
    plant = _plant(
        [
            {"phase_name": "vegetative", "week_start": 1, "week_end": 4},
            {"phase_name": "fruiting", "week_start": 5, "week_end": 12},
        ],
        next_phase=None,
    )
    sensor = PlantNextPhaseSensor(_coord([plant]), _entry(), "p1", MagicMock())

    assert sensor.native_value == "fruiting"
