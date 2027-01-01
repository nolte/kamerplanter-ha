"""Phase timeline and next phase of plants and runs, as the plant card reads them."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock

import pytest

from custom_components.kamerplanter.sensor import (
    PlantNextPhaseSensor,
    LocationRunDaysInPhaseSensor,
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


# --- dominant phase of a run ---------------------------------------------------


def _mixed_run(dominant: str | None, **counts: int) -> dict[str, Any]:
    """The run of _run, whose timeline plant is in vegetative, with a summary."""
    return {
        **_run(projected_start=_days_ago(-11)),
        "phase_summary": {
            "dominant_phase": dominant,
            "dominant_phase_count": max(counts.values(), default=0),
            "total_plant_count": sum(counts.values()),
            "all_phases": counts,
        },
    }


def _location_state(sensor_class: Any, run: dict[str, Any]) -> Any:
    coord = _coord([{"key": "l1", "_primary_run": run}])
    sensor = sensor_class(coord, _entry(), "l1", MagicMock())
    sensor.async_write_ha_state = MagicMock()
    sensor._handle_coordinator_update()
    return sensor


@pytest.mark.parametrize(
    ("counts", "phase", "next_phase", "days", "statuses"),
    [
        # The timeline plant is ahead of most others.
        (
            {"seedling": 3, "vegetative": 1},
            "seedling",
            "vegetative",
            24,
            ["current", "projected", "projected"],
        ),
        (
            {"vegetative": 3, "seedling": 1},
            "vegetative",
            "flowering",
            10,
            ["completed", "current", "projected"],
        ),
        # It is behind: the start of the dominant phase is unknown.
        (
            {"vegetative": 1, "flowering": 3},
            "flowering",
            None,
            None,
            ["completed", "completed", "current"],
        ),
    ],
)
def test_run_phase_is_the_dominant_one(
    counts: dict[str, int],
    phase: str,
    next_phase: str | None,
    days: int | None,
    statuses: list[str],
) -> None:
    """State, steps, progress and successor all describe the same phase."""
    run = _mixed_run(phase, **counts)
    coord = _coord([run])
    timeline = RunPhaseTimelineSensor(coord, _entry(), "r1", MagicMock())
    location = _location_state(LocationRunPhaseTimelineSensor, run)

    for sensor in (timeline, location):
        attrs = sensor.extra_state_attributes
        assert sensor.native_value == phase
        assert attrs["current_phase_name"] == phase
        assert attrs.get("days_in_phase") == days
        assert attrs.get("phase_week") == (days and days // 7 + 1)
        assert attrs.get("next_plan_phase") == next_phase
        assert [
            attrs[name]["status"] for name in ("seedling", "vegetative", "flowering")
        ] == statuses
        assert attrs[phase]["days"] == days
        # Only the current phase counts on, and nothing completed lies ahead.
        for name in ("seedling", "vegetative"):
            if attrs[name]["status"] == "completed":
                assert attrs[name]["days"] == (14 if name == "seedling" else None)
        assert attrs["all_phases"] == counts
        assert attrs["total_plant_count"] == 4
        assert attrs["dominant_phase_count"] == 3

    next_sensor = RunNextPhaseSensor(coord, _entry(), "r1", MagicMock())
    assert next_sensor.native_value == next_phase
    assert _location_state(LocationRunNextPhaseSensor, run).native_value == next_phase
    assert _location_state(LocationRunDaysInPhaseSensor, run).native_value == days
    phase_sensor = _location_state(LocationRunPhaseSensor, run)
    assert phase_sensor.native_value == phase
    assert phase_sensor.extra_state_attributes["all_phases"] == counts


@pytest.mark.parametrize("summary", ["missing", None, "no plants"])
def test_run_phase_without_a_dominant_phase_is_the_timelines(summary: Any) -> None:
    run = _mixed_run(None)
    if summary != "no plants":
        run["phase_summary"] = None
    if summary == "missing":
        del run["phase_summary"]
    sensor = RunPhaseTimelineSensor(_coord([run]), _entry(), "r1", MagicMock())

    assert sensor.native_value == "vegetative"
    assert sensor.extra_state_attributes["days_in_phase"] == 10
    assert ("all_phases" in sensor.extra_state_attributes) == (summary == "no plants")
    assert _location_state(LocationRunPhaseSensor, run).native_value == "vegetative"


def test_dominant_phase_the_timeline_lacks_has_no_progress() -> None:
    """The progress of another phase must not pass for the one shown."""
    run = _mixed_run("fruiting", fruiting=2)
    sensor = RunPhaseTimelineSensor(_coord([run]), _entry(), "r1", MagicMock())

    assert sensor.native_value == "fruiting"
    assert sensor.extra_state_attributes["current_phase_name"] == "fruiting"
    assert "phase_week" not in sensor.extra_state_attributes
    assert _location_state(LocationRunNextPhaseSensor, run).native_value is None


def test_skipped_phase_has_no_projected_start() -> None:
    """A phase most plants have left does not begin in the future."""
    run = _mixed_run("flowering", flowering=3, seedling=1)
    seedling, vegetative, flowering = run["_timeline"][0]["phases"]
    seedling |= {"status": "current", "actual_duration_days": None}
    vegetative |= {
        "status": "projected",
        "actual_entered_at": None,
        "projected_start": _days_ago(-5),
    }

    attrs = _run_attrs(run)

    assert attrs["seedling"]["days"] is None
    assert attrs["vegetative"] == {
        "status": "completed",
        "started": None,
        "date": None,
        "days": None,
    }


def test_dominant_phase_of_the_second_species() -> None:
    """Two species share the phase name; the one whose plant is in it counts."""
    run = _mixed_run("vegetative", vegetative=3, seedling=1)
    other = {
        "phases": [
            _row("seedling", "Sämling", "current", actual_entered_at=_days_ago(3)),
            _row("vegetative", "Vegetative Phase", "projected"),
        ]
    }
    for timeline in ([other, *run["_timeline"]], [*run["_timeline"], other]):
        attrs = _run_attrs({**run, "_timeline": timeline})
        assert attrs["days_in_phase"] == 10
        assert attrs["vegetative"]["status"] == "current"


# --- runs with several species ---------------------------------------------------


def _species(current: str | None, started: int) -> dict[str, Any]:
    """A species' timeline of three phases of 21 days, planted ``started`` days ago."""
    names = ["germination", "vegetative", "flowering"]
    at = names.index(current) if current else len(names)
    phases = []
    for i, name in enumerate(names):
        status = "completed" if i < at else "current" if i == at else "projected"
        reached = {"actual_entered_at": _days_ago(started - 21 * i)}
        if status == "completed":
            reached["actual_duration_days"] = 21
        phases.append(_row(name, name, status, **(reached if i <= at else {})))
    return {"phases": phases}


def _species_run(dominant: str | None, *timeline: dict[str, Any]) -> dict[str, Any]:
    summary = {"dominant_phase": dominant} if dominant else None
    return {
        "key": "r1",
        "status": "active",
        "phase_summary": summary,
        "_timeline": list(timeline),
    }


@pytest.mark.parametrize("first", [True, False])
@pytest.mark.parametrize("dominant", [True, False])
@pytest.mark.parametrize(
    ("phase", "started", "next_phase", "overall", "harvest"),
    [
        # 10 of 21 days into the phase each time.
        ("flowering", 52, None, 52, 11),
        ("vegetative", 31, "flowering", 31, 11 + 21),
    ],
)
def test_progress_stays_within_the_species_of_the_current_phase(
    phase: str,
    started: int,
    next_phase: str | None,
    overall: int,
    harvest: int,
    dominant: bool,
    first: bool,
) -> None:
    """Neither successor, harvest nor start come from the other species."""
    current = _species(phase, started)
    # The other one is only current where the dominant phase decides.
    other = _species("germination" if dominant else None, 5 if dominant else 200)
    timeline = [current, other] if first else [other, current]
    run = _species_run(phase if dominant else None, *timeline)
    coord = _coord([run])

    for sensor in (
        RunPhaseTimelineSensor(coord, _entry(), "r1", MagicMock()),
        _location_state(LocationRunPhaseTimelineSensor, run),
    ):
        attrs = sensor.extra_state_attributes
        assert sensor.native_value == phase
        assert attrs.get("next_plan_phase") == next_phase
        assert ("weeks_until_next_phase" in attrs) == (next_phase is not None)
        assert attrs["overall_days"] == overall
        assert attrs["overall_week"] == overall // 7 + 1
        assert attrs["days_to_harvest"] == harvest
        # Phases both species have show the one in the current phase.
        for row in current["phases"]:
            assert attrs[row["phase_name"]]["status"] == row["status"]

    next_sensor = RunNextPhaseSensor(coord, _entry(), "r1", MagicMock())
    assert next_sensor.native_value == next_phase
    assert _location_state(LocationRunNextPhaseSensor, run).native_value == next_phase


def test_phases_only_another_species_has_stay_listed() -> None:
    other = {"phases": [_row("fruiting", "Fruchtbildung", "projected")]}
    attrs = _run_attrs(_species_run("flowering", _species("flowering", 52), other))

    assert attrs["fruiting"]["status"] == "projected"
    assert "next_plan_phase" not in attrs


def test_last_completed_phase_comes_from_one_species() -> None:
    """Between two phases the last completed one counts, in its own species."""
    done = _species("vegetative", 31)
    done["phases"][1] |= {"status": "projected", "actual_entered_at": None}
    untouched = {"phases": [_row("germination", "germination", "projected")]}
    for timeline in ([done, untouched], [untouched, done]):
        attrs = _run_attrs(_species_run(None, *timeline))

        assert attrs["current_phase_name"] == "germination"
        assert attrs["next_plan_phase"] == "vegetative"
        assert attrs["days_to_harvest"] == 42
        assert attrs["overall_days"] == 31


def test_run_without_a_timeline_has_no_phases() -> None:
    assert _run_attrs(_species_run(None)) == {}


@pytest.mark.parametrize("first", [True, False])
def test_dominant_phase_no_species_is_in_now_stays_within_one(first: bool) -> None:
    """The species whose plant was in the phase counts, with its own rows only."""
    ahead = _species("flowering", 52)
    behind = _species("germination", 5)
    timeline = [ahead, behind] if first else [behind, ahead]
    attrs = _run_attrs(_species_run("vegetative", *timeline))

    assert attrs["vegetative"]["status"] == "current"
    assert attrs["germination"]["status"] == "completed"
    assert attrs["next_plan_phase"] == "flowering"
    assert attrs["days_in_phase"] == 31
    assert attrs["overall_days"] == 52
    assert attrs["days_to_harvest"] == 21


@pytest.mark.parametrize("first", [True, False])
@pytest.mark.parametrize(
    ("counts", "keys"),
    [
        ((10, 1), ("z", "a")),
        # Equal or missing counts: the key decides, not the order of the answer.
        ((4, 4), ("a", "z")),
        ((None, None), ("a", "z")),
    ],
)
@pytest.mark.parametrize("case", ["current", "dominant", "relabelled", "completed"])
def test_species_with_the_most_plants_counts(
    case: str,
    counts: tuple[int | None, int | None],
    keys: tuple[str, str],
    first: bool,
) -> None:
    """Of several species that qualify, the choice never depends on their order."""
    # 31 and 23 days after planting, both are in vegetative.
    chosen, other = _species("vegetative", 31), _species("vegetative", 23)
    if case == "relabelled":
        chosen, other = _species("flowering", 52), _species("flowering", 44)
    for species, count, key in zip((chosen, other), counts, keys, strict=True):
        species |= {"plant_count": count, "species_key": key}
        if case == "completed":
            species["phases"][1] |= {"status": "projected", "actual_entered_at": None}
    timeline = [chosen, other] if first else [other, chosen]
    dominant = "vegetative" if case in ("dominant", "relabelled") else None
    attrs = _run_attrs(_species_run(dominant, *timeline))

    assert attrs["overall_days"] == (52 if case == "relabelled" else 31)
    assert attrs["current_phase_name"] == (
        "germination" if case == "completed" else "vegetative"
    )


def test_larger_species_outside_the_phase_does_not_count() -> None:
    """The number of plants only decides between species in the phase."""
    larger = _species("germination", 5) | {"plant_count": 10}
    attrs = _run_attrs(
        _species_run(
            "flowering", larger, _species("flowering", 52) | {"plant_count": 1}
        )
    )

    assert attrs["overall_days"] == 52


@pytest.mark.parametrize("first", [True, False])
def test_phase_only_other_species_share_shows_the_larger_one(first: bool) -> None:
    others = [
        {
            "species_key": key,
            "plant_count": count,
            "phases": [_row("fruiting", "fruiting", status)],
        }
        for key, count, status in (("a", 1, "projected"), ("b", 5, "completed"))
    ]
    timeline = others if first else others[::-1]
    attrs = _run_attrs(_species_run("flowering", *timeline, _species("flowering", 52)))

    assert attrs["fruiting"]["status"] == "completed"


def test_current_row_wins_over_a_repeated_phase() -> None:
    species = _species("germination", 5)
    species["phases"].insert(2, _row("vegetative", "vegetative", "projected"))
    attrs = _run_attrs(_species_run("vegetative", species))

    assert attrs["vegetative"]["status"] == "current"


def test_steps_follow_the_order_of_the_current_species() -> None:
    other = {
        "phases": [
            _row("germination", "germination", "projected"),
            _row("flowering", "flowering", "projected"),
            _row("fruiting", "fruiting", "projected"),
        ]
    }
    attrs = _run_attrs(_species_run(None, other, _species("vegetative", 31)))

    steps = [name for name, value in attrs.items() if isinstance(value, dict)]
    assert steps == ["germination", "vegetative", "flowering", "fruiting"]
