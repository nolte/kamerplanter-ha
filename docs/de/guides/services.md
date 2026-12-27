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

Die Integration stellt 8 Services bereit. Nutze diese Services in Automationen, Scripts und der Entwicklerkonsole.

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

Bestätigt eine Pflege-Erinnerung oder verwirft ihre Benachrichtigung. Der Service zielt auf Actionable Notifications über die HA Companion App.

!!! info "Actionable Notifications"
    Das sind interaktive Benachrichtigungen mit Antwort-Buttons. Du tippst direkt in der Benachrichtigung auf eine Aktion.

```yaml
service: kamerplanter.confirm_care
data:
  notification_key: "notif_20260321_abc123"
  action: confirmed
```

| Parameter | Pflicht | Beschreibung |
|-----------|---------|-------------|
| `notification_key` | Ja | Key der Benachrichtigung |
| `action` | Nein | `confirmed` (Standard) bestätigt die Pflege. `skipped` verwirft nur die Benachrichtigung |

!!! note "Nur eigene Benachrichtigungen"
    Das Backend findet nur Benachrichtigungen, die an das Konto des API-Schlüssels gerichtet sind. Für die Benachrichtigung eines anderen Kontos bekommst du die Meldung, dass sie nicht gefunden wurde.

!!! warning "`skipped` überspringt keine Aufgabe"
    Mit `skipped` bleibt die Pflege-Aufgabe offen und fällig. Um eine Aufgabe wirklich zu überspringen, nutze [`skip_task`](#kamerplanterskip_task).

!!! example "In Kombination mit Actionable Notification"
    Siehe [Automationen: Actionable Care Notification](automations.md#actionable-care-notification) für ein vollständiges Beispiel.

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

## `kamerplanter.refresh_data`

Erzwingt erneutes Polling aller 7 Coordinators. Nutze ihn nach manuellen Änderungen im Kamerplanter-Backend.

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
