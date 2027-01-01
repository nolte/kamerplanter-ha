---
title: Automations
audience:
  - ha-end-users
content_mode: how-to
track: user-docs
last_updated: 2027-01-01
---
# Automations

Kamerplanter entities work right in your HA automations. Here are some proven examples.

!!! note "Prerequisite"
    These examples assume you already know the basics of HA automations. If you're new to them, start with the [HA automation docs](https://www.home-assistant.io/docs/automation/).

!!! note "Entity IDs are examples"
    Home Assistant builds entity IDs from the device name and the entity name in your HA language. Your IDs therefore differ from the examples. The examples assume a plant "Northern Lights", a tank "Main Tank", and an English Home Assistant. Replace the IDs with your own. Which entities exist is listed under [Entities](entities.md).

---

## Phase Change: Switch Light Schedule

Kamerplanter reports a phase change to "flowering". This automation then switches the light schedule to 12/12:

```yaml
alias: "KP: Flowering Start - 12/12 Light"
trigger:
  - platform: state
    entity_id: sensor.northern_lights_growth_phase
    to: "flowering"
action:
  - service: automation.turn_off
    target:
      entity_id: automation.light_18_6_veg
  - service: automation.turn_on
    target:
      entity_id: automation.light_12_12_bloom
  - service: notify.mobile_app_phone
    data:
      title: "Kamerplanter: Flowering started"
      message: "Northern Lights entering flowering. Light switched to 12/12."
```

---

## Pest Monitoring (IPM)

The IPM module (Integrated Pest Management) rates pest pressure per plant. When the alert fires, Home Assistant sends a notification:

```yaml
alias: "KP: Pest alert"
trigger:
  - platform: state
    entity_id: binary_sensor.northern_lights_pest_alert
    to: "on"
action:
  - service: notify.mobile_app_phone
    data:
      title: "Pest pressure detected"
      message: >
        Northern Lights: pest pressure
        {{ states('sensor.northern_lights_pest_pressure') }}.
        Last inspection
        {{ states('sensor.northern_lights_days_since_inspection') }} days ago.
```

!!! tip "Check harvest safety"
    The "Safe to Harvest" binary sensor (`harvest_safe`) shows whether the pre-harvest interval has elapsed. The "Harvest Waiting Period" sensor (`karenz_remaining`) reports the remaining days.

---

## Refill Tank

The integration knows the age of the nutrient solution, not the fill level. The `fill_age_days` attribute of the tank info sensor counts the days since the last fill event. This automation reminds you after 14 days:

```yaml
alias: "KP: Refill tank"
trigger:
  - platform: numeric_state
    entity_id: sensor.main_tank_tank_info
    attribute: fill_age_days
    above: 14
action:
  - service: notify.mobile_app_phone
    data:
      title: "Renew the nutrient solution!"
      message: >
        Last fill
        {{ state_attr('sensor.main_tank_tank_info', 'fill_age_days') }} days ago.
        Refill now and record the fill event.
```

!!! tip "Record the fill event"
    Record the refill with the [`kamerplanter.fill_tank`](services.md#kamerplanterfill_tank) service — Kamerplanter then updates EC, pH, and solution age.

---

## Actionable Care Notification

Care reminders with action buttons directly in the notification — Done or Dismiss. The `kamerplanter_notification` event is fired by the Kamerplanter backend when its Home Assistant channel is set up. This example needs a backend newer than v0.6.1, because older ones send the event without a notification key:

```yaml
alias: "KP: Care Reminder"
mode: parallel
trigger:
  - platform: event
    event_type: kamerplanter_notification
condition:
  - condition: template
    value_template: "{{ trigger.event.data.type.startswith('care.') }}"
action:
  - variables:
      keys: "{{ trigger.event.data.notification_key }}|{{ trigger.event.data.data.task_key | default('', true) }}"
  - service: notify.mobile_app_phone
    data:
      title: "{{ trigger.event.data.title }}"
      message: "{{ trigger.event.data.body }}"
      data:
        actions:
          - action: "CONFIRM_CARE|{{ keys }}"
            title: "Done"
          - action: "SKIP_CARE|{{ keys }}"
            title: "Dismiss"
```

A second automation handles the tap. It reads both keys from the button and calls [`kamerplanter.confirm_care`](services.md#kamerplanterconfirm_care):

```yaml
alias: "KP: Care Reminder Response"
mode: parallel
trigger:
  - platform: event
    event_type: mobile_app_notification_action
condition:
  - condition: template
    value_template: "{{ trigger.event.data.action.startswith(('CONFIRM_CARE|', 'SKIP_CARE|')) }}"
action:
  - service: kamerplanter.confirm_care
    data:
      notification_key: "{{ trigger.event.data.action.split('|')[1] }}"
      task_key: "{{ trigger.event.data.action.split('|')[2] }}"
      action: "{{ 'confirmed' if trigger.event.data.action.startswith('CONFIRM') else 'skipped' }}"
```

!!! info "Actionable notifications"
    The action buttons work with the HA Companion App. If the service fails, for example because the reminder is not due yet, you find the reason in the trace of the second automation. You get no message on your phone.

!!! warning "The push sent by Kamerplanter itself is not enough"
    With mobile push enabled in its Home Assistant channel, the backend sends its own message to your phone. Its "Done" button does not say which notification it belongs to, and the integration does not react to it. So you need both automations. Disable mobile push in the channel to avoid getting each reminder twice.

!!! note "Several plants due"
    If at least two plants are due, backends newer than v0.6.1 send one summary instead of single reminders. Its event is `kamerplanter_care_summary`. Each entry in `data.reminders` has its own `notification_key` and `task_key`. Disable batching in the channel if you want single reminders with buttons.

---

## Watering Reminder

Use the `days_until_watering` sensor to get timely reminders:

```yaml
alias: "KP: Water tomorrow"
trigger:
  - platform: numeric_state
    entity_id: sensor.northern_lights_days_until_watering
    below: 2
action:
  - service: notify.mobile_app_phone
    data:
      title: "Watering due soon"
      message: >
        {{ state_attr('sensor.northern_lights_days_until_watering', 'friendly_name') }}:
        Next watering on
        {{ state_attr('sensor.northern_lights_days_until_watering', 'next_watering_date') }}
```

!!! info "No date, no trigger"
    If the backend knows no watering date for the plant, the sensor is `unknown`. The automation then does not fire. Where the date comes from is described under [Entities](entities.md#plant-sensors).

---

## Accessing Phase Attributes via Jinja2 Templates

The `phase_timeline` and `phase` sensors provide structured attributes that Jinja2 templates can combine. The phases are always named like the backend slug (`flowering`), not like the translated display name.

### Retrieve Current Phase Details

```yaml
# Days in current phase (dynamic)
{{ state_attr('sensor.northern_lights_phase_timeline',
              states('sensor.northern_lights_growth_phase')).days }}

# Start date of current phase
{{ state_attr('sensor.northern_lights_phase_timeline',
              states('sensor.northern_lights_growth_phase')).started }}

# Status of current phase (current/completed)
{{ state_attr('sensor.northern_lights_phase_timeline',
              states('sensor.northern_lights_growth_phase')).status }}
```

### Query a Specific Phase Directly

```yaml
# When did the vegetative phase start?
{{ state_attr('sensor.northern_lights_phase_timeline', 'vegetative').started }}

# How many days did germination last?
{{ state_attr('sensor.northern_lights_phase_timeline', 'germination').days }}
```

### Markdown Card with Phase Info

```yaml
type: markdown
content: >
  **{{ states('sensor.northern_lights_growth_phase') | title }}** for
  {{ state_attr('sensor.northern_lights_phase_timeline',
                 states('sensor.northern_lights_growth_phase')).days }} days
  (started: {{ state_attr('sensor.northern_lights_phase_timeline',
                           states('sensor.northern_lights_growth_phase')).started }})

  Next phase: **{{ states('sensor.northern_lights_next_phase') | default('--') }}**
```

!!! tip "General attribute access pattern"
    The state of the `phase_timeline` sensor is itself the slug of the current phase. The pattern `state_attr(X, states(X))` with the ID of your `phase_timeline` sensor as `X` therefore works for plants, planting runs, and locations. Runs expose extra attributes:

    - `phase_week`
    - `phase_progress_pct`
    - `remaining_days`
