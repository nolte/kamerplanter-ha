---
title: Architektur
audience:
  - maintainers
content_mode: explanation
track: developer-docs
last_updated: 2027-01-01
---
# Architektur

## Übersicht

```mermaid
flowchart TB
    subgraph HA["Home Assistant"]
        CF["Config Flow"] --> API["API Client\napi.py"]
        API --> C1["Plant Coordinator"]
        API --> C2["Location Coordinator"]
        API --> C3["Run Coordinator"]
        API --> C4["Task Coordinator"]
        API --> C5["IPM Coordinator"]
        API --> C6["Weather Coordinator"]
        C1 --> S["Sensors\nsensor.py"]
        C1 --> BS["Binary Sensors\nbinary_sensor.py"]
        C2 --> S
        C3 --> S
        C4 --> S
        C4 --> BS
        C5 --> S
        C5 --> BS
        C6 --> BS
        C4 --> CAL["Calendar\ncalendar.py"]
        C4 --> TODO["Todo\ntodo.py"]
        S --> CARDS["Lovelace Cards\nwww/*.js"]
    end
    API -->|REST API| KP["Kamerplanter Backend"]
```

---

## Komponenten

Die Daten fließen in eine Richtung. Die Kette hat vier Stufen:

- Der API-Client holt die Daten vom Backend.
- Die Coordinators planen diese Abrufe.
- Die Entity-Plattformen stellen die Daten als HA-Entities bereit.
- Die Lovelace-Cards zeigen diese Entities an.

### API Client (`api.py`)

- aiohttp-basierter HTTP-Client gegen das Kamerplanter-Backend
- Tenant-scoped Endpunkte via `_tenant_prefix`
- Fehlerbehandlung mit `KamerplanterApiError`: HTTP 401 führt zur Reauthentifizierung, HTTP 403 nicht (`KamerplanterPermissionError`; ohne Zugriff auf den Tenant erscheint ein Reparatur-Hinweis)
- Listen-Endpunkte werden seitenweise gelesen (200 Zeilen pro Seite, höchstens 10 Seiten). Eine an dieser Grenze abgeschnittene Liste ist als `truncated` markiert, und das Aufräumen der Geräte wird dann übersprungen

### Coordinators (`coordinator.py`)

Sechs `DataUpdateCoordinator`-Instanzen, jede mit eigenem Intervall. Der Coordinator ist [HAs eingebauter Polling-Manager](https://developers.home-assistant.io/docs/integration_fetching_data/):

| Coordinator | Daten | Standard-Intervall |
|-------------|-------|-------------------|
| **Plant** | Pflanzen, Phasen, Dosierungen | 300s |
| **Location** | Standorte, Tanks, Befüllungen, Tank-Warnungen, Tank-Wartung | 300s |
| **Run** | Pflanzdurchläufe, Run-Status, Pflanzenanzahl | 300s |
| **Task** | Offene Aufgaben (anstehend und begonnen), auch die überfälligen | 300s |
| **IPM** (Integrierter Pflanzenschutz) | Schädlingsdruck, Karenz (Wartezeit vor der Ernte), Erntesicherheit | 120s |
| **Weather** | Frostvorhersage und Wasserbilanz pro Site | 1800s |

!!! info "Warum 6 Coordinators?"
    Die Coordinators sind getrennt. So fragt die Integration Schädlingsdaten (120s) häufiger und die Wettervorhersage (1800s) seltener ab als Stammdaten (300s). Jeder Coordinator hat einen eigenen Fehler-Counter und eine eigene Recovery.

### Entity-Plattformen

| Datei | Plattform | Entities | Coordinators |
|-------|-----------|----------|----------------|
| `sensor.py` | `sensor` | Pflanzen, Runs, Standorte, Tanks, Sites, Server | Plant, Location, Run, Task, IPM, Weather |
| `binary_sensor.py` | `binary_sensor` | Attention, Care, Erntefreigabe, Schädlingsalarm, Tank-Problem, Frost | Task, IPM, Location, Weather |
| `calendar.py` | `calendar` | Phasen, Aufgaben | Plant, Task |
| `todo.py` | `todo` | Aufgabenliste | Task |
| `button.py` | `button` | Refresh All | — |

### Custom Lovelace Cards (`www/`)

5 Vanilla-JS-Cards (HTMLElement + Shadow DOM), auto-registriert beim Setup:

- `kamerplanter-plant-card.js`
- `kamerplanter-mix-card.js`
- `kamerplanter-tank-card.js`
- `kamerplanter-care-card.js`
- `kamerplanter-houseplant-card.js`

---

## Styleguide

Alle Codeänderungen folgen dem Styleguide: [`spec/style-guides/HA-INTEGRATION.md`](https://github.com/nolte/kamerplanter-ha/blob/main/spec/style-guides/HA-INTEGRATION.md)

Wichtigste Patterns:

- **runtime_data** statt `hass.data[DOMAIN]`
- **EntityDescription** statt individueller Entity-Klassen
- **Entity-IDs** werden von HA generiert, nie manuell gesetzt
- **icons.json** statt `_attr_icon`
- **DeviceInfo** mit `via_device` zum Server-Hub
