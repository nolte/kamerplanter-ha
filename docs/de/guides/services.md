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

Die Integration stellt 12 Services bereit. Nutze diese Services in Automationen, Scripts und der Entwicklerkonsole.

!!! note "Entity-IDs sind Beispiele"
    Home Assistant bildet die Entity-IDs aus dem Gerätenamen und dem Namen der Entity in deiner HA-Sprache. Deine IDs weichen deshalb von den Beispielen ab. Wähle die Entity in der Entwicklerkonsole aus, statt die ID abzutippen.

---

## `kamerplanter.fill_tank`

Erfasst ein Tank-Füll-Event. Der Service löst die Dosierungen aus dem aktuellen Nährplan auf.

```yaml
service: kamerplanter.fill_tank
data:
  entity_id: sensor.haupttank_tank_info  # Beispiel-ID
  fill_type: full_change
  measured_ec_ms: 1.8
  measured_ph: 6.2
  notes: "Bloom Week 5 Mix"
```

| Parameter | Pflicht | Beschreibung |
|-----------|---------|-------------|
| `entity_id` | Ja | Tank-Info-Sensor |
| `fill_type` | Nein | `full_change` (Standard), `top_up` oder `adjustment` |
| `volume_liters` | Nein | Füllmenge in Litern |
| `target_ec_ms` | Nein | Ziel-EC-Wert (mS/cm) einer Korrektur |
| `target_ph` | Nein | Ziel-pH-Wert einer Korrektur |
| `measured_ec_ms` | Nein | Gemessener EC-Wert (elektrische Leitfähigkeit, mS/cm) |
| `measured_ph` | Nein | Gemessener pH-Wert |
| `notes` | Nein | Freitext-Notiz zum Füll-Event |

!!! info "Korrektur braucht einen Zielwert"
    Bei `fill_type: adjustment` musst du `target_ec_ms` oder `target_ph` angeben. Ohne Zielwert bricht der Service mit einer Fehlermeldung ab.

!!! info "Wenn die Dosierungen unbekannt sind"
    Konnte die Integration die aktuellen Dosierungen des Runs am Standort nicht lesen, bricht der Service mit einer Fehlermeldung ab. Er erfasst dann keine Befüllung.

---

## `kamerplanter.water_channel`

Erfasst ein Gießereignis für einen Düngekanal. Der Service löst die Dosierungen aus dem Nährplan auf. Gibst du kein Volumen an, nimmt er das Volumen des Kanals aus der aktuellen Phase des Nährplans.

```yaml
service: kamerplanter.water_channel
data:
  entity_id: sensor.northern_lights_giesswasser  # Beispiel-ID
  volume_liters: 2.5
  application_method: drench
  measured_ec_ms: 1.6
  measured_ph: 6.0
  notes: "Leichter Runoff"
```

| Parameter | Pflicht | Beschreibung |
|-----------|---------|-------------|
| `entity_id` | Ja | Mix-Sensor des Kanals |
| `volume_liters` | Nein | Gießmenge in Litern. Ohne Angabe gilt das Volumen aus dem Nährplan |
| `application_method` | Nein | `drench`, `foliar`, `fertigation`, `top_dress` oder `any`. Ohne Angabe gilt die Methode des Kanals, bei unbekanntem Kanal `drench` |
| `measured_ec_ms` | Nein | Gemessener EC-Wert (mS/cm) |
| `measured_ph` | Nein | Gemessener pH-Wert |
| `notes` | Nein | Freitext-Notiz zum Gießereignis |

!!! tip "Application Method"
    Die Applikationsmethode beeinflusst, wie das Backend die Düngermengen berechnet. Nutze `drench` für normales Gießen. Nutze `foliar` für Blattdüngung.

!!! warning "Volumen nur für Gießen und Sprühen im Plan"
    Der Nährplan gibt ein Volumen nur für `drench`- und `foliar`-Kanäle vor. Bei `fertigation` und `top_dress` musst du `volume_liters` angeben. Fehlt ein Volumen, bricht der Service mit einer Fehlermeldung ab.

---

## `kamerplanter.confirm_care`

Bestätigt erledigte Pflege oder verwirft die Benachrichtigung einer Pflege-Erinnerung. Es gibt zwei Wege. Nutze pro Aufruf genau einen:

- **Über die Benachrichtigung:** für Aktions-Buttons in einer Benachrichtigung auf deinem Handy.
- **Über die Pflanze:** für alle anderen Automationen und für Pflege, die du schon früher erledigt hast.

### Über die Benachrichtigung

```yaml
service: kamerplanter.confirm_care
data:
  notification_key: "notif_20260321_abc123"
  task_key: "task_20260321_abc123"
  action: confirmed
```

| Parameter | Pflicht | Beschreibung |
|-----------|---------|-------------|
| `notification_key` | Ja | Key der Benachrichtigung |
| `task_key` | Nein | Der Wert `data.task_key` aus dem Benachrichtigungs-Event. Damit bestätigt das Backend genau die angekündigte Erinnerung. Backends bis v0.6.1 senden den Wert nicht und ignorieren ihn |
| `action` | Nein | `confirmed` (Standard) bestätigt die Pflege. `skipped` verwirft nur die Benachrichtigung |
| `entry_id` | Nein | ID des Konfigurationseintrags. Nur bei mehreren Instanzen nötig |

!!! warning "Backends bis v0.6.1 senden keinen Key"
    In ihrem Event `kamerplanter_notification` ist `notification_key` leer. Eine Automation kann dann nicht über die Benachrichtigung bestätigen. Bestätige stattdessen über die Pflanze.

!!! note "Nur eigene Benachrichtigungen"
    Das Backend findet nur Benachrichtigungen, die an das Konto des API-Schlüssels gerichtet sind. Für die Benachrichtigung eines anderen Kontos bekommst du die Meldung, dass sie nicht gefunden wurde.

!!! note "Noch nicht fällige Erinnerungen"
    Backends nach v0.6.1 bestätigen eine Erinnerung nicht vor ihrem Fälligkeitstag. Die Fehlermeldung nennt dir das Datum. Hast du die Pflege schon früher erledigt? Dann bestätige sie über die Pflanze.

!!! warning "`skipped` überspringt keine Aufgabe"
    Mit `skipped` bleibt die Pflege-Aufgabe offen und fällig. Um eine Aufgabe wirklich zu überspringen, nutze [`skip_task`](#kamerplanterskip_task). Um die Pflege zu verschieben, nutze [`snooze_care`](#kamerplantersnooze_care).

!!! example "In Kombination mit Actionable Notification"
    Siehe [Automationen: Actionable Care Notification](automations.md#actionable-care-notification) für ein vollständiges Beispiel.

### Über die Pflanze

```yaml
service: kamerplanter.confirm_care
data:
  entity_id: sensor.northern_lights_phase  # Beispiel-ID, beliebige Entity der Pflanze
  reminder_type: watering
  volume_liters: 0.5
  notes: "Erde war sehr trocken"
```

| Parameter | Pflicht | Beschreibung |
|-----------|---------|-------------|
| `device_id` | Ja* | Gerät der Pflanze |
| `entity_id` | Ja* | Eine beliebige Entity der Pflanze |
| `reminder_type` | Ja | Art der Pflege, siehe [Erinnerungsarten](#erinnerungsarten) |
| `notes` | Nein | Freitext-Notiz |
| `volume_liters` | Nein | Gegossene Menge in Litern, größer als 0. Ohne Angabe protokolliert das Backend 1 Liter |
| `measured_ec` | Nein | Gemessener EC-Wert (mS/cm) |
| `measured_ph` | Nein | Gemessener pH-Wert, 0 bis 14 |
| `entry_id` | Nein | ID des Konfigurationseintrags. Nicht nötig, die Pflanze legt die Instanz fest |

*Gib entweder `device_id` oder `entity_id` an.

`volume_liters`, `measured_ec` und `measured_ph` gelten nur für `watering` und `fertilizing`. Bei jeder anderen Art bricht der Service mit einer Fehlermeldung ab.

Jeder Aufruf erfasst die Pflege erneut. Ist eine Pflege-Aufgabe dieser Art fällig, schließt der Aufruf sie ab. Eine noch nicht fällige Aufgabe bleibt offen. Bricht die Verbindung während des Aufrufs ab, sieh erst in Kamerplanter nach, bevor du ihn wiederholst. Die Pflege kann schon erfasst sein.

!!! note "Die Benachrichtigung auf deinem Handy"
    Die Bestätigung über die Pflanze schließt die Erinnerung der Pflanze in Kamerplanter. Die tägliche Benachrichtigung, die Kamerplanter an Home Assistant geschickt hat, ist ein eigener Eintrag und bleibt offen. Verwirf sie, statt dieselbe Pflege noch einmal zu bestätigen.

### Erinnerungsarten

`watering`, `fertilizing`, `repotting`, `pest_check`, `location_check`, `humidity_check`, `deadheading`, `tuber_dig`, `storage_check`, `spring_uncover`, `winter_protection`, `dormancy_health_check`, `quarter_climate_check`

---

## `kamerplanter.snooze_care`

Verschiebt eine Pflege-Erinnerung einer Pflanze.

```yaml
service: kamerplanter.snooze_care
data:
  entity_id: sensor.northern_lights_phase  # Beispiel-ID, beliebige Entity der Pflanze
  reminder_type: fertilizing
  snooze_days: 2
```

| Parameter | Pflicht | Beschreibung |
|-----------|---------|-------------|
| `device_id` | Ja* | Gerät der Pflanze |
| `entity_id` | Ja* | Eine beliebige Entity der Pflanze |
| `reminder_type` | Ja | Art der Pflege, siehe [Erinnerungsarten](#erinnerungsarten) |
| `snooze_days` | Nein | 1 bis 7 Tage. Standard: 1 |
| `entry_id` | Nein | ID des Konfigurationseintrags. Nicht nötig, die Pflanze legt die Instanz fest |

*Gib entweder `device_id` oder `entity_id` an.

!!! warning "Backends bis v0.6.1 verschieben die Aufgabe nicht"
    Sie speichern die Verschiebung, aber die offene Pflege-Aufgabe behält ihr Datum. Home Assistant zeigt sie dann weiter als fällig an.

!!! note "Nötige Rolle"
    Um Pflege zu bestätigen oder zu verschieben, braucht das Konto des API-Schlüssels in Kamerplanter mindestens die Rolle Grower.

---

## `kamerplanter.start_task`

Markiert eine Kamerplanter-Aufgabe als gestartet (holt sie aus dem Zustand „nicht begonnen"). Nutzbar aus der Care-Card und aus Automationen. Die Aufgabe wird über ihren `task_key` oder über eine Entity mit `task_key`-Attribut adressiert.

```yaml
service: kamerplanter.start_task
data:
  task_key: "task_20260321_abc123"
```

| Parameter | Pflicht | Beschreibung |
|-----------|---------|-------------|
| `task_key` | Ja* | Direkter Key der Aufgabe |
| `entity_id` | Ja* | Entity mit `task_key`-Attribut |
| `entry_id` | Nein | Bestimmte Instanz gezielt ansprechen (nur bei mehreren Instanzen nötig) |

*Entweder `task_key` oder `entity_id` angeben.

---

## `kamerplanter.complete_task`

Markiert eine Kamerplanter-Aufgabe als abgeschlossen. Gleiche Parameter wie [`start_task`](#kamerplanterstart_task).

```yaml
service: kamerplanter.complete_task
data:
  entity_id: sensor.kamerplanter_naechste_bewasserung  # Beispiel-ID, Entity mit `task_key`-Attribut
```

!!! warning "Aufgaben mit Foto-Pflicht"
    Verlangt eine Aufgabe ein Foto, bricht der Service mit einer Fehlermeldung ab. Home Assistant kann kein Foto hochladen. Schließe die Aufgabe dann in Kamerplanter ab.

---

## `kamerplanter.skip_task`

Markiert eine Kamerplanter-Aufgabe als übersprungen. Gleiche Parameter wie [`start_task`](#kamerplanterstart_task).

```yaml
service: kamerplanter.skip_task
data:
  task_key: "task_20260321_abc123"
```

---

## `kamerplanter.accept_task_suggestion`

Macht aus einer von Kamerplanter vorgeschlagenen Aufgabe eine normale offene Aufgabe. Sie erscheint dann in der To-do-Liste und im Kalender. Den `task_key` jedes Vorschlags findest du im Attribut `suggestions` des [Sensors „Aufgabenvorschläge"](entities.md#server-sensoren).

```yaml
service: kamerplanter.accept_task_suggestion
data:
  # Beispiel-ID; nimmt den am frühesten fälligen Vorschlag
  task_key: "{{ state_attr('sensor.kamerplanter_aufgabenvorschlage', 'suggestions')[0].task_key }}"
```

| Parameter | Pflicht | Beschreibung |
|-----------|---------|-------------|
| `task_key` | Ja | Key des Vorschlags |
| `entry_id` | Nein | Bestimmte Instanz gezielt ansprechen (nur bei mehreren Instanzen nötig) |

---

## `kamerplanter.dismiss_task_suggestion`

Schließt eine vorgeschlagene Aufgabe, ohne dass du sie erledigst. Kamerplanter markiert sie als übersprungen.

```yaml
service: kamerplanter.dismiss_task_suggestion
data:
  task_key: "task_20260321_abc123"
  reason: "Morgen soll es regnen"
```

| Parameter | Pflicht | Beschreibung |
|-----------|---------|-------------|
| `task_key` | Ja | Key des Vorschlags |
| `reason` | Nein | Warum du ihn verwirfst, bis zu 500 Zeichen. Kamerplanter speichert den Grund als Notiz der Aufgabe |
| `entry_id` | Nein | Bestimmte Instanz gezielt ansprechen (nur bei mehreren Instanzen nötig) |

---

## `kamerplanter.reopen_task`

Setzt eine erledigte oder übersprungene Aufgabe wieder auf offen. Die Integration kennt nur offene Aufgaben, den Key gibst du deshalb selbst an, zum Beispiel aus dem [Event `kamerplanter_task_completed`](entities.md#events). Ein verworfener Vorschlag kommt als Vorschlag zurück.

```yaml
service: kamerplanter.reopen_task
data:
  task_key: "task_20260321_abc123"
  undo: true
```

| Parameter | Pflicht | Beschreibung |
|-----------|---------|-------------|
| `task_key` | Ja | Key der geschlossenen Aufgabe |
| `undo` | Nein | Auch den Pflegeeintrag zurücknehmen, den das Erledigen erfasst hat (Standard: `false`) |
| `entry_id` | Nein | Bestimmte Instanz gezielt ansprechen (nur bei mehreren Instanzen nötig) |

!!! note "Wer das darf"
    Diese drei Services brauchen in Kamerplanter mindestens die Rolle Grower. Mit `undo: true` hat das Konto, das die Aufgabe erledigt hat, zehn Minuten Zeit; ein Konto mit der Rolle Lead kann das jederzeit.

---

## `kamerplanter.refresh_data`

Erzwingt erneutes Polling aller 6 Coordinators. Nutze ihn nach manuellen Änderungen im Kamerplanter-Backend.

```yaml
service: kamerplanter.refresh_data
```

---

## `kamerplanter.clear_cache`

Leert den Coordinator-Cache. Das erzwingt einen vollständigen Neuaufbau aller Daten.

```yaml
service: kamerplanter.clear_cache
```

!!! warning "Cache leeren"
    Dieser Service löscht alle zwischengespeicherten Daten. Danach lädt er alles neu vom Backend. Verwende ihn nur bei Datenproblemen. Im Normalbetrieb reicht `refresh_data`.
