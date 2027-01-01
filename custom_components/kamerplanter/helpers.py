"""Module-level helpers for the Kamerplanter integration.

These resolvers translate user-facing service-call payloads (entity ids,
direct keys) into the underlying domain identifiers the API expects.
Extracted from `__init__.py` so they can be unit-tested without spinning up
a full Home Assistant instance.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from collections.abc import Mapping, MutableMapping, Sequence
from datetime import date, datetime, time, timedelta, timezone
from typing import TYPE_CHECKING, Any

from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .api import KamerplanterApi, KamerplanterPhotoRequiredError
from .const import DOMAIN

if TYPE_CHECKING:  # pragma: no cover — imports needed only for typing
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

# Separator the backend uses between the plant slug and the activity in a task
# name (e.g. ``"SPATH-0617-XUB — watering"``). An em dash flanked by spaces.
TASK_NAME_SEPARATOR: str = "—"

# Additional separators we tolerate when splitting the activity suffix off a
# raw task name (en dash, spaced hyphen).
_ACTIVITY_SEPARATORS: tuple[str, ...] = (TASK_NAME_SEPARATOR, "–", " - ")


# Suffixes used by tank entity unique-ids; order matters because longer
# suffixes must match before shorter prefixes.
TANK_ENTITY_SUFFIXES: tuple[str, ...] = (
    "_solution_age_days",
    "_alert_active",
    "_water_temp",
    "_fill_level",
    "_volume",
    "_info",
    "_ec",
    "_ph",
)
CHANNEL_SUFFIX: str = "_mix"


def slugify_label(text: str) -> str:
    """Slugify a free-text label into a stable entity-id fragment."""
    text = unicodedata.normalize("NFKD", text)
    text = text.encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^a-z0-9]+", "_", text.lower())
    return text.strip("_")


def resolve_tank_key(hass: HomeAssistant, call_data: dict[str, Any]) -> str | None:
    """Resolve a tank key from service call data.

    Strategy 1: read ``tank_key`` from state attributes of the supplied
    ``entity_id``.
    Strategy 2: parse ``kp_<key>_<suffix>`` from the entity object id.
    Strategy 3: fall back to a directly supplied ``tank_key``.
    """
    entity_id = call_data.get("entity_id")
    if entity_id:
        entity_id = str(entity_id)
        state = hass.states.get(entity_id)
        if state and state.attributes.get("tank_key"):
            _LOGGER.debug("Resolved tank_key from state attributes")
            return str(state.attributes["tank_key"])

        object_id = entity_id.split(".", 1)[-1]
        if object_id.startswith("kp_"):
            rest = object_id[3:]
            if rest.startswith("tank_"):
                rest = rest[5:]
            for suffix in TANK_ENTITY_SUFFIXES:
                if rest.endswith(suffix):
                    tank_key = rest[: -len(suffix)]
                    _LOGGER.debug(
                        "Resolved tank_key '%s' from entity_id pattern", tank_key
                    )
                    return tank_key

        _LOGGER.error("Could not resolve tank_key from entity_id %s", entity_id)
        return None

    if "tank_key" in call_data:
        return str(call_data["tank_key"])

    return None


def resolve_task_key(hass: HomeAssistant, call_data: dict[str, Any]) -> str | None:
    """Resolve a task key from service call data.

    Strategy 1: a directly supplied ``task_key`` (the primary path used by the
    care card, which reads the key straight from the sensor ``plants`` items).
    Strategy 2: read a ``task_key`` attribute from the state of the supplied
    ``entity_id`` (so automations can target a task-carrying entity).
    """
    if call_data.get("task_key"):
        return str(call_data["task_key"])

    entity_id = call_data.get("entity_id")
    if entity_id:
        state = hass.states.get(str(entity_id))
        if state and state.attributes.get("task_key"):
            _LOGGER.debug("Resolved task_key from state attributes")
            return str(state.attributes["task_key"])
        _LOGGER.error("Could not resolve task_key from entity_id %s", entity_id)

    return None


def resolve_plant_channel(
    hass: HomeAssistant, call_data: dict[str, Any]
) -> tuple[str | None, str | None]:
    """Resolve a (plant_key, channel_id) pair from service call data.

    Strategy 1: read both fields from state attributes.
    Strategy 2: parse the entity_id and match against coordinator data.
    Strategy 3: fall back to direct ``plant_key`` / ``channel_id`` values.
    """
    entity_id = call_data.get("entity_id")
    if entity_id:
        entity_id = str(entity_id)
        state = hass.states.get(entity_id)
        if state:
            attrs = state.attributes or {}
            if attrs.get("plant_key") and attrs.get("channel_id"):
                _LOGGER.debug("Resolved plant/channel from state attributes")
                return str(attrs["plant_key"]), str(attrs["channel_id"])

        object_id = entity_id.split(".", 1)[-1]
        if object_id.startswith("kp_") and object_id.endswith(CHANNEL_SUFFIX):
            rest = object_id[3 : -len(CHANNEL_SUFFIX)]
            for entry in hass.config_entries.async_entries(DOMAIN):
                if not hasattr(entry, "runtime_data"):
                    continue
                plant_coord = entry.runtime_data.coordinators.get("plants")
                if not plant_coord or not plant_coord.data:
                    continue
                for plant in plant_coord.data:
                    pk = plant.get("key", "")
                    slug = pk.replace("-", "_").lower()
                    if not rest.startswith(slug + "_"):
                        continue
                    channel_slug = rest[len(slug) + 1 :]
                    dosage_data = plant.get("_current_dosages")
                    if not isinstance(dosage_data, dict):
                        continue
                    for ch in dosage_data.get("channels", []):
                        ch_id = ch.get("channel_id", "")
                        if slugify_label(ch_id) == channel_slug:
                            _LOGGER.debug(
                                "Resolved plant_key='%s', channel_id='%s' from entity_id",
                                pk,
                                ch_id,
                            )
                            return pk, ch_id

        _LOGGER.error("Could not resolve plant/channel from entity_id %s", entity_id)
        return None, None

    plant_key = call_data.get("plant_key")
    channel_id = call_data.get("channel_id")
    if plant_key:
        return str(plant_key), str(channel_id) if channel_id else None
    return None, None


def method_params_volume(channel: Mapping[str, Any]) -> float | None:
    """Return the liters per watering a delivery channel's plan defines.

    Only drench and foliar channels define one; fertigation and top-dress
    parameters carry no volume.
    """
    params = channel.get("method_params")
    if params:
        vol = params.get("volume_per_feeding_liters") or params.get(
            "volume_per_spray_liters"
        )
        if vol and vol > 0:
            return float(vol)
    return None


def resolve_plan_volume(
    plant: Mapping[str, Any], channel_id: str | None
) -> float | None:
    """Return the plan volume of a plant's channel in the current phase entry.

    The current-dosages answer names the phase entry but carries no volume, so
    it is read from that entry in the plan the plant coordinator fetched.
    """
    entry_key = (plant.get("_current_dosages") or {}).get("entry_key")
    if not entry_key:
        return None
    plan = plant.get("_nutrient_plan") or {}
    for phase_entry in plan.get("phase_entries") or []:
        if phase_entry.get("key") != entry_key:
            continue
        for channel in phase_entry.get("delivery_channels") or []:
            if channel.get("channel_id") == channel_id:
                return method_params_volume(channel)
    return None


def phase_names_match(a: str | None, b: str | None) -> bool:
    """Whether two phase names refer to the same phase."""
    return (a or "").strip().lower() == (b or "").strip().lower()


def dominant_phase(run: Mapping[str, Any]) -> str | None:
    """Return the phase most plants of a run are in, as the backend counts it.

    ``None`` for a planned run, which has no summary, and without plants.
    """
    return (run.get("phase_summary") or {}).get("dominant_phase")


def species_timelines(run: Mapping[str, Any]) -> list[list[dict[str, Any]]]:
    """Return the phase rows of each species of a run, the most plants first.

    The backend lists the species in no fixed order, so equal counts are ordered
    by key: a choice between species must not change from one poll to the next.
    """
    ordered = sorted(
        run.get("_timeline") or [],
        key=lambda species: (
            -(species.get("plant_count") or 0),
            species.get("species_key") or "",
        ),
    )
    return [species.get("phases") or [] for species in ordered]


def run_timeline_rows(
    run: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], int | None]:
    """Return the phase rows of one species of a run and the index of the current one.

    The backend returns a timeline per species. Each species has a cycle of its
    own, so only the rows of the species in the current phase belong together.
    Without a current row it is a species that completed a phase, else any. Where
    several qualify, the one with the most plants counts.

    The backend builds the timeline from one plant per species, which may be in
    another phase than most plants. The row of the dominant phase is then the
    current one: the rows before it count as completed, those after it as
    projected. ``None`` when no row is current or the timeline lacks the
    dominant phase.
    """
    timelines = species_timelines(run)
    phase = dominant_phase(run)
    candidates = [
        (rows, i)
        for rows in timelines
        for i, row in enumerate(rows)
        if (phase_names_match(row.get("phase_name"), phase) if phase else True)
    ]
    for rows, i in candidates:
        if rows[i].get("status") == "current":
            return list(rows), i
    if not phase or not candidates:
        completed = (
            rows
            for rows in timelines
            if any(row.get("status") == "completed" for row in rows)
        )
        return list(next(completed, timelines[0] if timelines else [])), None

    # Prefer a species whose plant was in the phase: its row has a start date.
    rows, current = next(
        ((rows, i) for rows, i in candidates if rows[i].get("actual_entered_at")),
        candidates[0],
    )
    completed_rows = [
        {**row, "status": "completed", "projected_start": None}
        for row in rows[:current]
    ]
    current_row = {
        **rows[current],
        "status": "current",
        "actual_duration_days": None,
        "projected_start": None,
    }
    # Without the dates only the faster plant has reached.
    projected_rows = [
        {
            **row,
            "status": "projected",
            "actual_entered_at": None,
            "actual_duration_days": None,
        }
        for row in rows[current + 1 :]
    ]
    return [*completed_rows, current_row, *projected_rows], current


def phase_entry_weeks(entry: Mapping[str, Any]) -> int:
    """Return the length of a plan phase entry in weeks; 0 when it has no range.

    ``week_end`` is the last week of the entry, as in the backend's dosage
    engine. Plans whose phases share a boundary week (1-4, 4-8) count that week
    in both entries; the backend validates such plans with the other reading.
    """
    start, end = entry.get("week_start"), entry.get("week_end")
    if not start or not end:
        return 0
    return max(0, end - start + 1)


def phase_entry_for_week(
    entries: Sequence[Mapping[str, Any]], week: int, phase_name: str | None
) -> Mapping[str, Any] | None:
    """Return the plan phase entry that covers a plan week, or ``None``.

    Follows the direct match of the backend's ``resolve_effective_entry``:
    ``week_end`` belongs to the entry, and a week covered by several entries goes
    to the one of the current phase, else to the lowest ``sequence_order``.
    """
    covering = sorted(
        (
            entry
            for entry in entries
            if entry.get("week_start", 0) <= week <= entry.get("week_end", 0)
        ),
        key=lambda entry: entry.get("sequence_order", 0),
    )
    for entry in covering:
        if phase_names_match(entry.get("phase_name"), phase_name):
            return entry
    return covering[0] if covering else None


def resolve_entry_id(hass: HomeAssistant, call_data: dict[str, Any]) -> str | None:
    """Resolve a Kamerplanter config-entry id from service call data.

    Order of resolution:
    1. Explicit ``entry_id`` in the payload.
    2. Lookup the entity in the entity registry and read its
       ``config_entry_id``.
    3. If exactly one Kamerplanter entry is configured, use it.
    Otherwise return ``None`` so the caller can surface an actionable error.
    """
    explicit = call_data.get("entry_id")
    if explicit:
        return str(explicit)

    entity_id = call_data.get("entity_id")
    if entity_id:
        registry = er.async_get(hass)
        entry = registry.async_get(str(entity_id))
        if entry and entry.config_entry_id:
            return entry.config_entry_id

    entries = list(hass.config_entries.async_entries(DOMAIN))
    if len(entries) == 1:
        return entries[0].entry_id
    return None


def resolve_plant(hass: HomeAssistant, call_data: Mapping[str, Any]) -> tuple[str, str]:
    """Resolve (config entry id, plant key) from a plant device or entity.

    Both go through the device registry: the plant device carries the entry and
    the plant in its identifier, so the right instance is found as well.
    """
    device_id = call_data.get("device_id")
    entity_id = call_data.get("entity_id")
    if bool(device_id) == bool(entity_id) or isinstance(device_id or entity_id, list):
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="care_plant_required"
        )
    if entity_id:
        entity = er.async_get(hass).async_get(str(entity_id))
        device_id = entity.device_id if entity else None
    device = dr.async_get(hass).async_get(str(device_id)) if device_id else None
    for ident in device.identifiers if device else ():
        # Other integrations may use identifiers of any length.
        if ident[0] != DOMAIN:
            continue
        identifier = ident[1]
        for entry in hass.config_entries.async_entries(DOMAIN):
            prefix = f"{entry.entry_id}_plant_"
            if identifier.startswith(prefix):
                return entry.entry_id, identifier.removeprefix(prefix)
    raise ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key="care_plant_not_found",
        translation_placeholders={"target": str(entity_id or call_data["device_id"])},
    )


# ---------------------------------------------------------------------------
# Human-readable plant + task names (issue #57)
# ---------------------------------------------------------------------------
#
# The backend identifies a plant instance by a machine slug (``instance_id``,
# e.g. ``"DRACA-0616-OWL"``). These helpers turn a plant-instance record into a
# human-readable label following the operator-confirmed priority:
#
#   plant_name (nickname) > species.common_names[0] > species.scientific_name
#   > instance_id (code slug) > key
#
# and reconstruct task labels as ``"<readable name> — <activity>"`` so cards and
# calendars never surface the raw slug as the primary label.


def _first_nonempty(values: Sequence[Any] | None) -> str | None:
    """Return the first stripped, non-empty string from a sequence."""
    if not isinstance(values, (list, tuple)):
        return None
    for value in values:
        text = str(value).strip()
        if text:
            return text
    return None


def plant_display_name(plant: Mapping[str, Any]) -> str:
    """Return the human-readable primary label for a plant-instance record.

    Priority (each step falls through to the next when empty/missing):
    ``plant_name`` (user nickname) → ``species.common_names[0]`` (first
    trivial name) → ``species.scientific_name`` → ``instance_id`` (code slug)
    → ``key``. The result is never empty.
    """
    nickname = str(plant.get("plant_name") or "").strip()
    if nickname:
        return nickname

    species = plant.get("species")
    if isinstance(species, Mapping):
        common = _first_nonempty(species.get("common_names"))
        if common:
            return common
        scientific = str(species.get("scientific_name") or "").strip()
        if scientific:
            return scientific

    # Denormalized flat fallback (e.g. in-phase / run-plant response shapes).
    flat_common = _first_nonempty(plant.get("species_common_names"))
    if flat_common:
        return flat_common
    flat_scientific = str(plant.get("species_scientific_name") or "").strip()
    if flat_scientific:
        return flat_scientific

    instance_id = str(plant.get("instance_id") or "").strip()
    if instance_id:
        return instance_id

    return str(plant.get("key") or "").strip() or "Plant"


def plant_instance_code(plant: Mapping[str, Any]) -> str:
    """Return the code slug (``instance_id``) for use as a secondary subtitle."""
    return str(plant.get("instance_id") or plant.get("key") or "").strip()


def build_plant_name_index(
    plants: Sequence[Mapping[str, Any]] | None,
) -> dict[str, dict[str, str]]:
    """Index plant records by both ``key`` and ``instance_id``.

    Each entry maps to ``{"name": <readable>, "code": <instance_id>}`` so task
    resolution can look a plant up regardless of whether the reference carries
    the internal key (``entity_key``) or the embedded code slug (task name).
    """
    index: dict[str, dict[str, str]] = {}
    for plant in plants or []:
        if not isinstance(plant, Mapping):
            continue
        entry = {"name": plant_display_name(plant), "code": plant_instance_code(plant)}
        for token in (plant.get("key"), plant.get("instance_id")):
            token_str = str(token or "").strip()
            if token_str:
                index[token_str] = entry
    return index


def resolve_task_plant_name(
    task: Mapping[str, Any], index: Mapping[str, dict[str, str]]
) -> str | None:
    """Resolve the readable plant name a task refers to, or ``None``.

    Strategy 1: match ``entity_key`` against the index, unless ``entity_type``
    says the key belongs to something other than a plant instance.
    Strategy 2: match the head token of the raw task name (the embedded code
    slug) against the index.
    """
    entity_key = str(task.get("entity_key") or "").strip()
    is_plant = task.get("entity_type") in (None, "", "plant_instance")
    if is_plant and entity_key and entity_key in index:
        return index[entity_key]["name"]

    raw = str(task.get("name") or task.get("name_de") or "")
    head = raw.split(TASK_NAME_SEPARATOR, 1)[0].strip()
    if head and head in index:
        return index[head]["name"]
    return None


def _task_activity(task: Mapping[str, Any], raw: str) -> str:
    """Extract the activity portion of a task (e.g. ``"watering"``)."""
    for sep in _ACTIVITY_SEPARATORS:
        if sep in raw:
            tail = raw.rsplit(sep, 1)[-1].strip()
            if tail:
                return tail
    fallback = task.get("category") or task.get("activity_key") or ""
    return str(fallback).replace("_", " ").strip()


def resolve_task_activity(task: Mapping[str, Any]) -> str:
    """Return the care-activity *slug* of a task (e.g. ``"watering"``, ``"pest_check"``).

    Care-reminder tasks all share the generic ``category == "care_reminder"``; the
    concrete activity lives at the tail of the backend name, which is built as
    ``"<plant> — <ReminderType.value>"`` (see the backend ``care_reminder_service``).
    This returns that trailing slug **verbatim** (underscores preserved), so the care
    card can both map it to an icon and localise it. When the name carries no activity
    separator it falls back to ``activity_key`` / ``category``. May be empty.

    Unlike :func:`_task_activity` (which feeds the human ``_display_name`` and therefore
    prettifies the fallback), this keeps the raw slug form the card's lookups expect.
    """
    raw = str(task.get("name") or task.get("name_de") or "").strip()
    for sep in _ACTIVITY_SEPARATORS:
        if sep in raw:
            tail = raw.rsplit(sep, 1)[-1].strip()
            if tail:
                return tail
    fallback = task.get("activity_key") or task.get("category") or ""
    return str(fallback).strip()


def _task_text(task: Mapping[str, Any], field: str, language: str) -> str:
    """Return a text of a task in the given language, for display only.

    The backend keeps a German variant next to some texts. The default field is
    the one to parse and to match on.
    """
    german = ""
    if language.split("-")[0].lower() == "de":
        german = str(task.get(f"{field}_de") or "").strip()
    return german or str(task.get(field) or "").strip()


def resolve_task_display_name(
    task: Mapping[str, Any],
    index: Mapping[str, dict[str, str]],
    language: str = "en",
) -> str:
    """Reconstruct a task label as ``"<readable plant name> — <activity>"``.

    A translated name is the activity itself, as it does not follow the
    backend's ``"<plant> — <activity>"`` pattern. Falls back to the raw backend
    name (which may embed the slug) only when the task cannot be linked to a
    known plant instance, and never returns empty.
    """
    name = str(task.get("name") or "").strip()
    raw = _task_text(task, "name", language) or str(task.get("name_de") or "").strip()
    plant_name = resolve_task_plant_name(task, index)
    activity = raw if name and raw != name else _task_activity(task, raw)
    if plant_name:
        if activity:
            return f"{plant_name} {TASK_NAME_SEPARATOR} {activity}"
        return plant_name
    return raw or activity or str(task.get("key") or "Task")


def annotate_tasks_with_names(
    tasks: Sequence[MutableMapping[str, Any]] | None,
    plants: Sequence[Mapping[str, Any]] | None,
    language: str = "en",
) -> None:
    """Enrich task dicts in place with readable ``plant_name`` + ``_display_name``.

    ``plant_name`` carries the readable plant label alone (consumed by the
    aggregate task sensors / care card), ``_display_name`` carries the full
    ``"<name> — <activity>"`` label (consumed by the todo list and task
    calendar), and ``_activity`` carries the bare care-activity slug (consumed
    by the care card to label + icon each row). ``_name`` and ``_instruction`` are
    the backend's texts in ``language``. All are safe to call on any task list;
    unresolved tasks keep their raw backend name.
    """
    index = build_plant_name_index(plants)
    plants_by_key = {
        str(plant.get("key"))
        for plant in plants or []
        if isinstance(plant, Mapping) and plant.get("key")
    }
    for task in tasks or []:
        if not isinstance(task, MutableMapping):
            continue
        plant_name = resolve_task_plant_name(task, index)
        if plant_name:
            task["plant_name"] = plant_name
        # Old records carry no ``entity_type``; a key that names a known plant
        # links the task to it, as the name resolution above assumes too.
        entity_key = str(task.get("entity_key") or "").strip()
        if not task.get("entity_type") and entity_key in plants_by_key:
            task["plant_key"] = entity_key
        task["_name"] = _task_text(task, "name", language)
        task["_instruction"] = _task_text(task, "instruction", language)
        task["_display_name"] = resolve_task_display_name(task, index, language)
        # Concrete care activity ("watering", "pest_check", ...) so the aggregate
        # task sensors / care card can show it instead of the generic
        # ``category == "care_reminder"`` every care task carries.
        task["_activity"] = resolve_task_activity(task)


# ---------------------------------------------------------------------------
# Task normalization
# ---------------------------------------------------------------------------

# Task attribute that names the linked element, per backend ``entity_type``.
# The other types (``planting_run``, ``tank``, ``garden_object``) are left out on
# purpose: such a task concerns neither one plant nor one location.
_TASK_ENTITY_KEY_FIELDS: dict[str, str] = {
    "plant_instance": "plant_key",
    "location": "location_key",
}


def parse_backend_datetime(value: Any) -> datetime | None:
    """Parse a backend timestamp into an aware UTC datetime.

    Timestamps without an offset (old records) are UTC. Missing or malformed
    values yield ``None``.
    """
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None


# Backend and Home Assistant clock may differ by this much.
_CLOCK_TOLERANCE = timedelta(minutes=5)


def maintenance_dates(due: Sequence[Mapping[str, Any]]) -> set[tuple[Any, ...]]:
    """Return the dates of a due-maintenance answer, each with its schedule."""
    return {
        (item.get("tank_key"), item.get("schedule_key"), item.get("next_due"))
        for item in due
    }


def normalize_maintenance(
    due: Sequence[MutableMapping[str, Any]],
    now: datetime,
    previous_dates: set[tuple[Any, ...]],
) -> None:
    """Mark maintenance that was never performed the same way for every backend.

    Such a step has no date (``never_performed``). Backends up to 0.6.1 report
    it as due at the time of the request, a date that moves with every update. A
    date the previous answer had too (``previous_dates``) is therefore a real one.
    """
    for item in due:
        next_due = parse_backend_datetime(item.get("next_due"))
        if (
            next_due is not None
            and item.get("status") == "due_soon"
            and item.get("days_until") == 0
            and abs(next_due - now) <= _CLOCK_TOLERANCE
            and not maintenance_dates([item]) & previous_dates
        ):
            item.update(next_due=None, days_until=None, status="never_performed")


def next_maintenance(steps: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Return the step with the earliest date and the types never performed.

    Without any date it is a step that was never performed; empty fields mean
    that there is no step at all.
    """
    step = min(
        steps,
        key=lambda s: (
            parse_backend_datetime(s.get("next_due"))
            or datetime.max.replace(tzinfo=timezone.utc)
        ),
        default={},
    )
    fields = ("next_due", "maintenance_type", "status", "days_until", "priority")
    return {
        **{name: step.get(name) for name in fields},
        "never_performed": [
            other.get("maintenance_type")
            for other in steps
            if other.get("status") == "never_performed"
        ],
    }


def _due_day(due_utc: datetime) -> date:
    """Return the calendar day a task is due on.

    The backend stamps day-granular tasks (care reminders) at midnight UTC;
    that is a calendar day, not an instant, so it is kept as is. Converting it
    would move it to the previous day in every time zone west of UTC.
    """
    if due_utc.time() == time.min:
        return due_utc.date()
    return dt_util.as_local(due_utc).date()


def normalize_tasks(tasks: Sequence[MutableMapping[str, Any]] | None) -> None:
    """Add the derived fields all task consumers read, in place.

    - ``_due_at``: due time as an aware datetime in the HA time zone, or ``None``
    - ``_due_on``: the calendar day the task is due on (see ``_due_day``), or
      ``None``
    - ``_days_overdue``: whole local days past due (0 = due today, negative =
      upcoming), or ``None`` without a due date
    - ``plant_key`` / ``location_key``: only when the task is linked to one

    ``_days_overdue`` belongs in the data rather than in the consumers: the
    coordinator only notifies on changed data, so without it nothing would
    re-classify a task when the day changes.
    """
    today = dt_util.now().date()
    for task in tasks or []:
        due_utc = parse_backend_datetime(task.get("due_date"))
        due_at = dt_util.as_local(due_utc) if due_utc else None
        due_on = _due_day(due_utc) if due_utc else None
        task["_due_at"] = due_at
        task["_due_on"] = due_on
        task["_days_overdue"] = (today - due_on).days if due_on else None

        key_field = _TASK_ENTITY_KEY_FIELDS.get(task.get("entity_type") or "")
        if key_field and task.get("entity_key"):
            task[key_field] = task["entity_key"]


def overdue_tasks(tasks: Sequence[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Return the normalized tasks due before today, oldest first."""
    return sorted(
        (task for task in tasks or [] if (task["_days_overdue"] or 0) > 0),
        key=lambda task: task["_due_at"],
    )


def drop_duplicate_care_tasks(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep one care reminder per task name, mirroring the backend safety net.

    Old data can hold two open care reminders for the same plant and reminder
    type. The backend collapses them on ``/tasks/overdue`` and in its task
    queue (``_deduplicate_care_tasks``) but not on ``GET /tasks``. Like the
    backend, prefer the task linked to an element, then the later due date.
    Expects normalized tasks.
    """

    def rank(task: dict[str, Any]) -> tuple[bool, float]:
        due_at = task["_due_at"]
        return (bool(task.get("entity_key")), due_at.timestamp() if due_at else 0.0)

    best: dict[str, dict[str, Any]] = {}
    for task in tasks:
        if task.get("category") != "care_reminder":
            continue
        name = str(task.get("name") or "")
        if name not in best or rank(task) > rank(best[name]):
            best[name] = task
    return [
        task
        for task in tasks
        if task.get("category") != "care_reminder"
        or best[str(task.get("name") or "")] is task
    ]


# ---------------------------------------------------------------------------
# Watering reminders
# ---------------------------------------------------------------------------


def find_watering_task(
    tasks: Sequence[Mapping[str, Any]] | None, plant_key: str
) -> Mapping[str, Any] | None:
    """Return the open watering reminder of a plant, or ``None``.

    Its due day is the plant's next watering day as the backend decided it.
    Expects normalized and annotated open tasks. The backend keeps one open
    reminder per plant; should old data hold more, the latest due date wins, as
    in the backend's ``find_open_care_task``.
    """
    return max(
        (
            task
            for task in tasks or []
            if task.get("category") == "care_reminder"
            and task.get("plant_key") == plant_key
            and task.get("_activity") == "watering"
            and task["_due_at"]
        ),
        key=lambda task: task["_due_at"],
        default=None,
    )


def _next_date(dates: Sequence[str] | None, today: date) -> str | None:
    """Return the earliest ISO date that is not in the past."""
    return min((d for d in dates or [] if d >= today.isoformat()), default=None)


def run_schedule_next_dates(
    schedule: Mapping[str, Any] | None, today: date
) -> tuple[str | None, dict[str, dict[str, Any]]]:
    """Return a run's next watering date and the next date of each channel.

    With channel schedules the backend lists the dates per channel only and
    leaves the top-level list empty, so both are read.
    """
    if not schedule or not schedule.get("has_schedule"):
        return None, {}
    channels = {
        channel["channel_id"]: {
            "label": channel.get("label") or channel["channel_id"],
            "next_watering_date": _next_date(channel.get("dates"), today),
        }
        for channel in schedule.get("channel_calendars") or []
    }
    next_date = min(
        filter(
            None,
            [
                _next_date(schedule.get("dates"), today),
                *(c["next_watering_date"] for c in channels.values()),
            ],
        ),
        default=None,
    )
    return next_date, channels


def plant_run_watering_date(
    plant: Mapping[str, Any],
    runs: Sequence[Mapping[str, Any]] | None,
    today: date,
) -> str | None:
    """Return the next watering date of the plant's active run schedule.

    The backend creates no watering reminder for a plant whose active run has
    a watering schedule; the run's schedule is that plant's watering plan.
    """
    run_keys = {
        ref.get("key")
        for ref in plant.get("planting_runs") or []
        if ref.get("status") == "active"
    }
    return min(
        filter(
            None,
            (
                run_schedule_next_dates(run.get("_watering_schedule"), today)[0]
                for run in runs or []
                if run.get("key") in run_keys
            ),
        ),
        default=None,
    )


def watering_deferral_attributes(task: Mapping[str, Any] | None) -> dict[str, Any]:
    """Return why a watering was deferred as flat attributes.

    The keys are always present. The rain values are ``None`` when the soil is
    moist for a reason other than measured rain.
    """
    deferral = (task or {}).get("watering_deferral") or {}
    original = parse_backend_datetime(deferral.get("original_due_date"))
    return {
        "watering_deferred": bool(deferral),
        "watering_original_due_date": _due_day(original).isoformat()
        if original
        else None,
        "watering_rain_mm": deferral.get("rain_mm"),
        "watering_rain_day": deferral.get("rain_day"),
    }


# ---------------------------------------------------------------------------
# Task completion
# ---------------------------------------------------------------------------


async def async_complete_task(
    api: KamerplanterApi,
    tasks: Sequence[Mapping[str, Any]] | None,
    task_key: str,
) -> dict[str, Any]:
    """Complete a task, reporting a missing photo as a translated error.

    The integration cannot upload photos. The backend decides: the coordinator
    data can be minutes old, and the photo may have been added meanwhile.
    ``tasks`` (the coordinator data) only supplies the readable task name.
    """
    try:
        return await api.async_complete_task(task_key)
    except KamerplanterPhotoRequiredError as err:
        task = next((t for t in tasks or [] if t.get("key") == task_key), {})
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="photo_required",
            translation_placeholders={
                "task": str(task.get("_display_name") or task.get("name") or task_key)
            },
        ) from err


def run_water_balance(
    sites: Sequence[Mapping[str, Any]] | None, run_key: str
) -> tuple[Mapping[str, Any], Mapping[str, Any], list[Mapping[str, Any]]]:
    """Return a run's water balance, its record of today and the following days.

    All empty when the backend has no balance of today for the run. A record
    counts as today's only by its date: a look-ahead record computed earlier is
    a forecast, even once its day has come.
    """
    for site in sites or []:
        site_balance = site.get("water_balance") or {}
        today = site_balance.get("today")
        for run in site_balance.get("runs") or []:
            if run.get("run_key") != run_key or not today:
                continue
            days = sorted(run.get("days") or [], key=lambda d: d["demand_date"])
            for day in days:
                if day["demand_date"] == today and not day.get("is_lookahead"):
                    return run, day, [d for d in days if d["demand_date"] > today]
    return {}, {}, []
