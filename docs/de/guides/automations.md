---
title: Automationen
audience:
  - ha-end-users
content_mode: how-to
track: user-docs
last_updated: 2027-01-01
---
# Automationen

Kamerplanter-Entities lassen sich direkt in HA-Automationen nutzen. Hier einige bewährte Beispiele.

!!! note "Voraussetzung"
    Diese Beispiele setzen voraus, dass du die Grundlagen von HA-Automationen kennst. Falls nicht, beginne mit der [HA-Automations-Dokumentation](https://www.home-assistant.io/docs/automation/).

!!! note "Entity-IDs sind Beispiele"
    Home Assistant bildet die Entity-IDs aus dem Gerätenamen und dem Namen der Entity in deiner HA-Sprache. Deine IDs weichen deshalb von den Beispielen ab. Die Beispiele gehen von einer Pflanze „Northern Lights", einem Tank „Haupttank" und einem deutschen Home Assistant aus. Ersetze die IDs durch deine eigenen. Welche Entities es gibt, steht unter [Entities](entities.md).

---

## Phasenwechsel: Lichtprogramm umstellen

Kamerplanter meldet einen Phasenwechsel zu "Blüte". Diese Automation stellt das Lichtprogramm dann auf 12/12 um:

```yaml
alias: "KP: Bluete-Start - 12/12 Licht"
trigger:
  - platform: state
    entity_id: sensor.northern_lights_wachstumsphase
    to: "flowering"
action:
  - service: automation.turn_off
    target:
      entity_id: automation.licht_18_6_veg
  - service: automation.turn_on
    target:
      entity_id: automation.licht_12_12_bloom
  - service: notify.mobile_app_phone
    data:
      title: "Kamerplanter: Bluete gestartet"
      message: "Northern Lights wechselt in Bluete. Licht auf 12/12 umgestellt."
```

---

## Schädlingsüberwachung (IPM)

Das IPM-Modul (Integrierter Pflanzenschutz) bewertet den Schädlingsdruck pro Pflanze. Schlägt der Alarm an, schickt Home Assistant eine Benachrichtigung:

```yaml
alias: "KP: Schädlingsalarm"
trigger:
  - platform: state
    entity_id: binary_sensor.northern_lights_schaedlingsalarm
    to: "on"
action:
  - service: notify.mobile_app_phone
    data:
      title: "Schädlingsdruck erkannt"
      message: >
        Northern Lights: Schädlingsdruck
        {{ states('sensor.northern_lights_befallsdruck') }}.
        Letzte Kontrolle vor
        {{ states('sensor.northern_lights_tage_seit_inspektion') }} Tagen.
```

!!! tip "Erntesicherheit prüfen"
    Der Binary Sensor „Erntefreigabe" (`harvest_safe`) zeigt an, ob die Karenzzeit (Wartezeit vor der Ernte) abgelaufen ist. Der Sensor „Karenzzeit bis Ernte" (`karenz_remaining`) nennt die verbleibenden Tage.

---

## Tank nachfüllen

Die Integration kennt das Alter der Nährlösung, nicht den Füllstand. Das Attribut `fill_age_days` des Tank-Info-Sensors zählt die Tage seit dem letzten Füll-Event. Diese Automation erinnert dich nach 14 Tagen:

```yaml
alias: "KP: Tank nachfüllen"
trigger:
  - platform: numeric_state
    entity_id: sensor.haupttank_tank_info
    attribute: fill_age_days
    above: 14
action:
  - service: notify.mobile_app_phone
    data:
      title: "Nährlösung erneuern!"
      message: >
        Letzte Befüllung vor
        {{ state_attr('sensor.haupttank_tank_info', 'fill_age_days') }} Tagen.
        Jetzt nachfüllen und das Füll-Event erfassen.
```

!!! tip "Füll-Event erfassen"
    Erfasse das Nachfüllen mit dem Service [`kamerplanter.fill_tank`](services.md#kamerplanterfill_tank) — Kamerplanter aktualisiert dann EC, pH und Lösungsalter.

---

## Actionable Care Notification

Pflege-Erinnerungen mit Aktions-Buttons direkt in der Benachrichtigung — erledigt oder verwerfen. Das Event `kamerplanter_notification` sendet das Kamerplanter-Backend, wenn dort der Home-Assistant-Kanal eingerichtet ist. Das Beispiel braucht ein Backend nach v0.6.1, denn ältere senden das Event ohne Benachrichtigungs-Key:

```yaml
alias: "KP: Pflege-Erinnerung"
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
            title: "Erledigt"
          - action: "SKIP_CARE|{{ keys }}"
            title: "Verwerfen"
```

Eine zweite Automation verarbeitet den Tipp. Sie liest beide Keys aus dem Button und ruft [`kamerplanter.confirm_care`](services.md#kamerplanterconfirm_care) auf:

```yaml
alias: "KP: Antwort auf Pflege-Erinnerung"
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

!!! info "Actionable Notifications"
    Die Aktions-Buttons funktionieren mit der HA Companion App. Schlägt der Service fehl, zum Beispiel weil die Erinnerung noch nicht fällig ist, findest du den Grund im Trace der zweiten Automation. Auf dem Handy bekommst du keine Meldung.

!!! warning "Der Push von Kamerplanter selbst reicht nicht"
    Ist im Home-Assistant-Kanal der mobile Push aktiv, schickt das Backend eine eigene Nachricht an dein Handy. Ihr Button „Done“ verrät nicht, zu welcher Benachrichtigung er gehört, und die Integration reagiert nicht darauf. Du brauchst also beide Automationen. Schalte den mobilen Push im Kanal aus, damit du nicht jede Erinnerung doppelt bekommst.

!!! note "Mehrere fällige Pflanzen"
    Sind mindestens zwei Pflanzen fällig, senden Backends nach v0.6.1 eine Zusammenfassung statt einzelner Erinnerungen. Ihr Event heißt `kamerplanter_care_summary`. Jeder Eintrag in `data.reminders` hat einen eigenen `notification_key` und `task_key`. Schalte im Kanal die Bündelung aus, wenn du einzelne Erinnerungen mit Buttons möchtest.

---

## Bewässerungs-Erinnerung

Nutze den `days_until_watering`-Sensor, um rechtzeitig zu erinnern:

```yaml
alias: "KP: Morgen gießen"
trigger:
  - platform: numeric_state
    entity_id: sensor.northern_lights_tage_bis_giessen
    below: 2
action:
  - service: notify.mobile_app_phone
    data:
      title: "Gießen bald fällig"
      message: >
        {{ state_attr('sensor.northern_lights_tage_bis_giessen', 'friendly_name') }}:
        Nächste Bewässerung am
        {{ state_attr('sensor.northern_lights_tage_bis_giessen', 'next_watering_date') }}
```

!!! info "Kein Termin, kein Trigger"
    Kennt das Backend keinen Gießtermin für die Pflanze, ist der Sensor `unknown`. Die Automation löst dann nicht aus. Woher der Termin kommt, steht unter [Entities](entities.md#pflanzen-sensoren).

---

## Phasen-Attribute per Jinja2-Template

Die Sensoren `phase_timeline` und `phase` stellen strukturierte Attribute bereit. Jinja2-Templates können diese Attribute kombinieren. Die Phasen heißen dabei immer wie der Slug des Backends (`flowering`), nicht wie der übersetzte Anzeigename.

### Aktuelle Phasen-Details abrufen

```yaml
# Tage in aktueller Phase (dynamisch)
{{ state_attr('sensor.northern_lights_phasen_zeitstrahl',
              states('sensor.northern_lights_wachstumsphase')).days }}

# Startdatum der aktuellen Phase
{{ state_attr('sensor.northern_lights_phasen_zeitstrahl',
              states('sensor.northern_lights_wachstumsphase')).started }}

# Status der aktuellen Phase (current/completed)
{{ state_attr('sensor.northern_lights_phasen_zeitstrahl',
              states('sensor.northern_lights_wachstumsphase')).status }}
```

### Bestimmte Phase direkt abfragen

```yaml
# Wann hat die vegetative Phase begonnen?
{{ state_attr('sensor.northern_lights_phasen_zeitstrahl', 'vegetative').started }}

# Wie viele Tage hat die Keimung gedauert?
{{ state_attr('sensor.northern_lights_phasen_zeitstrahl', 'germination').days }}
```

### Markdown-Card mit Phasen-Info

```yaml
type: markdown
content: >
  **{{ states('sensor.northern_lights_wachstumsphase') | title }}** seit
  {{ state_attr('sensor.northern_lights_phasen_zeitstrahl',
                 states('sensor.northern_lights_wachstumsphase')).days }} Tagen
  (Start: {{ state_attr('sensor.northern_lights_phasen_zeitstrahl',
                         states('sensor.northern_lights_wachstumsphase')).started }})

  Naechste Phase: **{{ states('sensor.northern_lights_naechste_phase') | default('--') }}**
```

!!! tip "Attribut-Zugriff allgemein"
    Der Zustand des `phase_timeline`-Sensors ist selbst der Slug der aktuellen Phase. Das Muster `state_attr(X, states(X))` mit der ID deines `phase_timeline`-Sensors als `X` funktioniert deshalb für Pflanzen, Planting Runs und Standorte. Bei Runs gibt es zusätzliche Attribute:

    - `phase_week`
    - `phase_progress_pct`
    - `remaining_days`
