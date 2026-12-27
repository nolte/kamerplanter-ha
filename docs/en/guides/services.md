---
title: Services
audience:
  - ha-end-users
  - self-hosting-admin
content_mode: reference
track: user-docs
last_updated: 2026-12-27
---
# Services

The integration provides 8 services. Use these services in automations, scripts, and the developer console.

!!! note "Entity IDs are examples"
    Home Assistant builds entity IDs from the device name and the entity name in your HA language. Your IDs therefore differ from the examples. Pick the entity in the developer console instead of typing the ID.

---

## `kamerplanter.fill_tank`

Records a tank fill event. The service resolves current dosages from the nutrient plan.

```yaml
service: kamerplanter.fill_tank
data:
  entity_id: sensor.main_tank_tank_info  # example ID
  fill_type: full_change
  measured_ec_ms: 1.8
  measured_ph: 6.2
  notes: "Bloom Week 5 Mix"
```

| Parameter | Required | Description |
|-----------|----------|------------|
| `entity_id` | Yes | Tank info sensor |
| `fill_type` | No | `full_change` (default), `top_up`, or `adjustment` |
| `volume_liters` | No | Fill volume in liters |
| `target_ec_ms` | No | Target EC value (mS/cm) of an adjustment |
| `target_ph` | No | Target pH value of an adjustment |
| `measured_ec_ms` | No | Measured EC (electrical conductivity) value (mS/cm) |
| `measured_ph` | No | Measured pH value |
| `notes` | No | Free-text note for the fill event |

!!! info "An adjustment needs a target"
    With `fill_type: adjustment` you must pass `target_ec_ms` or `target_ph`. Without a target the service fails with an error message.

---

## `kamerplanter.water_channel`

Records a watering event for a delivery channel. The service resolves dosages and volume from the nutrient plan.

```yaml
service: kamerplanter.water_channel
data:
  entity_id: sensor.northern_lights_drip_a  # example ID
  volume_liters: 2.5
  application_method: drench
  measured_ec_ms: 1.6
  measured_ph: 6.0
  notes: "Light runoff"
```

| Parameter | Required | Description |
|-----------|----------|------------|
| `entity_id` | Yes | Channel mix sensor |
| `volume_liters` | No | Watering volume in liters. Defaults to the volume from the nutrient plan |
| `application_method` | No | `drench`, `foliar`, `fertigation`, `top_dress`, or `any`. Defaults to the channel's own method, or `drench` when the channel is unknown |
| `measured_ec_ms` | No | Measured EC value (mS/cm) |
| `measured_ph` | No | Measured pH value |
| `notes` | No | Free-text note for the watering event |

!!! tip "Application method"
    The application method affects how the backend calculates fertilizer amounts. Use `drench` for normal watering. Use `foliar` for foliar feeding.

!!! warning "The plan defines a volume for drench and foliar only"
    The nutrient plan defines a volume only for `drench` and `foliar` channels. For `fertigation` and `top_dress` you must pass `volume_liters`. Without a volume the service fails with an error message.

---

## `kamerplanter.confirm_care`

Confirms a care reminder or dismisses its notification. It targets actionable notifications via the HA Companion App.

!!! info "Actionable notifications"
    These are interactive notifications with response buttons. You tap an action directly in the notification.

```yaml
service: kamerplanter.confirm_care
data:
  notification_key: "notif_20260321_abc123"
  action: confirmed
```

| Parameter | Required | Description |
|-----------|----------|------------|
| `notification_key` | Yes | Notification key |
| `action` | No | `confirmed` (default) confirms the care. `skipped` only dismisses the notification |

!!! note "Own notifications only"
    The backend only finds notifications addressed to the account the API key belongs to. For a notification of another account you get a message that it was not found.

!!! warning "`skipped` does not skip a task"
    With `skipped` the care task stays open and due. To really skip a task, use [`skip_task`](#kamerplanterskip_task).

!!! example "With actionable notification"
    See [Automations: Actionable Care Notification](automations.md#actionable-care-notification) for a complete example.

---

## `kamerplanter.start_task`

Marks a Kamerplanter task as started (moves it out of the "not started" state). Usable from the care card and from automations. Target the task by its `task_key` or by an entity that exposes a `task_key` attribute.

```yaml
service: kamerplanter.start_task
data:
  task_key: "task_20260321_abc123"
```

| Parameter | Required | Description |
|-----------|----------|-------------|
| `task_key` | Yes* | Direct key of the task |
| `entity_id` | Yes* | An entity that carries a `task_key` attribute |
| `entry_id` | No | Target a specific instance (only needed with multiple instances) |

*Provide either `task_key` or `entity_id`.

---

## `kamerplanter.complete_task`

Marks a Kamerplanter task as completed. Same parameters as [`start_task`](#kamerplanterstart_task).

```yaml
service: kamerplanter.complete_task
data:
  entity_id: sensor.kamerplanter_next_watering  # example ID, entity with a `task_key` attribute
```

!!! warning "Tasks that require a photo"
    If a task requires a photo, the service fails with an error message. Home Assistant cannot upload a photo. Complete the task in Kamerplanter then.

---

## `kamerplanter.skip_task`

Marks a Kamerplanter task as skipped. Same parameters as [`start_task`](#kamerplanterstart_task).

```yaml
service: kamerplanter.skip_task
data:
  task_key: "task_20260321_abc123"
```

---

## `kamerplanter.refresh_data`

Forces a re-poll of all seven coordinators. Use it after manual changes in the Kamerplanter backend.

```yaml
service: kamerplanter.refresh_data
```

---

## `kamerplanter.clear_cache`

Clears the coordinator cache. This forces a full rebuild of all data from the backend.

```yaml
service: kamerplanter.clear_cache
```

!!! warning "Cache clearing"
    This service removes all cached data and reloads everything from the backend. Only use it for data issues. In normal operation, `refresh_data` is sufficient.
