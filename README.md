<p align="center">
  <img src="https://raw.githubusercontent.com/nolte/kamerplanter-ha/main/docs/assets/images/banner-ha-integration.png" alt="Kamerplanter Home Assistant Integration" />
</p>

# Kamerplanter Home Assistant Integration

[![CI](https://github.com/nolte/kamerplanter-ha/actions/workflows/ci.yml/badge.svg)](https://github.com/nolte/kamerplanter-ha/actions/workflows/ci.yml)
[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/)
[![HA Version](https://img.shields.io/badge/HA-2024.1.0+-blue.svg)](https://www.home-assistant.io/)

Custom Integration for [Home Assistant](https://www.home-assistant.io/) to connect your [Kamerplanter](https://github.com/nolte/kamerplanter) plant management system.

## Purpose

Kamerplanter manages plants, nutrient plans, tanks, and care tasks in its own backend. That data stays in a separate web app and never reaches the Home Assistant instance where you already run your home automations. This integration closes that gap.

- **For Home Assistant end users who grow plants:** it surfaces plant phases, nutrient dosages, tank levels, and care tasks as native HA entities, services, and Lovelace cards, so you can build dashboards and automations against your grow without leaving Home Assistant.
- **For the self-hosting administrator** who runs both Home Assistant and a Kamerplanter backend: it connects the two over the backend REST API through a guided config flow, with backend URL, API key, tenant selection, and tunable polling intervals.
- It keeps the two systems in sync by polling the backend, so HA reflects current plant, tank, and task state without manual export.

Integration and card maintainers are a secondary audience; their development setup, architecture, and contribution guidance live under `docs/`.

## Features

- **Plant monitoring** — growth phases, days in phase, next phase predictions, nutrient plan assignments
- **Nutrient dosages** — per-channel mixing ratios (ml/L) as sensor attributes, ready for dashboard cards
- **Tank management** — fill events, solution age, EC (electrical conductivity)/pH tracking via HA services
- **Location overview** — active runs and plant counts per tent, room, or bed
- **Task tracking** — todo list entity, overdue counts, calendar events for phases and tasks
- **Care reminders** — binary sensors for overdue care, events for actionable notifications
- **Frost warning** — proactive per-site frost forecast as a binary sensor
- **5 custom Lovelace cards** — plant card, mix card, tank card, care card, houseplant card (auto-registered)
- **Services** — fill tank, water channel, confirm care, start/complete/skip task, refresh data, clear cache

## Installation

### HACS (recommended)

1. Open HACS in Home Assistant
2. Click the three dots (top right) and select **Custom repositories**
3. Add `https://github.com/nolte/kamerplanter-ha` with category **Integration**
4. Search for **Kamerplanter** and click **Download**
5. Restart Home Assistant

### Manual

1. Download the [latest release](https://github.com/nolte/kamerplanter-ha/releases/latest)
2. Extract and copy `custom_components/kamerplanter/` to your Home Assistant `config/custom_components/` directory
3. Restart Home Assistant

## Setup

1. Go to **Settings > Devices & Services > Add Integration > Kamerplanter**
2. Enter the URL of your Kamerplanter instance (for example `http://kamerplanter-backend:8000`)
3. Enter your API key (format `kp_...`) — optional in Light Mode
4. Select your tenant (auto-selected if only one exists)

### Polling intervals

Configurable under **Settings > Devices & Services > Kamerplanter > Configure**:

| Option | Default | Minimum | Description |
|--------|---------|---------|-------------|
| Plants | 300s | 120s | Plant instances, phases, dosages (also drives the run coordinator) |
| Locations | 300s | 120s | Sites, tanks (fills, alerts, maintenance), runs |
| Tasks | 300s | 120s | Open tasks (pending and started), including the overdue ones |
| IPM (Integrated Pest Management) | 120s | 60s | Pest pressure, harvest waiting period, inspection |
| Weather | 1800s | 600s | Per-site frost forecast and water balance |

## Entities

### Sensors

Home Assistant builds entity IDs from the device name and the entity name in your HA language, so your IDs differ from any example. The lists below therefore give the language-independent key (`translation_key`) of each entity; the IDs in the YAML examples further down are examples for an English Home Assistant. Example: the plant "Northern Lights" gets `sensor.northern_lights_growth_phase` in English and `sensor.northern_lights_wachstumsphase` in German.

**Per plant instance:**
`phase`, `days_in_phase`, `nutrient_plan`, `phase_timeline`, `next_phase`, `active_channels`, `days_until_watering`, `channel_mix` (one per channel), `pest_pressure`, `karenz_remaining`, `last_inspection_days`

**Per planting run:**
`run_status`, `plant_count`, `nutrient_plan`, `phase_timeline`, `next_phase`, `days_until_watering`, `channel_mix` (one per channel); with a water balance also `net_irrigation_demand`, `recommended_irrigation_volume`

**Per location:**
`location_type`, `active_runs`, `active_plants`; with an active run also `phase`, `days_in_phase`, `nutrient_plan`, `next_phase`, `phase_timeline`, `channel_mix` (one per channel)

**Per tank:**
`tank_info`, `tank_volume` (capacity), `next_maintenance`

**Per site:**
`rain_yesterday` (measured)

**Server:**
`tasks_due_today`, `tasks_overdue`, `task_suggestions`, `next_watering`

Task names and instructions appear in German if Home Assistant runs in German and Kamerplanter has a German text; care reminders stay English.

### Binary sensors

| Entity (key) | Description |
|--------|-------------|
| `needs_attention` (per plant) | Plant has overdue tasks |
| `needs_attention` (per location) | Location or one of its plants has overdue tasks |
| `care_overdue` (server) | At least one task is overdue (attribute: `overdue_count`) |
| `harvest_safe` (per plant) | Harvest waiting period elapsed — safe to harvest |
| `pest_alert` (per plant) | Pest pressure `high` or `critical` |
| `tank_problem` (per tank) | Kamerplanter reports an alert for the tank's latest stored state (attributes: `alerts`, `highest_severity`) |
| `frost_forecast` (per site) | Per-site frost warning from the weather forecast |

### Calendar, Todo, Button

| Entity (key) | Description |
|--------|-------------|
| `phases` (calendar) | Growth phases as multi-day events |
| `tasks` (calendar) | Pending tasks with due dates |
| `tasks` (todo) | Task list — checking off marks tasks as done in the backend |
| `refresh_all` (button) | Manual refresh of all coordinators |

## Services

### `kamerplanter.fill_tank`

Records a tank fill event. Automatically resolves current dosages from the nutrient plan.

```yaml
service: kamerplanter.fill_tank
data:
  entity_id: sensor.main_tank_tank_info  # example ID
  fill_type: full_change
  measured_ec_ms: 1.8
  measured_ph: 6.2
```

### `kamerplanter.water_channel`

Records a watering event for a delivery channel. Resolves the dosages from the nutrient plan; without `volume_liters` it uses the volume the plan defines for the channel (drench and foliar channels only).

```yaml
service: kamerplanter.water_channel
data:
  entity_id: sensor.northern_lights_drip_a  # example ID
  volume_liters: 2.5
```

### `kamerplanter.confirm_care`

Confirms a care reminder (`confirmed`) or dismisses its notification (`skipped`; the care task stays open). Target it by notification, for actionable notifications via the HA Companion App:

```yaml
service: kamerplanter.confirm_care
data:
  notification_key: "notif_20260321_abc123"
  task_key: "task_20260321_abc123"  # data.task_key of the notification event
  action: confirmed
```

Or by plant (`entity_id` or `device_id`), with optional `notes`, `volume_liters`, `measured_ec` and `measured_ph`:

```yaml
service: kamerplanter.confirm_care
data:
  entity_id: sensor.northern_lights_phase  # example ID, any entity of the plant
  reminder_type: watering
  volume_liters: 0.5
```

### `kamerplanter.snooze_care`

Postpones a care reminder of a plant by 1 to 7 days.

```yaml
service: kamerplanter.snooze_care
data:
  entity_id: sensor.northern_lights_phase  # example ID
  reminder_type: fertilizing
  snooze_days: 2
```

### `kamerplanter.start_task` / `kamerplanter.complete_task` / `kamerplanter.skip_task`

Mark a task as started, completed, or skipped. Target it by `task_key` or by an entity carrying a `task_key` attribute. These back the interactive care card.

### `kamerplanter.accept_task_suggestion` / `kamerplanter.dismiss_task_suggestion`

Decide on a task Kamerplanter suggests: turn it into an ordinary open task, or close it with an optional `reason`. The `task_key` of each suggestion is in the `suggestions` attribute of the `task_suggestions` sensor.

### `kamerplanter.reopen_task`

Put a completed or skipped task back to open by its `task_key`. With `undo: true` the care entry of the completion is cancelled too.

### `kamerplanter.refresh_data` / `kamerplanter.clear_cache`

Force re-poll or clear coordinator cache.

## Automation examples

**Tank refill reminder by solution age** (the integration knows the age of the last fill, not the fill level):
```yaml
automation:
  trigger:
    - platform: numeric_state
      entity_id: sensor.main_tank_tank_info  # example ID
      attribute: fill_age_days
      above: 14
  action:
    - service: notify.mobile_app_phone
      data:
        title: "Renew the nutrient solution"
        message: "Refill the tank and record the fill with kamerplanter.fill_tank."
```

**Daily watering with attention check:**
```yaml
automation:
  trigger:
    - platform: time
      at: "08:00:00"
  condition:
    - condition: state
      entity_id: binary_sensor.northern_lights_needs_attention  # example ID
      state: "on"
  action:
    - service: kamerplanter.water_channel
      data:
        entity_id: sensor.northern_lights_drip_a  # example ID
```

**Actionable care notification:** two automations, one that sends the buttons and one that handles the tap. See [Automations](docs/en/guides/automations.md#actionable-care-notification) for the complete example.

## Events

| Event | Description |
|-------|-------------|
| `kamerplanter_task_completed` | Task checked off via todo entity |
| `kamerplanter_ipm_alert` | Pest pressure of a plant rises to an alert level |
| `kamerplanter_data_refreshed` | Manual refresh via button |

The Kamerplanter backend itself fires `kamerplanter_notification` for every notification when its Home Assistant channel is set up.

## Custom Lovelace cards

The integration ships with 5 custom cards that are auto-registered on setup:

| Card | Description |
|------|-------------|
| `kamerplanter-plant-card` | Plant instance overview with phase timeline |
| `kamerplanter-mix-card` | Nutrient dosage visualization per channel |
| `kamerplanter-tank-card` | Tank status with fill level and solution age |
| `kamerplanter-care-card` | Care reminders with confirm/skip actions |
| `kamerplanter-houseplant-card` | Simplified card for houseplant monitoring |

Cards are served from the integration's `www/` directory — no manual resource registration needed.

## Kamerplanter ecosystem

Kamerplanter spans several repositories. Each tile links to its project.

<!-- kamerplanter-ecosystem:start -->
| | Project |
|---|---|
| <a href="https://github.com/nolte/kamerplanter"><img src="https://raw.githubusercontent.com/nolte/kamerplanter-artwork/develop/exports/banner/kamerplanter-tile.svg" width="96" height="96" alt="Kamerplanter"></a> | **[kamerplanter](https://github.com/nolte/kamerplanter)**<br>The plant lifecycle management system itself: plan, grow, care for and harvest plants, from seed to harvest. |
| <a href="https://github.com/nolte/kamerplanter-ha"><img src="https://raw.githubusercontent.com/nolte/kamerplanter-artwork/develop/exports/banner/kamerplanter-ha-tile.svg" width="96" height="96" alt="Kamerplanter Home Assistant"></a> | **[kamerplanter-ha](https://github.com/nolte/kamerplanter-ha)**<br>Custom integration that brings plants, tanks and care tasks from Kamerplanter into Home Assistant. |
| <a href="https://github.com/nolte/kamerplanter-android"><img src="https://raw.githubusercontent.com/nolte/kamerplanter-artwork/develop/exports/banner/kamerplanter-android-tile.svg" width="96" height="96" alt="Kamerplanter Android"></a> | **[kamerplanter-android](https://github.com/nolte/kamerplanter-android)**<br>Native Android companion app: capture pest photos with a USB/UVC microscope and upload them to Kamerplanter. |
| <a href="https://github.com/nolte/kamerplanter-goose"><img src="https://raw.githubusercontent.com/nolte/kamerplanter-artwork/develop/exports/banner/kamerplanter-goose-tile.svg" width="96" height="96" alt="Kamerplanter Goose"></a> | **[kamerplanter-goose](https://github.com/nolte/kamerplanter-goose)**<br>Shareable Goose recipes that wire the Kamerplanter and Home Assistant MCP servers into repeatable plant-care runs. |
| <a href="https://github.com/nolte/kamerplanter-appliance"><img src="https://raw.githubusercontent.com/nolte/kamerplanter-artwork/develop/exports/banner/kamerplanter-appliance-tile.svg" width="96" height="96" alt="Kamerplanter Appliance"></a> | **[kamerplanter-appliance](https://github.com/nolte/kamerplanter-appliance)**<br>Bootable, self-updating appliance that runs Kamerplanter on Proxmox VE, hosted servers and mini PCs. |
| <a href="https://github.com/nolte/kamerplanter-infrastructure"><img src="https://raw.githubusercontent.com/nolte/kamerplanter-artwork/develop/exports/banner/kamerplanter-infrastructure-tile.svg" width="96" height="96" alt="Kamerplanter Infrastructure"></a> | **[kamerplanter-infrastructure](https://github.com/nolte/kamerplanter-infrastructure)**<br>Terraform modules and scripts that deploy the Kamerplanter appliance on Proxmox VE and hosting providers. |
| <a href="https://github.com/nolte/kamerplanter-artwork"><img src="https://raw.githubusercontent.com/nolte/kamerplanter-artwork/develop/exports/banner/kamerplanter-artwork-tile.svg" width="96" height="96" alt="Kamerplanter Artwork"></a> | **[kamerplanter-artwork](https://github.com/nolte/kamerplanter-artwork)**<br>Kami, the mascot: character reference, illustrations, icons and the banners of all Kamerplanter repositories. |
<!-- kamerplanter-ecosystem:end -->

## Links

- [Kamerplanter Documentation](https://nolte.github.io/kamerplanter/)
- [Issues](https://github.com/nolte/kamerplanter-ha/issues)
- [Releases](https://github.com/nolte/kamerplanter-ha/releases)
