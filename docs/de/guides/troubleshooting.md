---
title: Fehlerbehebung
audience:
  - self-hosting-admin
  - ha-end-users
content_mode: troubleshooting
track: user-docs
last_updated: 2026-12-27
---
# Fehlerbehebung

## Häufige Fehler

| Fehler | Ursache | Lösung |
|--------|---------|---------|
| "Kamerplanter nicht erreichbar" | Backend offline oder URL falsch | URL prüfen, Backend starten |
| "API-Key ungültig" | Key widerrufen oder falsch | Neuen API-Key in Kamerplanter generieren, dann [erneut authentifizieren](setup.md#erneute-authentifizierung-neukonfiguration) |
| "Kamerplanter verweigert den Zugriff (HTTP 403)" oder Reparatur-Hinweis „Kein Zugriff auf den Kamerplanter-Mandanten" | Der API-Key ist gültig, aber das Konto hat keinen Zugriff auf den Tenant | In Kamerplanter prüfen: Tenant existiert und ist aktiv, das Konto ist dort aktives Mitglied, der API-Key ist nicht auf einen anderen Tenant beschränkt. Ein neuer API-Key für dasselbe Konto hilft nicht |
| "Deine Kamerplanter-Rolle darf keine Pflegeerinnerungen bestätigen" | Die Rolle des Kontos darf nicht bearbeiten | API-Key eines Kontos mit Bearbeitungsrechten verwenden |
| Entdecktes Backend lässt sich nicht verbinden | Die vorgeschlagene URL stimmt nicht (HTTPS, Reverse Proxy) | URL im Dialog korrigieren, siehe [Einrichtung](setup.md#automatische-erkennung-im-netzwerk) |
| Entity zeigt "unavailable" | Coordinator-Update fehlgeschlagen | Logs prüfen, Polling-Intervall erhöhen |
| Integration lädt nicht | Verzeichnisstruktur falsch | Pfad prüfen: `custom_components/kamerplanter/manifest.json` |
| Entities fehlen nach Update | Cache veraltet | Service [`kamerplanter.clear_cache`](services.md#kamerplanterclear_cache) aufrufen |

---

## Diagnostics

Die Diagnosedaten findest du unter **Einstellungen** > **Integrationen** > **Kamerplanter** > **Diagnostik**.

Die Diagnostics haben drei Teile:

- **Konfiguration:** die URL, der Tenant und deine Optionen. API-Keys maskiert HA für dich.
- **Zähler:** wie viele Pflanzen, Standorte, Runs, überfällige und offene Aufgaben sowie Sites mit Wetterdaten die Integration kennt.
- **Polling-Intervalle:** das Intervall jedes Coordinators in Sekunden.

!!! tip "Bug-Reports"
    Hänge die Diagnostics-Datei an einen Bug-Report. Sie enthält alles Nötige, aber keine Geheimnisse.

---

## Logs prüfen

=== "configuration.yaml"

    ```yaml
    logger:
      logs:
        custom_components.kamerplanter: debug
    ```

=== "HA-UI"

    **Einstellungen** > **System** > **Protokolle** und nach `kamerplanter` filtern.

!!! info "Debug-Logging deaktivieren"
    Debug-Logging erzeugt viele Log-Einträge. Setze die Stufe nach der Fehlersuche wieder auf `info` oder `warning`.
