---
title: Entities
audience:
  - ha-end-users
  - self-hosting-admin
content_mode: reference
track: user-docs
last_updated: 2027-01-01
---
# Entities

The integration creates entities for you. You get one set per selected plant, location, and tank. Each entity belongs to one of the [6 coordinators](../development/architecture.md#coordinators-coordinatorpy). It refreshes on that coordinator's polling schedule.

!!! note "Entity IDs are examples"
    Home Assistant builds entity IDs from the device name and the entity name in your HA language. Your IDs therefore differ from the examples. The tables therefore give the entity name as an English Home Assistant shows it, and its language-independent key (`translation_key`). You find the real ID under **Settings** > **Devices & Services** > **Kamerplanter** on the device in question.

    Example: the plant "Northern Lights" gets the entity `sensor.northern_lights_growth_phase` in an English Home Assistant and `sensor.northern_lights_wachstumsphase` in a German one.

---

## Plant Sensors

**Per plant instance** (Plant Coordinator):

| Entity (name in HA) | Key | Description | Example |
|--------|-----|------------|---------|
| Growth Phase | `phase` | Current growth phase | `flowering` |
| Days in Phase | `days_in_phase` | Days in current phase | `14` |
| Nutrient Plan | `nutrient_plan` | Name of the assigned nutrient plan | `Bloom Week 3` |
| Phase Timeline | `phase_timeline` | Phase progression with attributes | see [Templates](automations.md#accessing-phase-attributes-via-jinja2-templates) |
| Next Phase | `next_phase` | Successor as the backend resolves it; when it names none, the next phase of the nutrient plan | `ripening` |
| Days Until Watering | `days_until_watering` | Days until next watering | `2` |
| Active Channels | `active_channels` | Number of active nutrient channels | `2` |
| *Name of the channel* | `channel_mix` | Fertilizers in the channel. Attributes: amount per fertilizer (ml/L), `current_week`, `volume_liters` | `3` |

!!! info "Phase enum"
    The state of `phase`, `phase_timeline`, and `next_phase` is always the phase slug of the backend. Home Assistant shows the translated name for it (such as "Flowering" for `flowering`). In automations and templates you test the slug. Common values:

    - `germination`
    - `seedling`
    - `vegetative`
    - `flowering`
    - `ripening`
    - `harvest`
    - `dormancy`
    - `flushing`
    - `drying`
    - `curing`
    - `juvenile`
    - `climbing`
    - `mature`
    - `senescence`
    - `leaf_phase`
    - `short_day_induction`

!!! info "What `current_week` means"
    `current_week` is the week of the nutrient plan that the dosages apply to. The backend derives it from the current phase, just as in the Kamerplanter web UI. For plans that follow the calendar year, it is the calendar week. If no entry of the plan applies, the attribute is missing and the state is `0`.

    Kamerplanter up to 0.6.1 does not derive the week itself. The integration then counts it from the start of the phase. The integration notices a backend upgrade within a day; reload it if you do not want to wait.

    If the week cannot be read, the channel keeps its last values. At a run or location without earlier values, its state is `unknown`.

!!! info "Where the watering date comes from"
    The integration does not compute the date itself. It takes it from the backend:

    1. If the plant has an open watering reminder, its due day applies (`source: care_task`).
    2. Otherwise the next date from the watering schedule of the plant's active run applies (`source: run_schedule`).
    3. If neither exists, the state is `unknown`.

    A negative value means the date has passed.

    Attributes: `next_watering_date`, `last_watered` (last confirmed watering), `interval_days`, `source`. If the backend deferred the watering, for example because of rain, `watering_deferred`, `watering_original_due_date`, `watering_rain_mm`, and `watering_rain_day` show it.

---

## Run Sensors

**Per planting run** (Run Coordinator):

| Entity (name in HA) | Key | Description | Example |
|--------|-----|------------|---------|
| Status | `run_status` | Run status | `active` |
| Plant Count | `plant_count` | Number of plants in run | `6` |
| Nutrient Plan | `nutrient_plan` | Run's nutrient plan | `Grow Master` |
| Phase Timeline | `phase_timeline` | Phase most plants of the run are in, with the phase progression | Attributes per phase |
| Next Phase | `next_phase` | Next phase | `flowering` |
| Days Until Watering | `days_until_watering` | Days until the next date in the run's watering schedule. Attributes: `next_watering_date`, `channels` (next date per channel) | `1` |
| *Name of the channel* | `channel_mix` | Fertilizers in the channel. Attributes: amount per fertilizer (ml/L), `current_week`, `volume_liters` | `3` |

**Per planting run with a water balance** (Weather Coordinator):

| Entity (name in HA) | Key | Description | Example |
|--------|-----|------------|---------|
| Net Irrigation Demand Today | `net_irrigation_demand` | Water the run still needs today (mm). Attributes: `date`, `balance_tier`, `fallback_reason`, `capacity_mm`, `store_start_mm`, `store_end_mm`, `et0_mm`, `etc_mm`, `lookahead` | `4.5` |
| Recommended Irrigation Volume Today | `recommended_irrigation_volume` | The same demand as an amount of water for the area (L). Attributes: `date`, `lookahead` | `9.0` |

!!! info "When a run has a water balance"
    Kamerplanter (0.6.0 or later) computes the balance after it fetches the weather, for active runs at outdoor, greenhouse, and balcony sites with coordinates. The two sensors appear once the backend has computed a balance for the run. Other runs do not get them.

    The balance belongs to a UTC calendar day. Until the computation of a new day has run, both sensors are `unknown`. The same applies if the balance cannot be read.

    `lookahead` lists the following days with their value. Runs in containers or without soil data (`balance_tier: fallback`) have no look-ahead, and their `capacity_mm` and `store_*_mm` attributes are empty.

    The volume refers to the area of the location. If you have not entered an area in Kamerplanter, it applies to 1 m².

!!! info "Runs created later"
    The sensors in the first table are created when the integration loads, except for the channels. If you create a run later or reactivate a finished one, reload the integration under **Settings** > **Devices & Services** > **Kamerplanter** to get them. The sensors of the channels and the water balance appear without a reload.

!!! tip "Run-specific attributes"
    Runs expose extra attributes on the `phase_timeline` sensor:

    - `phase_week`
    - `phase_progress_pct`
    - `remaining_days`
    - `all_phases` (number of plants per phase)
    - `total_plant_count`
    - `dominant_phase_count` (plants in the phase shown)

!!! info "When plants are in different phases"
    The state is the phase most plants of the run are in. Progress and next phase refer to that phase. If its start is not known, the progress is missing. If the run contains several species, next phase, overall week, and days to harvest follow the species that is in this phase. If several are, the one with the most plants counts. A planned run has no plant counts yet. The same applies to the run shown at a location.

!!! info "Phases are slugs"
    For runs and locations too, the state and the attribute names of the phase progression are phase slugs (`vegetative`), not display names. Home Assistant translates them in the UI.

---

## Location Sensors

**Per location** (Location Coordinator):

| Entity (name in HA) | Key | Description | Example |
|--------|-----|------------|---------|
| Location Type | `location_type` | Location type | `tent` |
| Active Runs | `active_runs` | Number of active runs | `1` |
| Active Plants | `active_plants` | Number of active plants | `4` |
| Growth Phase | `phase` | Phase most plants of the active run are in. Attributes: `all_phases`, `total_plant_count`, `dominant_phase_count` | `vegetative` |
| Days in Phase | `days_in_phase` | Days in current phase | `21` |
| Nutrient Plan | `nutrient_plan` | Run's nutrient plan | `Veg Standard` |
| Next Phase | `next_phase` | Next phase | `flowering` |
| Phase Timeline | `phase_timeline` | Phase progression of the active run | Attributes per phase |
| *Name of the channel* | `channel_mix` | Fertilizers in the channel. Attributes: amount per fertilizer (ml/L), `current_week`, `volume_liters` | `3` |

The sensors from "Growth Phase" onward exist only for locations with an active run.

---

## Tank Sensors

**Per tank** (Location Coordinator):

| Entity (name in HA) | Key | Description | Example |
|--------|-----|------------|---------|
| Tank Info | `tank_info` | Name of the tank. Attributes: `last_fill_at`, `fill_age_days`, `last_fill_type`, `volume_liters`, `tank_type` | `Main Tank` |
| Volume | `tank_volume` | Capacity of the tank (L) | `45.0` |
| Next Maintenance | `next_maintenance` | Earliest date of the tank's active maintenance schedules. Attributes: `maintenance_type`, `status`, `days_until`, `priority`, `never_performed` | `2026-05-05T09:00:00+00:00` |

!!! info "Overdue and never performed"
    If a maintenance step is overdue, the date is in the past and `status` is `overdue`.

    A step nobody ever performed has no date. The `never_performed` attribute lists these steps, even while another step sets the state. If no step has a date, the state is `unknown`.

    If the dates cannot be read, the sensor is `unavailable`.

---

## Site Sensors

**Per site** (Weather Coordinator):

| Entity (name in HA) | Key | Description | Example |
|--------|-----|------------|---------|
| Measured Rain Yesterday | `rain_yesterday` | Measured rain of the site's last completed day (mm). Attributes: `date`, `source`, `forecast_mm` (the amount that had been forecast) | `3.4` |

Without a measurement, the state is `unknown`, not `0`. The sensor exists only for sites with coordinates and needs Kamerplanter 0.6.0 or later.

---

## IPM Sensors (Integrated Pest Management)

**Per plant** (IPM Coordinator):

| Entity (name in HA) | Key | Description | Example |
|--------|-----|------------|---------|
| Pest Pressure | `pest_pressure` | Pest pressure (enum: `none`, `low`, `medium`, `high`, `critical`) | `low` |
| Harvest Waiting Period | `karenz_remaining` | Remaining waiting period until harvest (days) | `3` |
| Days Since Inspection | `last_inspection_days` | Days since last inspection | `5` |

!!! info "Unknown instead of safe"
    If the integration cannot read the IPM data of a plant, pest pressure, safe to harvest, and pest alert are `unknown`. They then do not misreport "no pests" or "safe to harvest".

---

## Server Sensors

| Entity (name in HA) | Key | Description | Example |
|--------|-----|------------|---------|
| Tasks Due Today | `tasks_due_today` | Tasks due today | `3` |
| Tasks Overdue | `tasks_overdue` | Overdue tasks | `1` |
| Task Suggestions | `task_suggestions` | Tasks Kamerplanter suggests and you have not decided on yet. Attribute: `suggestions` (see below) | `2` |
| Next Watering | `next_watering` | Plant with the next watering task due. The date is in the `due_date` attribute | `Monstera` |

!!! info "Which tasks count"
    The integration reads all open tasks: those not yet started and those already started. Suggestions you have not accepted yet do not count. A task is overdue from the day after its due day; the sensors turn at the first poll of that day.

!!! info "Language of the tasks"
    If Home Assistant runs in German, task names and instructions appear in German where Kamerplanter has a German text. Otherwise the default text appears. Care reminders ("watering", "pest_check") have no German text and stay English. After a language change the texts switch with the next poll.

!!! info "Task suggestions"
    Kamerplanter can suggest tasks. They appear only in the Task Suggestions sensor, not in the to-do list, the calendar, the other task sensors, or the care card. The `suggestions` attribute lists up to 20 of them, the ones due soonest first. Each has a `task_key`, `title` (shortened to 120 characters), `plant_name` (60), `reason` (200), and `due_date` (the calendar day). Accept or dismiss them with the services [`accept_task_suggestion`](services.md#kamerplanteraccept_task_suggestion) and [`dismiss_task_suggestion`](services.md#kamerplanterdismiss_task_suggestion).

---

## Binary Sensors

| Entity (name in HA) | Key | Description | Coordinator |
|--------|-----|------------|-------------|
| Needs Attention | `needs_attention` | Plant has overdue tasks. Every active plant has this sensor | Task |
| Needs Attention | `needs_attention` | Location or one of its plants has overdue tasks | Task |
| Care Overdue | `care_overdue` | At least one task is overdue (attribute: `overdue_count`) | Task |
| Safe to Harvest | `harvest_safe` | Harvest safe (waiting period elapsed) | IPM |
| Pest Alert | `pest_alert` | Pest pressure `high` or `critical` | IPM |
| Problem | `tank_problem` | Kamerplanter reports at least one alert for the tank | Location |
| Frost Forecast | `frost_forecast` | Per-site frost warning from the weather forecast | Weather |

!!! info "What the tank problem sensor shows"
    Attributes: `highest_severity` (`medium`, `high` or `critical`) and `alerts`, the list of alerts with `type`, `severity`, `message` and `value`. The alerts cover, for example, pH, EC, temperature, oxygen, fill level, algae risk and the age of the solution.

    Kamerplanter checks the latest stored state of the tank, not live sensor values. As long as no state is stored, there are no alerts and the sensor is `off`. Kamerplanter stores a state when you record one, when you record a fill with a measured pH or EC, or from sensors linked to the tank.

    If the alerts cannot be read, the sensor is `unavailable`. It then does not misreport "no problem".

!!! info "Frost forecast states and attributes"
    The frost sensor is `on` when frost is expected within the forecast horizon. It stays `unknown` when the backend has no forecast source for the site (no coordinates, or weather disabled) — instead of misreporting "no frost". Attributes: `min_temperature`, `expected_date`, `source`.

!!! example "Use in automations"
    ```yaml
    trigger:
      - platform: state
        entity_id: binary_sensor.kamerplanter_care_overdue  # example ID
        to: "on"
    action:
      - service: notify.mobile_app_phone
        data:
          title: "Care overdue!"
          message: "At least one care task is overdue."
    ```

---

## Calendar, Todo, Button

| Entity (name in HA) | Platform | Description | Coordinator |
|--------|----------|------------|-------------|
| Growth Phases | `calendar` | Growth phases as multi-day events | Plant |
| Tasks | `calendar` | Pending tasks with due dates | Task |
| Tasks | `todo` | Task list — checking off marks tasks as done in the backend | Task |
| Refresh All Data | `button` | Manual refresh of all coordinators | — |

!!! tip "Todo sync"
    When you check off a task in the HA todo list, the integration marks it as done in the Kamerplanter backend. This also fires a `kamerplanter_task_completed` event.

!!! warning "Tasks that require a photo"
    If a task requires a photo, Home Assistant cannot complete it. You then get an error message and complete the task in Kamerplanter.

---

## Events

The integration fires three events that you can use as triggers in automations:

| Event | Description | Data |
|-------|------------|------|
| `kamerplanter_task_completed` | Task checked off via todo entity | `entry_id`, `task_key` |
| `kamerplanter_ipm_alert` | Pest pressure of a plant rises to an alert level (IPM — Integrated Pest Management) | `plant_key`, `plant_name`, `pressure_level`, `detected_pest_keys` |
| `kamerplanter_data_refreshed` | Manual refresh via button | `entry_id`, `timestamp` |

A fourth event does not come from the integration but directly from the Kamerplanter backend: `kamerplanter_notification`. The backend fires it for every notification when its Home Assistant channel is set up. The data holds `notification_key`, `type`, `title`, `body`, `urgency` and `data`.

There are no separate events for phase changes, due tasks, tank, harvest or weather messages. Use a state trigger on the matching sensor instead.

!!! example "Event as trigger"
    ```yaml
    trigger:
      - platform: event
        event_type: kamerplanter_ipm_alert
    condition:
      - condition: template
        value_template: "{{ trigger.event.data.pressure_level == 'critical' }}"
    ```
