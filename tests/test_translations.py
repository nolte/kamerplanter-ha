"""Translation key parity across strings.json, en.json and de.json (WP-11)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

_BASE = Path(__file__).resolve().parent.parent / "custom_components" / "kamerplanter"


def _load(name: str) -> dict[str, Any]:
    return json.loads((_BASE / name).read_text())


def _keys(obj: Any, prefix: str = "") -> set[str]:
    """Collect the full set of nested dict key paths."""
    keys: set[str] = set()
    if isinstance(obj, dict):
        for key, value in obj.items():
            path = f"{prefix}.{key}" if prefix else key
            keys.add(path)
            keys |= _keys(value, path)
    return keys


def test_en_matches_strings() -> None:
    """translations/en.json mirrors strings.json exactly."""
    assert _keys(_load("translations/en.json")) == _keys(_load("strings.json"))


def test_de_matches_strings() -> None:
    """translations/de.json mirrors strings.json exactly."""
    assert _keys(_load("translations/de.json")) == _keys(_load("strings.json"))


def test_config_abort_keys_present() -> None:
    """The behandelbare abort reasons carry human-readable strings."""
    abort = _load("strings.json")["config"]["abort"]
    for key in ("cannot_connect", "no_tenants", "reconfigure_successful"):
        assert key in abort


def test_config_unknown_error_present() -> None:
    """The generic fallback error is translatable."""
    assert "unknown" in _load("strings.json")["config"]["error"]


def test_forbidden_texts_are_translated() -> None:
    """The 403 texts exist and the repair issue names the tenant."""
    for name in ("strings.json", "translations/en.json", "translations/de.json"):
        texts = _load(name)
        assert "access_denied" in texts["config"]["error"]
        assert "{tenant}" in texts["issues"]["tenant_access_denied"]["description"]


def test_service_field_translations_complete() -> None:
    """fill_tank / water_channel expose all their service fields for translation."""
    services = _load("strings.json")["services"]
    fill_fields = set(services["fill_tank"]["fields"])
    assert {
        "tank_key",
        "target_ec_ms",
        "target_ph",
        "measured_ec_ms",
        "measured_ph",
        "notes",
    } <= fill_fields
    water_fields = set(services["water_channel"]["fields"])
    assert {
        "plant_key",
        "channel_id",
        "application_method",
        "measured_ec_ms",
        "measured_ph",
        "notes",
    } <= water_fields


def test_task_service_icons_present() -> None:
    """The three task services have dedicated icons."""
    icons = _load("icons.json")["services"]
    for key in ("start_task", "complete_task", "skip_task"):
        assert key in icons and "service" in icons[key]


def test_photo_required_error_is_translated() -> None:
    """The photo error names the task in every language."""
    for name in ("strings.json", "translations/en.json", "translations/de.json"):
        message = _load(name)["exceptions"]["photo_required"]["message"]
        assert "{task}" in message


_LANGUAGE_FILES = ("strings.json", "translations/en.json", "translations/de.json")


@pytest.mark.parametrize("name", _LANGUAGE_FILES)
def test_service_errors_are_translated(name) -> None:
    """Every service error exists with exactly the placeholders the code fills."""
    exceptions = _load(name)["exceptions"]
    expected: dict[str, set[str]] = {
        "adjustment_target_required": set(),
        "fill_tank_failed": {"tank", "error"},
        "water_channel_target_required": set(),
        "instance_not_resolved": set(),
        "water_volume_required": {"plant", "channel"},
        "water_channel_failed": {"plant", "error"},
        "confirm_care_forbidden": set(),
        "confirm_care_failed": {"notification", "error"},
        "confirm_care_not_due": {"due_date"},
        "confirm_care_target_required": set(),
        "confirm_care_target_conflict": set(),
        "confirm_care_needs_plant": {"fields"},
        "confirm_care_dismiss_needs_notification": set(),
        "confirm_care_unknown_plant_fields": {"fields"},
        "confirm_care_reminder_type_required": set(),
        "confirm_care_measurements_not_recorded": {"fields", "reminder_type"},
        "care_outcome_unknown": {"error"},
        "care_plant_other_instance": {"entry_id"},
        "care_plant_required": set(),
        "care_plant_not_found": {"target"},
        "plant_care_failed": {"plant", "error"},
        "task_not_a_suggestion": {"task"},
        "task_conflict": {"task", "error"},
        "task_not_closed": {"task", "error"},
        "task_not_found": {"task"},
        "task_action_unsupported": set(),
        "task_action_forbidden": set(),
        "task_undo_forbidden": {"task"},
        "task_outcome_unknown": {"task", "error"},
        "task_action_failed": {"task", "error"},
    }
    for key, placeholders in expected.items():
        message = exceptions[key]["message"]
        assert set(re.findall(r"{(\w+)}", message)) == placeholders


@pytest.mark.parametrize("name", _LANGUAGE_FILES)
def test_selector_options_are_translated(name) -> None:
    """Every option of a translated service selector has a label."""
    selectors = _load(name)["selector"]
    seen = set()
    for service in yaml.safe_load((_BASE / "services.yaml").read_text()).values():
        for field in service["fields"].values():
            select = field["selector"].get("select") or {}
            if key := select.get("translation_key"):
                seen.add(key)
                assert set(selectors[key]["options"]) == {
                    option["value"] for option in select["options"]
                }
    assert (
        seen
        == set(selectors)
        == {"care_action", "care_reminder_type", "application_method"}
    )


@pytest.mark.parametrize("name", _LANGUAGE_FILES)
def test_every_service_field_is_translated(name) -> None:
    """services.yaml and the texts name the same services and fields."""
    texts = _load(name)["services"]
    services = yaml.safe_load((_BASE / "services.yaml").read_text())
    for service in (
        "confirm_care",
        "snooze_care",
        "accept_task_suggestion",
        "dismiss_task_suggestion",
        "reopen_task",
    ):
        assert set(texts[service]["fields"]) == set(services[service]["fields"])
        assert service in _load("icons.json")["services"]


def test_skipped_care_is_labelled_as_dismissal() -> None:
    """The value stays ``skipped``, but the label must not promise a skip."""
    labels = {
        name: _load(name)["selector"]["care_action"]["options"]["skipped"]
        for name in _LANGUAGE_FILES
    }
    assert labels == {
        "strings.json": "Dismissed",
        "translations/en.json": "Dismissed",
        "translations/de.json": "Verworfen",
    }
