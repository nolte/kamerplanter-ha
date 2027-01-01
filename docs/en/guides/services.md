---
title: Services
audience:
  - ha-end-users
  - self-hosting-admin
content_mode: reference
track: user-docs
last_updated: 2027-01-01
---
# Services

The integration provides 12 services. Use these services in automations, scripts, and the developer console.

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

!!! info "If the dosages are unknown"
    If the integration could not read the current dosages of the location's run, the service fails with an error message. It then records no fill.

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

Confirms care you did, or dismisses the notification of a care reminder. There are two ways. Use exactly one per call:

- **By notification:** for action buttons in a notification on your phone.
- **By plant:** for any other automation, and for care you did early.

### By notification

```yaml
service: kamerplanter.confirm_care
data:
  notification_key: "notif_20260321_abc123"
  task_key: "task_20260321_abc123"
  action: confirmed
```

| Parameter | Required | Description |
|-----------|----------|------------|
| `notification_key` | Yes | Notification key |
| `task_key` | No | The value `data.task_key` of the notification event. With it the backend confirms exactly the announced reminder. Backends up to v0.6.1 do not send the value and ignore it |
| `action` | No | `confirmed` (default) confirms the care. `skipped` only dismisses the notification |
| `entry_id` | No | Config entry ID. Only needed with multiple instances |

!!! warning "Backends up to v0.6.1 send no key"
    Their `kamerplanter_notification` event has an empty `notification_key`. An automation then cannot confirm by notification. Confirm by plant instead.

!!! note "Own notifications only"
    The backend only finds notifications addressed to the account the API key belongs to. For a notification of another account you get a message that it was not found.

!!! note "Reminders that are not due yet"
    Backends newer than v0.6.1 refuse to confirm a reminder before its due day. The error message names the date. Did you do the care early? Then confirm it by plant.

!!! warning "`skipped` does not skip a task"
    With `skipped` the care task stays open and due. To really skip a task, use [`skip_task`](#kamerplanterskip_task). To postpone the care, use [`snooze_care`](#kamerplantersnooze_care).

!!! example "With actionable notification"
    See [Automations: Actionable Care Notification](automations.md#actionable-care-notification) for a complete example.

### By plant

```yaml
service: kamerplanter.confirm_care
data:
  entity_id: sensor.northern_lights_phase  # example ID, any entity of the plant
  reminder_type: watering
  volume_liters: 0.5
  notes: "Soil was very dry"
```

| Parameter | Required | Description |
|-----------|----------|------------|
| `device_id` | Yes* | Device of the plant |
| `entity_id` | Yes* | Any entity of the plant |
| `reminder_type` | Yes | Kind of care, see [Reminder types](#reminder-types) |
| `notes` | No | Free-text note |
| `volume_liters` | No | Watered volume in liters, above 0. Without it the backend logs 1 liter |
| `measured_ec` | No | Measured EC value (mS/cm) |
| `measured_ph` | No | Measured pH value, 0 to 14 |
| `entry_id` | No | Config entry ID. Not needed, the plant determines the instance |

*Provide either `device_id` or `entity_id`.

`volume_liters`, `measured_ec`, and `measured_ph` only apply to `watering` and `fertilizing`. With any other type the service fails with an error message.

Each call records the care again. If a care task of this type is due, the call completes it. A task that is not due yet stays open. If the connection fails during the call, check in Kamerplanter before you repeat it. The care may already be recorded.

!!! note "The notification on your phone"
    Confirming by plant closes the plant's reminder in Kamerplanter. The daily notification that Kamerplanter sent to Home Assistant is a separate entry and stays open. Dismiss it instead of confirming the same care again.

### Reminder types

`watering`, `fertilizing`, `repotting`, `pest_check`, `location_check`, `humidity_check`, `deadheading`, `tuber_dig`, `storage_check`, `spring_uncover`, `winter_protection`, `dormancy_health_check`, `quarter_climate_check`

---

## `kamerplanter.snooze_care`

Postpones a care reminder of a plant.

```yaml
service: kamerplanter.snooze_care
data:
  entity_id: sensor.northern_lights_phase  # example ID, any entity of the plant
  reminder_type: fertilizing
  snooze_days: 2
```

| Parameter | Required | Description |
|-----------|----------|------------|
| `device_id` | Yes* | Device of the plant |
| `entity_id` | Yes* | Any entity of the plant |
| `reminder_type` | Yes | Kind of care, see [Reminder types](#reminder-types) |
| `snooze_days` | No | 1 to 7 days. Default: 1 |
| `entry_id` | No | Config entry ID. Not needed, the plant determines the instance |

*Provide either `device_id` or `entity_id`.

!!! warning "Backends up to v0.6.1 do not move the task"
    They store the postponement, but the open care task keeps its date. Home Assistant then still shows it as due.

!!! note "Required role"
    To confirm or postpone care, the account of the API key needs at least the grower role in Kamerplanter.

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

## `kamerplanter.accept_task_suggestion`

Turns a task Kamerplanter suggests into an ordinary open task. It then appears in the to-do list and the calendar. The `task_key` of each suggestion is in the `suggestions` attribute of the [Task Suggestions sensor](entities.md#server-sensors).

```yaml
service: kamerplanter.accept_task_suggestion
data:
  # example ID; takes the suggestion due soonest
  task_key: "{{ state_attr('sensor.kamerplanter_task_suggestions', 'suggestions')[0].task_key }}"
```

| Parameter | Required | Description |
|-----------|----------|-------------|
| `task_key` | Yes | Key of the suggestion |
| `entry_id` | No | Target a specific instance (only needed with multiple instances) |

---

## `kamerplanter.dismiss_task_suggestion`

Closes a suggested task without doing it. Kamerplanter marks it as skipped.

```yaml
service: kamerplanter.dismiss_task_suggestion
data:
  task_key: "task_20260321_abc123"
  reason: "Rain is forecast for tomorrow"
```

| Parameter | Required | Description |
|-----------|----------|-------------|
| `task_key` | Yes | Key of the suggestion |
| `reason` | No | Why you dismiss it, up to 500 characters. Kamerplanter stores it as the note of the task |
| `entry_id` | No | Target a specific instance (only needed with multiple instances) |

---

## `kamerplanter.reopen_task`

Puts a completed or skipped task back to open. The integration only knows open tasks, so you have to supply the key yourself, for example from the [`kamerplanter_task_completed` event](entities.md#events). A dismissed suggestion comes back as a suggestion.

```yaml
service: kamerplanter.reopen_task
data:
  task_key: "task_20260321_abc123"
  undo: true
```

| Parameter | Required | Description |
|-----------|----------|-------------|
| `task_key` | Yes | Key of the closed task |
| `undo` | No | Also cancel the care entry the completion recorded (default: `false`) |
| `entry_id` | No | Target a specific instance (only needed with multiple instances) |

!!! note "Who may do this"
    These three services need at least the grower role in Kamerplanter. With `undo: true` the account that completed the task has ten minutes; an account with the lead role can undo at any time.

---

## `kamerplanter.refresh_data`

Forces a re-poll of all six coordinators. Use it after manual changes in the Kamerplanter backend.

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
