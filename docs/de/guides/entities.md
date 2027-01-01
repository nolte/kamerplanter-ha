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

Die Integration legt Entities für dich an. Du bekommst je einen Satz pro gewählter Pflanze, pro Standort und pro Tank. Jede Entity gehört zu einem der [6 Coordinators](../development/architecture.md#coordinators-coordinatorpy). Sie wird in dessen Polling-Intervall aktualisiert.

!!! note "Entity-IDs sind Beispiele"
    Home Assistant bildet die Entity-IDs aus dem Gerätenamen und dem Namen der Entity in deiner HA-Sprache. Deine IDs weichen deshalb von den Beispielen ab. Die Tabellen nennen darum den Namen der Entity, wie ihn ein deutsches Home Assistant anzeigt, und ihren sprachunabhängigen Schlüssel (`translation_key`). Die echte ID findest du unter **Einstellungen** > **Geräte & Dienste** > **Kamerplanter** beim jeweiligen Gerät.

    Beispiel: Die Pflanze „Northern Lights" bekommt in einem deutschen Home Assistant die Entity `sensor.northern_lights_wachstumsphase`, in einem englischen `sensor.northern_lights_growth_phase`.

---

## Pflanzen-Sensoren

**Pro Pflanzen-Instanz** (Plant Coordinator):

| Entity (Name in HA) | Schlüssel | Beschreibung | Beispielwert |
|--------|-----------|-------------|-------------|
| Wachstumsphase | `phase` | Aktuelle Wachstumsphase | `flowering` |
| Tage in Phase | `days_in_phase` | Tage in aktueller Phase | `14` |
| Naehrstoffplan | `nutrient_plan` | Name des zugewiesenen Nährplans | `Bloom Week 3` |
| Phasen-Zeitstrahl | `phase_timeline` | Phasenverlauf mit Attributen | siehe [Templates](automations.md#phasen-attribute-per-jinja2-template) |
| Naechste Phase | `next_phase` | Nachfolger laut Backend; nennt es keinen, die nächste Phase des Nährstoffplans | `ripening` |
| Tage bis Giessen | `days_until_watering` | Tage bis zur nächsten Bewässerung | `2` |
| Aktive Kanaele | `active_channels` | Anzahl aktiver Düngekanäle | `2` |
| *Name des Kanals* | `channel_mix` | Dünger im Kanal. Attribute: Menge pro Dünger (ml/L), `current_week`, `volume_liters` | `3` |

!!! info "Phasen-Enum"
    Der Zustand von `phase`, `phase_timeline` und `next_phase` ist immer der Phasen-Slug des Backends. Home Assistant zeigt dazu den übersetzten Namen an (etwa „Bluete" für `flowering`). In Automationen und Templates prüfst du den Slug. Häufige Werte:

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

!!! info "Was `current_week` bedeutet"
    `current_week` ist die Woche des Nährstoffplans, für die die Dosierungen gelten. Das Backend leitet sie aus der aktuellen Phase ab, genau wie in der Kamerplanter-Weboberfläche. Bei Plänen, die dem Kalenderjahr folgen, ist es die Kalenderwoche. Gilt kein Eintrag des Plans, fehlt das Attribut und der Zustand ist `0`.

    Kamerplanter bis 0.6.1 leitet die Woche nicht selbst ab. Die Integration zählt sie dann ab dem Beginn der Phase. Ein Backend-Upgrade bemerkt die Integration innerhalb eines Tages; lade sie neu, wenn du nicht warten willst.

    Lässt sich die Woche nicht lesen, behält der Kanal seine letzten Werte. Gibt es bei einem Run oder Standort keine früheren Werte, ist der Zustand `unknown`.

!!! info "Woher der Gießtermin kommt"
    Die Integration berechnet den Termin nicht selbst. Sie übernimmt ihn vom Backend:

    1. Hat die Pflanze eine offene Gieß-Erinnerung, gilt deren Fälligkeitstag (`source: care_task`).
    2. Sonst gilt der nächste Termin aus dem Gießplan des aktiven Runs der Pflanze (`source: run_schedule`).
    3. Gibt es beides nicht, ist der Zustand `unknown`.

    Ein negativer Wert bedeutet: Der Termin ist überschritten.

    Attribute: `next_watering_date`, `last_watered` (letztes bestätigtes Gießen), `interval_days`, `source`. Hat das Backend das Gießen verschoben, etwa wegen Regen, zeigen das `watering_deferred`, `watering_original_due_date`, `watering_rain_mm` und `watering_rain_day`.

---

## Run-Sensoren

**Pro Pflanzdurchlauf** (Run Coordinator):

| Entity (Name in HA) | Schlüssel | Beschreibung | Beispielwert |
|--------|-----------|-------------|-------------|
| Status | `run_status` | Run-Status | `active` |
| Pflanzenanzahl | `plant_count` | Anzahl Pflanzen im Run | `6` |
| Naehrstoffplan | `nutrient_plan` | Nährplan des Runs | `Grow Master` |
| Phasen-Zeitstrahl | `phase_timeline` | Phase der meisten Pflanzen des Runs, mit Phasenverlauf | Attribute pro Phase |
| Naechste Phase | `next_phase` | Nächste Phase | `flowering` |
| Tage bis Giessen | `days_until_watering` | Tage bis zum nächsten Termin im Gießplan des Runs. Attribute: `next_watering_date`, `channels` (nächster Termin pro Kanal) | `1` |
| *Name des Kanals* | `channel_mix` | Dünger im Kanal. Attribute: Menge pro Dünger (ml/L), `current_week`, `volume_liters` | `3` |

**Pro Pflanzdurchlauf mit Wasserbilanz** (Weather Coordinator):

| Entity (Name in HA) | Schlüssel | Beschreibung | Beispielwert |
|--------|-----------|-------------|-------------|
| Netto-Bewaesserungsbedarf heute | `net_irrigation_demand` | Wasser, das der Run heute noch braucht (mm). Attribute: `date`, `balance_tier`, `fallback_reason`, `capacity_mm`, `store_start_mm`, `store_end_mm`, `et0_mm`, `etc_mm`, `lookahead` | `4.5` |
| Empfohlene Bewaesserungsmenge heute | `recommended_irrigation_volume` | Derselbe Bedarf als Wassermenge für die Fläche (L). Attribute: `date`, `lookahead` | `9.0` |

!!! info "Wann ein Run eine Wasserbilanz hat"
    Kamerplanter (ab 0.6.0) berechnet die Bilanz nach dem Wetterabruf, und zwar für aktive Runs an Freiland-, Gewächshaus- und Balkon-Sites mit Koordinaten. Die beiden Sensoren erscheinen, sobald das Backend eine Bilanz für den Run berechnet hat. Andere Runs bekommen sie nicht.

    Die Bilanz gilt für einen UTC-Kalendertag. Bis die Berechnung eines neuen Tages gelaufen ist, sind beide Sensoren `unknown`. Dasselbe gilt, wenn sich die Bilanz nicht lesen lässt.

    `lookahead` nennt die folgenden Tage mit ihrem Wert. Runs in Gefäßen oder ohne Bodendaten (`balance_tier: fallback`) haben keine Vorschau, und ihre Attribute `capacity_mm` und `store_*_mm` sind leer.

    Die Menge bezieht sich auf die Fläche des Standorts. Hast du in Kamerplanter keine Fläche eingetragen, gilt sie für 1 m².

!!! info "Später angelegte Runs"
    Die Sensoren der ersten Tabelle entstehen beim Laden der Integration, mit Ausnahme der Kanäle. Legst du einen Run später an oder aktivierst einen beendeten wieder, lade die Integration unter **Einstellungen** > **Geräte & Dienste** > **Kamerplanter** neu, um sie zu bekommen. Die Sensoren der Kanäle und der Wasserbilanz erscheinen ohne Neuladen.

!!! tip "Run-spezifische Attribute"
    Runs bieten zusätzliche Attribute auf dem `phase_timeline`-Sensor:

    - `phase_week`
    - `phase_progress_pct`
    - `remaining_days`
    - `all_phases` (Anzahl Pflanzen pro Phase)
    - `total_plant_count`
    - `dominant_phase_count` (Pflanzen in der angezeigten Phase)

!!! info "Wenn Pflanzen in verschiedenen Phasen sind"
    Der Zustand ist die Phase, in der die meisten Pflanzen des Runs sind. Fortschritt und nächste Phase beziehen sich auf diese Phase. Ist ihr Beginn nicht bekannt, fehlt der Fortschritt. Enthält der Run mehrere Arten, richten sich nächste Phase, Gesamtwoche und Tage bis zur Ernte nach der Art, die in dieser Phase ist. Sind es mehrere, zählt die mit den meisten Pflanzen. Ein geplanter Run hat noch keine Pflanzenzahlen. Dasselbe gilt für den Run, den ein Standort anzeigt.

!!! info "Phasen sind Slugs"
    Auch bei Runs und Standorten sind der Zustand und die Attribut-Namen des Phasenverlaufs Phasen-Slugs (`vegetative`), keine Anzeigenamen. Home Assistant übersetzt sie in der Oberfläche.

---

## Standort-Sensoren

**Pro Standort** (Location Coordinator):

| Entity (Name in HA) | Schlüssel | Beschreibung | Beispielwert |
|--------|-----------|-------------|-------------|
| Standorttyp | `location_type` | Standorttyp | `tent` |
| Aktive Durchlaeufe | `active_runs` | Anzahl aktiver Runs | `1` |
| Aktive Pflanzen | `active_plants` | Anzahl aktiver Pflanzen | `4` |
| Wachstumsphase | `phase` | Phase der meisten Pflanzen des aktiven Runs. Attribute: `all_phases`, `total_plant_count`, `dominant_phase_count` | `vegetative` |
| Tage in Phase | `days_in_phase` | Tage in aktueller Phase | `21` |
| Naehrstoffplan | `nutrient_plan` | Nährplan des Runs | `Veg Standard` |
| Naechste Phase | `next_phase` | Nächste Phase | `flowering` |
| Phasen-Zeitstrahl | `phase_timeline` | Phasenverlauf des aktiven Runs | Attribute pro Phase |
| *Name des Kanals* | `channel_mix` | Dünger im Kanal. Attribute: Menge pro Dünger (ml/L), `current_week`, `volume_liters` | `3` |

Die Sensoren ab „Wachstumsphase" gibt es nur für Standorte mit einem aktiven Run.

---

## Tank-Sensoren

**Pro Tank** (Location Coordinator):

| Entity (Name in HA) | Schlüssel | Beschreibung | Beispielwert |
|--------|-----------|-------------|-------------|
| Tank-Info | `tank_info` | Name des Tanks. Attribute: `last_fill_at`, `fill_age_days`, `last_fill_type`, `volume_liters`, `tank_type` | `Haupttank` |
| Volumen | `tank_volume` | Fassungsvermögen des Tanks (L) | `45.0` |
| Naechste Wartung | `next_maintenance` | Frühester Termin aus den aktiven Wartungsplänen des Tanks. Attribute: `maintenance_type`, `status`, `days_until`, `priority`, `never_performed` | `2026-05-05T09:00:00+00:00` |

!!! info "Überfällig und nie durchgeführt"
    Ist eine Wartung überfällig, liegt der Termin in der Vergangenheit und `status` ist `overdue`.

    Eine Wartung, die noch nie durchgeführt wurde, hat keinen Termin. Das Attribut `never_performed` nennt diese Wartungen, auch wenn eine andere den Zustand bestimmt. Hat keine Wartung einen Termin, ist der Zustand `unknown`.

    Lassen sich die Termine nicht lesen, ist der Sensor `unavailable`.

---

## Site-Sensoren

**Pro Site** (Weather Coordinator):

| Entity (Name in HA) | Schlüssel | Beschreibung | Beispielwert |
|--------|-----------|-------------|-------------|
| Gemessener Regen gestern | `rain_yesterday` | Gemessener Regen des letzten abgeschlossenen Tages der Site (mm). Attribute: `date`, `source`, `forecast_mm` (die vorhergesagte Menge) | `3.4` |

Ohne Messung ist der Zustand `unknown`, nicht `0`. Den Sensor gibt es nur für Sites mit Koordinaten, und er braucht Kamerplanter ab 0.6.0.

---

## IPM-Sensoren (Integrierter Pflanzenschutz)

**Pro Pflanze** (IPM Coordinator):

| Entity (Name in HA) | Schlüssel | Beschreibung | Beispielwert |
|--------|-----------|-------------|-------------|
| Befallsdruck | `pest_pressure` | Schädlingsdruck (Enum: `none`, `low`, `medium`, `high`, `critical`) | `low` |
| Karenzzeit bis Ernte | `karenz_remaining` | Verbleibende Karenz bis zur Ernte (Tage) | `3` |
| Tage seit Inspektion | `last_inspection_days` | Tage seit der letzten Kontrolle | `5` |

!!! info "Unbekannt statt unbedenklich"
    Kann die Integration die IPM-Daten einer Pflanze nicht lesen, sind Befallsdruck, Erntefreigabe und Schädlingsalarm `unknown`. Sie melden dann nicht fälschlich „kein Befall" oder „Ernte unbedenklich".

---

## Server-Sensoren

| Entity (Name in HA) | Schlüssel | Beschreibung | Beispielwert |
|--------|-----------|-------------|-------------|
| Aufgaben heute faellig | `tasks_due_today` | Heute fällige Aufgaben | `3` |
| Ueberfaellige Aufgaben | `tasks_overdue` | Überfällige Aufgaben | `1` |
| Aufgabenvorschläge | `task_suggestions` | Aufgaben, die Kamerplanter vorschlägt und über die du noch nicht entschieden hast. Attribut: `suggestions` (siehe unten) | `2` |
| Naechste Bewasserung | `next_watering` | Pflanze mit der nächsten fälligen Gieß-Aufgabe. Das Datum steht im Attribut `due_date` | `Monstera` |

!!! info "Welche Aufgaben zählen"
    Die Integration liest alle offenen Aufgaben: noch nicht begonnene und bereits gestartete. Vorschläge, die du noch nicht angenommen hast, zählen nicht. Überfällig ist eine Aufgabe ab dem Tag nach ihrem Fälligkeitstag; die Sensoren wechseln beim ersten Abruf dieses Tages.

!!! info "Sprache der Aufgaben"
    Läuft dein Home Assistant auf Deutsch, erscheinen Namen und Anweisungen der Aufgaben auf Deutsch, sofern Kamerplanter einen deutschen Text hat. Sonst erscheint der Standardtext. Pflegeerinnerungen („watering", „pest_check") haben keinen deutschen Text und bleiben englisch. Nach einem Sprachwechsel ändern sich die Texte beim nächsten Abruf.

!!! info "Aufgabenvorschläge"
    Kamerplanter kann Aufgaben vorschlagen. Sie erscheinen nur im Sensor „Aufgabenvorschläge", nicht in der To-do-Liste, im Kalender, in den anderen Aufgaben-Sensoren oder in der Care-Card. Das Attribut `suggestions` listet bis zu 20 davon auf, die am frühesten fälligen zuerst. Jeder Eintrag hat `task_key`, `title` (auf 120 Zeichen gekürzt), `plant_name` (60), `reason` (200) und `due_date` (der Kalendertag). Mit den Services [`accept_task_suggestion`](services.md#kamerplanteraccept_task_suggestion) und [`dismiss_task_suggestion`](services.md#kamerplanterdismiss_task_suggestion) nimmst du sie an oder verwirfst sie.

---

## Binary Sensors

| Entity (Name in HA) | Schlüssel | Beschreibung | Coordinator |
|--------|-----------|-------------|-------------|
| Aufmerksamkeit erforderlich | `needs_attention` | Pflanze hat überfällige Aufgaben. Jede aktive Pflanze hat diesen Sensor | Task |
| Aufmerksamkeit erforderlich | `needs_attention` | Standort oder eine seiner Pflanzen hat überfällige Aufgaben | Task |
| Pflege ueberfaellig | `care_overdue` | Mindestens eine Aufgabe ist überfällig (Attribut: `overdue_count`) | Task |
| Erntefreigabe | `harvest_safe` | Ernte unbedenklich (Karenzzeit — Wartezeit vor der Ernte — abgelaufen) | IPM |
| Schaedlingsalarm | `pest_alert` | Schädlingsdruck `high` oder `critical` | IPM |
| Problem | `tank_problem` | Kamerplanter meldet mindestens eine Warnung für den Tank | Location |
| Frostvorhersage | `frost_forecast` | Frostwarnung pro Standort aus der Wettervorhersage | Weather |

!!! info "Was der Problem-Sensor des Tanks zeigt"
    Attribute: `highest_severity` (`medium`, `high` oder `critical`) und `alerts`, die Liste der Warnungen mit `type`, `severity`, `message` und `value`. Die Warnungen betreffen zum Beispiel pH, EC, Temperatur, Sauerstoff, Füllstand, Algenrisiko und das Alter der Lösung.

    Kamerplanter prüft den zuletzt gespeicherten Zustand des Tanks, keine Live-Werte von Sensoren. Solange kein Zustand gespeichert ist, gibt es keine Warnungen und der Sensor ist `off`. Kamerplanter speichert einen Zustand, wenn du einen erfasst, wenn du eine Befüllung mit gemessenem pH oder EC erfasst oder aus Sensoren, die mit dem Tank verknüpft sind.

    Lassen sich die Warnungen nicht lesen, ist der Sensor `unavailable`. Er meldet dann nicht fälschlich „kein Problem".

!!! info "Frostvorhersage-Zustände und Attribute"
    Der Frost-Sensor ist `on`, wenn innerhalb des Vorhersagehorizonts Frost erwartet wird. Er bleibt `unknown`, wenn das Backend für den Standort keine Vorhersagequelle hat (keine Koordinaten oder Wetter deaktiviert) — statt fälschlich „kein Frost" zu melden. Attribute: `min_temperature`, `expected_date`, `source`.

!!! example "Einsatz in Automationen"
    ```yaml
    trigger:
      - platform: state
        entity_id: binary_sensor.kamerplanter_pflege_ueberfaellig  # Beispiel-ID
        to: "on"
    action:
      - service: notify.mobile_app_phone
        data:
          title: "Pflege überfällig!"
          message: "Mindestens eine Pflege-Aufgabe ist überfällig."
    ```

---

## Kalender, Todo, Button

| Entity (Name in HA) | Plattform | Beschreibung | Coordinator |
|--------|-----------|-------------|-------------|
| Wachstumsphasen | `calendar` | Wachstumsphasen als Mehrtages-Events | Plant |
| Aufgaben | `calendar` | Anstehende Aufgaben mit Fälligkeitsdatum | Task |
| Aufgaben | `todo` | Aufgabenliste — Abhaken markiert Aufgabe im Backend als erledigt | Task |
| Alle Daten aktualisieren | `button` | Manueller Refresh aller Coordinators | — |

!!! tip "Todo-Sync"
    Wenn du eine Aufgabe in der HA-Todo-Liste abhakst, wird sie automatisch im Kamerplanter-Backend als erledigt markiert. Das löst zusätzlich ein `kamerplanter_task_completed`-Event aus.

!!! warning "Aufgaben mit Foto-Pflicht"
    Verlangt eine Aufgabe ein Foto, kann Home Assistant sie nicht abschließen. Du bekommst dann eine Fehlermeldung und schließt die Aufgabe in Kamerplanter ab.

---

## Events

Die Integration sendet drei Events, die du in Automationen als Trigger verwenden kannst:

| Event | Beschreibung | Daten |
|-------|-------------|-------|
| `kamerplanter_task_completed` | Aufgabe via Todo abgehakt | `entry_id`, `task_key` |
| `kamerplanter_ipm_alert` | Schädlingsdruck einer Pflanze steigt auf eine Alarmstufe (IPM — Integrated Pest Management, integrierter Pflanzenschutz) | `plant_key`, `plant_name`, `pressure_level`, `detected_pest_keys` |
| `kamerplanter_data_refreshed` | Manueller Refresh via Button | `entry_id`, `timestamp` |

Ein viertes Event kommt nicht von der Integration, sondern direkt vom Kamerplanter-Backend: `kamerplanter_notification`. Das Backend sendet es für jede Benachrichtigung, wenn dort der Home-Assistant-Kanal eingerichtet ist. Die Daten enthalten `notification_key`, `type`, `title`, `body`, `urgency` und `data`.

Für Phasenwechsel, fällige Aufgaben, Tank-, Ernte- und Wettermeldungen gibt es keine eigenen Events. Nutze dafür einen Zustands-Trigger auf dem passenden Sensor.

!!! example "Event als Trigger"
    ```yaml
    trigger:
      - platform: event
        event_type: kamerplanter_ipm_alert
    condition:
      - condition: template
        value_template: "{{ trigger.event.data.pressure_level == 'critical' }}"
    ```
