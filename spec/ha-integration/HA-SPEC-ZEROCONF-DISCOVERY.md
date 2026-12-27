# Spezifikation: mDNS/Zeroconf Auto-Discovery

```yaml
ID: HA-SPEC-ZEROCONF
Titel: Auto-Discovery des Kamerplanter Backends via mDNS/Zeroconf
Status: Spezifiziert
Version: 1.0
Datum: 2026-04-15
Behebt: -
Abhaengigkeiten: HA-SPEC-CONFIG (Config Flow muss bereits migriert sein)
Scope: manifest.json, config_flow.py, const.py, strings.json, translations/, Backend (python-zeroconf)
Style Guide: spec/style-guides/HA-INTEGRATION.md §8
```

---

## 1. Ziel

Kamerplanter-Backend-Instanzen sollen sich im lokalen Netzwerk per mDNS annoncieren, sodass Home Assistant sie automatisch erkennt und dem User zur Einrichtung vorschlaegt. Der manuelle Config Flow (`async_step_user`) bleibt als Fallback fuer nicht-lokale Instanzen bestehen.

---

## 2. Uebersicht

```
┌──────────────────────┐        mDNS Announcement         ┌──────────────────┐
│  Kamerplanter        │  _kamerplanter._tcp.local.        │  Home Assistant   │
│  Backend             │ ──────────────────────────────►   │  Zeroconf         │
│  (FastAPI + zeroconf)│  TXT: version, mode, api_path,    │  Listener         │
│                      │       instance_id                 │                   │
└──────────────────────┘                                   └────────┬─────────┘
                                                                    │
                                                           manifest.json match
                                                                    │
                                                                    ▼
                                                           ┌──────────────────┐
                                                           │  config_flow.py  │
                                                           │  async_step_     │
                                                           │  zeroconf()      │
                                                           └──────────────────┘
                                                                    │
                                                           Bestaetigung durch
                                                           User + API-Key
                                                                    │
                                                                    ▼
                                                           ┌──────────────────┐
                                                           │  ConfigEntry     │
                                                           │  wird erstellt   │
                                                           └──────────────────┘
```

---

## 3. mDNS Service-Definition

### 3.1 Service Type

```
_kamerplanter._tcp.local.
```

### 3.2 TXT-Records

Das Backend MUSS folgende TXT-Records im mDNS-Announcement mitliefern:

| Key | Pflicht | Beispiel | Beschreibung |
|-----|---------|----------|-------------|
| `version` | Ja | `0.8.2` | Backend-Version (Semver) |
| `mode` | Ja | `full` / `light` | Server-Modus (bestimmt ob API-Key noetig) |
| `api_path` | Ja | `/api` | API-Basispfad (fuer Reverse-Proxy-Szenarien) |
| `tenant` | Nein | `my-garden` | Tenant-Slug, falls Single-Tenant-Instanz. Die HA-Integration wertet diesen Record nicht aus; sie fragt den Tenant immer vom Server ab |
| `instance_id` | Ja | `kp-abc123` | Eindeutige Instanz-ID (fuer Duplikat-Erkennung) |

### 3.3 Beispiel-Announcement

```
Service: Kamerplanter Backend
Type: _kamerplanter._tcp.local.
Host: kamerplanter-server.local
Port: 8000
TXT:
  version=0.8.2
  mode=full
  api_path=/api
  instance_id=kp-abc123
```

---

## 4. Backend-Seite: mDNS-Service registrieren

### 4.1 Dependency

```
python-zeroconf >= 0.131.0
```

### 4.2 Service-Registrierung (Lifecycle)

Das Backend registriert den mDNS-Service beim Start und deregistriert ihn beim Shutdown. Die Registrierung erfolgt als FastAPI Lifespan-Event.

```python
# backend: app/services/mdns.py

import socket
from zeroconf import ServiceInfo, Zeroconf


def create_service_info(
    *,
    port: int,
    version: str,
    mode: str,
    api_path: str = "/api",
    instance_id: str,
    tenant: str | None = None,
) -> ServiceInfo:
    """Create mDNS ServiceInfo for Kamerplanter backend."""
    properties: dict[str, str] = {
        "version": version,
        "mode": mode,
        "api_path": api_path,
        "instance_id": instance_id,
    }
    if tenant:
        properties["tenant"] = tenant

    hostname = socket.gethostname()

    return ServiceInfo(
        type_="_kamerplanter._tcp.local.",
        name=f"Kamerplanter ({hostname})._kamerplanter._tcp.local.",
        port=port,
        properties=properties,
        server=f"{hostname}.local.",
    )


class MdnsAnnouncer:
    """Manages mDNS service announcement lifecycle."""

    def __init__(self, service_info: ServiceInfo) -> None:
        self._info = service_info
        self._zeroconf: Zeroconf | None = None

    async def start(self) -> None:
        """Register mDNS service."""
        self._zeroconf = Zeroconf()
        self._zeroconf.register_service(self._info)

    async def stop(self) -> None:
        """Unregister mDNS service."""
        if self._zeroconf:
            self._zeroconf.unregister_service(self._info)
            self._zeroconf.close()
```

### 4.3 Lifespan-Integration

```python
# backend: app/main.py (Auszug)

from contextlib import asynccontextmanager

@asynccontextmanager
async def lifespan(app: FastAPI):
    # ... bestehender Startup-Code ...
    mdns = MdnsAnnouncer(create_service_info(
        port=settings.port,
        version=settings.version,
        mode=settings.server_mode,
        instance_id=settings.instance_id,
        tenant=settings.default_tenant if settings.single_tenant else None,
    ))
    await mdns.start()
    yield
    await mdns.stop()
```

### 4.4 Konfiguration

Die mDNS-Announcement MUSS per Konfiguration deaktivierbar sein (z.B. fuer Cloud-Deployments):

```env
KAMERPLANTER_MDNS_ENABLED=true    # default: true
KAMERPLANTER_INSTANCE_ID=kp-abc123  # auto-generiert falls leer
```

---

## 5. HA-Seite: manifest.json

### 5.1 Zeroconf-Eintrag hinzufuegen

```json
{
  "domain": "kamerplanter",
  "name": "Kamerplanter",
  "codeowners": ["@nolte"],
  "config_flow": true,
  "documentation": "https://github.com/nolte/kamerplanter-ha",
  "iot_class": "local_polling",
  "issue_tracker": "https://github.com/nolte/kamerplanter-ha/issues",
  "integration_type": "hub",
  "loggers": ["custom_components.kamerplanter"],
  "requirements": [],
  "version": "0.1.0",
  "preload_platforms": false,
  "zeroconf": ["_kamerplanter._tcp.local."]
}
```

**Aenderungen gegenueber Ist-Zustand:**
- `"zeroconf": ["_kamerplanter._tcp.local."]` — Neu
- `"iot_class"`: `"cloud_polling"` → `"local_polling"` — Aenderung, da Discovery nur im lokalen Netz funktioniert

### 5.2 iot_class Entscheidung

| Szenario | iot_class | Begruendung |
|----------|-----------|-------------|
| Nur lokale Instanzen (mDNS) | `local_polling` | Backend laeuft im LAN |
| Gemischt (lokal + Cloud) | `local_polling` | Discovery impliziert lokales Primaer-Szenario |
| Nur Cloud (kein mDNS) | `cloud_polling` | Kein Discovery, nur manueller Flow |

Da mDNS per Definition lokal ist, wird `local_polling` als `iot_class` gesetzt. Nutzer, die eine Cloud-Instanz manuell konfigurieren, sind ein Sonderfall — `local_polling` ist trotzdem korrekt, da die Integration primaer fuer lokale Nutzung vorgesehen ist.

---

## 6. HA-Seite: Config Flow Erweiterung

### 6.1 Neuer Discovery Step

```python
# config_flow.py (Auszug; die Helfer _async_validate_connection, _async_finish
# und _async_create_tenant_entry teilt sich der Discovery-Flow mit async_step_user)

from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

class KamerplanterConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_zeroconf(
        self, discovery_info: ZeroconfServiceInfo
    ) -> ConfigFlowResult:
        """Handle mDNS/Zeroconf discovery of a Kamerplanter backend."""
        properties = discovery_info.properties

        # Ein TXT-Record ohne Wert kommt als None an
        instance_id = properties.get("instance_id")
        if not instance_id:
            return self.async_abort(reason="missing_instance_id")

        self._base_url = self._build_url(discovery_info)
        # Bekannter Server (gleiche instance_id ODER gleiche Adresse): Abbruch,
        # der bestehende Eintrag bleibt unveraendert
        self._abort_if_server_configured(discovery_info, instance_id)

        # Identifiziert nur die Discovery selbst (parallele oder ignorierte).
        # Der Eintrag bekommt seine unique_id erst, wenn URL und Tenant feststehen.
        await self.async_set_unique_id(instance_id)
        self._abort_if_unique_id_configured()

        # TXT-Werte sendet ein beliebiges Geraet im Netz: nur ein wohlgeformter
        # Pfad wird uebernommen, die Version wird nur angezeigt.
        api_path = properties.get("api_path") or ""
        version = properties.get("version") or ""
        self._api_path = (
            api_path if API_PATH_RE.fullmatch(api_path) else DEFAULT_API_PATH
        )
        self._server_version = version if _VERSION_RE.fullmatch(version) else "unknown"
        self._light_mode = properties.get("mode") == "light"
        self._instance_id = instance_id

        self.context["title_placeholders"] = {"url": self._base_url}

        # Kein Verbindungstest an dieser Stelle: die URL ist geraten, und eine
        # falsche muss im Formular korrigierbar sein, statt die Discovery zu verbergen.
        return await self.async_step_discovery_confirm()

    @callback
    def _abort_if_server_configured(
        self, discovery_info: ZeroconfServiceInfo, instance_id: str
    ) -> None:
        """Abort if an entry of the announced server exists (entry stays as it is)."""
        if any(
            entry.data.get(CONF_INSTANCE_ID) == instance_id
            or self._is_announced_address(entry.data.get(CONF_URL, ""), discovery_info)
            for entry in self._async_current_entries(include_ignore=False)
        ):
            raise AbortFlow("already_configured")

    async def async_step_discovery_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Let the user check the URL and enter the API key."""
        errors: dict[str, str] = {}

        if user_input is not None:
            self._base_url = user_input[CONF_URL].rstrip("/")
            self._api_key = user_input.get(CONF_API_KEY) or None
            # Health-Check, Key-Pruefung (/users/me) und Tenant-Liste wie im
            # manuellen Flow; Fehler erscheinen im Formular
            errors = await self._async_validate_connection()
            if not errors:
                # Ein Tenant: Eintrag anlegen. Mehrere: async_step_tenant
                return await self._async_finish()

        return self.async_show_form(
            step_id="discovery_confirm",
            data_schema=self._discovery_confirm_schema(),
            description_placeholders=self._discovery_placeholders(),
            errors=errors,
        )

    # --- Helpers ---

    @staticmethod
    def _build_url(discovery_info: ZeroconfServiceInfo) -> str:
        """Guess the base URL of a discovered backend.

        The backend does not announce a scheme: https on port 443, http elsewhere.
        """
        port = discovery_info.port
        scheme = "https" if port == 443 else "http"
        url = URL.build(scheme=scheme, host=discovery_info.host, port=port)
        return str(url).rstrip("/")

    def _discovery_confirm_schema(self) -> vol.Schema:
        """Schema for discovery confirmation (URL, plus API key in full mode)."""
        schema: dict[vol.Marker, Any] = {
            vol.Required(CONF_URL, default=self._base_url): str
        }
        if not self._light_mode:
            schema[vol.Required(CONF_API_KEY)] = str
        return vol.Schema(schema)

    def _discovery_placeholders(self) -> dict[str, str]:
        """Placeholders for discovery confirmation description."""
        return {
            "version": self._server_version,
            "mode": "Light" if self._light_mode else "Full",
        }
```

Abweichungen vom urspruenglichen Entwurf dieser Spezifikation:

- **Kein Health-Check vor dem Dialog.** Die URL ist geraten. Eine nicht erreichbare URL ist ein Formularfehler (`cannot_connect`) im Schritt `discovery_confirm` und dort korrigierbar; die Discovery wird nicht abgebrochen.
- **Die URL ist im Dialog editierbar.** Die Ankuendigung nennt kein Schema und keinen Reverse Proxy.
- **Der TXT-Record `tenant` wird ignoriert.** Der Tenant wird immer vom Server abgefragt (`GET /tenants` mit dem eingegebenen Key).
- **`api_path` und `version` werden validiert.** Ein nicht wohlgeformter `api_path` faellt auf den Default zurueck, eine nicht wohlgeformte Version wird als `unknown` angezeigt.
- **HTTP 403** ist im Formular der Fehler `access_denied`, nicht `invalid_auth`.

### 6.2 Unique-ID-Schema

Manuelle Einrichtung und Discovery verwenden dieselbe, URL-basierte Unique ID. Die `instance_id` wird zusaetzlich in `config_entry.data` gespeichert und dient der Wiedererkennung des Servers.

| Quelle | Unique ID Format | Beispiel |
|--------|-----------------|----------|
| Manuell (`async_step_user`) | `{base_url}_{tenant_slug}` | `http://192.168.1.50:8000_my-garden` |
| Discovery (`async_step_zeroconf`) | `{base_url}_{tenant_slug}` (mit der im Dialog bestaetigten URL) | `http://192.168.1.50:8000_my-garden` |

Waehrend des laufenden Discovery-Flows traegt der Flow die `instance_id` als vorlaeufige Unique ID; sie identifiziert nur die Discovery selbst (parallele oder ignorierte Ankuendigungen). Eintraege, die fruehere Versionen aus einer Discovery mit `{instance_id}_{tenant_slug}` angelegt haben, bleiben gueltig: beim Anlegen werden zusaetzlich gespeicherte URL und Tenant verglichen (`_async_abort_entries_match`).

Eine Ankuendigung aendert **nie** einen bestehenden Eintrag (kein `updates=...`), siehe Abschnitt 9.

---

## 7. HA-Seite: strings.json Erweiterung

```json
{
  "config": {
    "flow_title": "Kamerplanter ({url})",
    "step": {
      "discovery_confirm": {
        "title": "Kamerplanter discovered",
        "description": "A Kamerplanter backend announced itself on your network (version {version}, mode: {mode}).\n\nThe announcement does not say whether the backend uses HTTPS or a reverse proxy, so the URL below is a suggestion. Check it and correct it if needed.",
        "data": {
          "url": "URL",
          "api_key": "API Key (kp_...)"
        }
      }
    },
    "abort": {
      "missing_instance_id": "The discovered service is missing a required instance ID",
      "already_configured": "This Kamerplanter instance is already configured"
    }
  }
}
```

**Hinweis:** Die bestehenden Step-Eintraege (`user`, `tenant`, `reauth_confirm`, `reconfigure`) bleiben unveraendert. Nur `discovery_confirm` und die neuen Abort-Reasons werden hinzugefuegt.

---

## 8. HA-Seite: const.py Erweiterung

```python
# Zeroconf / Discovery
MDNS_SERVICE_TYPE = "_kamerplanter._tcp.local."
CONF_INSTANCE_ID = "instance_id"
```

`CONF_INSTANCE_ID` wird in `config_entry.data` gespeichert, damit spaetere Flows (Reauth, Reconfigure) die Instanz-ID kennen.

### 8.1 _create_entry Anpassung

```python
def _create_entry(self, tenant_slug: str | None = None) -> ConfigFlowResult:
    title = "Kamerplanter"
    if tenant_slug:
        title = f"Kamerplanter ({tenant_slug})"

    data: dict[str, Any] = {
        CONF_URL: self._base_url,
        CONF_LIGHT_MODE: self._light_mode,
    }
    if self._api_key:
        data[CONF_API_KEY] = self._api_key
    if tenant_slug:
        data[CONF_TENANT_SLUG] = tenant_slug
    # ★ Neu: instance_id bei Discovery-basierter Einrichtung
    if self._instance_id:
        data[CONF_INSTANCE_ID] = self._instance_id
    # Nur ein vom Default abweichender api_path wird gespeichert
    if self._api_path and self._api_path != DEFAULT_API_PATH:
        data[CONF_API_PATH] = self._api_path

    return self.async_create_entry(title=title, data=data)
```

---

## 9. IP-Aenderungs-Handling

Wenn ein bereits konfiguriertes Backend eine neue IP bekommt (DHCP-Lease-Wechsel, Neustart), sendet es ein neues mDNS-Announcement. HA ruft erneut `async_step_zeroconf` auf.

Durch `_abort_if_server_configured()` passiert Folgendes:

1. HA erkennt den Server an der gespeicherten `instance_id` oder daran, dass die URL eines Eintrags auf die angekuendigte Adresse (Host/IP + Port) zeigt
2. Der Flow wird mit `already_configured` abgebrochen (kein neuer Eintrag)
3. Die bestehende Config Entry bleibt **unveraendert**

**Eine Ankuendigung verschiebt nie einen Eintrag.** Ein mDNS-Announcement ist nicht authentifiziert: wuerde die Integration der Ankuendigung an eine neue Adresse folgen, ginge der gespeicherte API-Key an jeden, der die `instance_id` ankuendigt. Ein umgezogener Server wird ueber **Reconfigure** eingetragen; dort wird der gespeicherte Key gegen die neue Adresse geprueft.

---

## 10. Sicherheit

### 10.1 API-Key wird NICHT per mDNS uebertragen

Der API-Key wird ausschliesslich im Config Flow ueber die HA-UI eingegeben. mDNS-TXT-Records enthalten niemals Credentials.

### 10.2 Health-Check bei Bestaetigung

Der Health-Check laeuft erst, wenn der User den Discovery-Dialog absendet, und zwar gegen die im Dialog bestaetigte URL. Ist das Backend nicht erreichbar, zeigt das Formular den Fehler `cannot_connect`; der User korrigiert die URL und sendet erneut. Vor dem Dialog findet kein Verbindungstest statt, weil die vorgeschlagene URL nur geraten ist.

TXT-Werte gelten als nicht vertrauenswuerdig: `api_path` und `version` werden gegen ein Muster geprueft, bevor sie verwendet oder angezeigt werden.

### 10.3 Instance-ID Validierung

Ohne `instance_id` im TXT-Record wird der Discovery-Flow sofort abgebrochen (`missing_instance_id`). Dies verhindert, dass fremde Services mit demselben Service-Type faelschlicherweise als Kamerplanter erkannt werden.

---

## 11. Testszenarien

### 11.1 Unit Tests (config_flow)

| Test | Beschreibung |
|------|-------------|
| `test_zeroconf_flow_success_full_mode` | Discovery mit mode=full, User gibt API-Key ein, Entry wird erstellt |
| `test_zeroconf_flow_light_mode_skips_api_key` | Discovery mit mode=light, kein API-Key noetig, Entry wird erstellt |
| `test_zeroconf_flow_ignores_announced_tenant` | tenant im TXT-Record wird ignoriert, der Tenant kommt vom Server |
| `test_zeroconf_flow_duplicate_instance_aborts` | Bereits konfigurierte instance_id → abort(already_configured) |
| `test_zeroconf_flow_manual_entry_aborts` | Manuell eingerichteter Server an der angekuendigten Adresse → abort(already_configured) |
| `test_zeroconf_flow_never_moves_an_entry` | Bekannte instance_id mit neuer IP → Abbruch, bestehende Entry bleibt unveraendert |
| `test_zeroconf_flow_unreachable_guess_is_correctable` | Health-Check schlaegt fehl → Formularfehler `cannot_connect`, URL korrigierbar |
| `test_zeroconf_flow_guesses_scheme_from_port` | Port 443 → `https`, sonst `http` |
| `test_zeroconf_flow_keeps_user_chosen_url` | Im Dialog geaenderte URL wird gespeichert |
| `test_zeroconf_flow_missing_instance_id_aborts` | Kein instance_id im TXT → abort(missing_instance_id) |
| `test_zeroconf_flow_only_keeps_well_formed_txt_values` | Nicht wohlgeformter `api_path` / `version` wird verworfen |
| `test_zeroconf_flow_unique_id_matches_manual_setup` | Discovery und manueller Flow erzeugen dieselbe Unique ID |

### 11.2 Integrationstests (Backend)

| Test | Beschreibung |
|------|-------------|
| `test_mdns_service_registered_on_startup` | Service wird beim Start registriert |
| `test_mdns_service_unregistered_on_shutdown` | Service wird beim Shutdown deregistriert |
| `test_mdns_disabled_by_config` | `MDNS_ENABLED=false` → kein Service registriert |
| `test_mdns_txt_records_complete` | Alle Pflicht-TXT-Records vorhanden |

---

## 12. Umsetzungsreihenfolge

### Phase 1: Backend (Kamerplanter-Repository)

1. `python-zeroconf` als optionale Dependency hinzufuegen
2. `app/services/mdns.py` implementieren (MdnsAnnouncer, create_service_info)
3. Lifespan-Integration in `app/main.py`
4. Konfiguration: `MDNS_ENABLED`, `INSTANCE_ID` in Settings
5. Tests fuer mDNS-Registrierung/Deregistrierung

### Phase 2: HA-Integration (dieses Repository)

6. `const.py`: `MDNS_SERVICE_TYPE`, `CONF_INSTANCE_ID` hinzufuegen
7. `manifest.json`: `zeroconf` und `iot_class` aktualisieren
8. `config_flow.py`: `async_step_zeroconf`, `async_step_discovery_confirm` implementieren
9. `config_flow.py`: `_create_entry` um `instance_id` erweitern
10. `strings.json` + `translations/`: Discovery-Texte hinzufuegen
11. Tests fuer alle Discovery-Szenarien

---

## 13. Akzeptanzkriterien

- [ ] Backend annonciert `_kamerplanter._tcp.local.` per mDNS beim Start
- [ ] Backend deregistriert den Service sauber beim Shutdown
- [ ] mDNS kann per Config deaktiviert werden
- [ ] TXT-Records enthalten version, mode, api_path, instance_id
- [ ] HA erkennt den Service automatisch und zeigt Discovery-Dialog
- [ ] Discovery-Dialog zeigt Version und Modus des Backends und eine editierbare URL als Vorschlag
- [ ] API-Key-Eingabe im Discovery-Dialog (nur im Full-Mode)
- [ ] Tenant-Auswahl im Discovery-Dialog (nur bei Multi-Tenant)
- [ ] Bereits konfigurierte Instanzen werden nicht erneut angeboten
- [ ] Eine Ankuendigung aendert nie eine bestehende Config Entry; ein umgezogener Server wird per Reconfigure eingetragen
- [ ] Manueller Config Flow (`async_step_user`) funktioniert weiterhin
- [ ] Alle Unit Tests bestanden
