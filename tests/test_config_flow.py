"""Tests for the Kamerplanter config flow."""

from __future__ import annotations

from ipaddress import IPv4Address
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant import config_entries
from homeassistant.const import CONF_URL
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from custom_components.kamerplanter.api import (
    KamerplanterAuthError,
    KamerplanterConnectionError,
    KamerplanterPermissionError,
    KamerplanterTenantAccessError,
)
from custom_components.kamerplanter.const import (
    CONF_API_KEY,
    CONF_API_PATH,
    CONF_INSTANCE_ID,
    CONF_TENANT_SLUG,
    DOMAIN,
)
from pytest_homeassistant_custom_component.common import MockConfigEntry

from .conftest import load_fixture


@pytest.fixture(autouse=True)
def _bypass_integration_setup():
    """Stop HA from really setting up the entry after a successful flow.

    These tests assert the flow result, not the runtime setup. Without this,
    HA loads the created entry, the coordinator makes a real network call, and
    pytest-homeassistant-custom-component blocks the socket (HASocketBlockedError),
    failing the test in teardown.
    """
    with patch("custom_components.kamerplanter.async_setup_entry", return_value=True):
        yield


def _make_zeroconf_info(
    *,
    instance_id: str = "kp-homelab-01",
    version: str = "1.0.0",
    mode: str = "full",
    api_path: str = "/api",
    tenant: str | None = None,
    host: str = "192.168.1.42",
    port: int = 8000,
    extra: dict[str, str | None] | None = None,
) -> ZeroconfServiceInfo:
    """Build discovery info with the TXT records the backend announces.

    ``extra`` overrides or adds records (``None`` = a key without a value).
    """
    properties: dict[str, str | None] = {
        "version": version,
        "mode": mode,
        "api_path": api_path,
    }
    if instance_id:
        properties["instance_id"] = instance_id
    if tenant is not None:
        properties["tenant"] = tenant
    properties.update(extra or {})

    ip = IPv4Address(host)
    return ZeroconfServiceInfo(
        ip_address=ip,
        ip_addresses=[ip],
        port=port,
        hostname=f"{instance_id or 'kamerplanter'}.local.",
        type="_kamerplanter._tcp.local.",
        name=f"Kamerplanter ({instance_id or 'unknown'})._kamerplanter._tcp.local.",
        properties=properties,
    )


def _suggested_url(result) -> str:
    """Return the URL the discovery form is prefilled with."""
    return result["data_schema"]({CONF_API_KEY: "kp_test"})[CONF_URL]


async def _discover(hass: HomeAssistant, **kwargs):
    """Start a discovery flow."""
    return await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ZEROCONF},
        data=_make_zeroconf_info(**kwargs),
    )


def _add_entry(
    hass: HomeAssistant,
    *,
    unique_id: str,
    url: str,
    tenant: str = "garden",
    instance_id: str | None = None,
) -> MockConfigEntry:
    """Add a configured entry."""
    data = {
        CONF_URL: url,
        CONF_API_KEY: "kp_existing",
        CONF_TENANT_SLUG: tenant,
        "light_mode": False,
    }
    if instance_id:
        data[CONF_INSTANCE_ID] = instance_id
    entry = MockConfigEntry(domain=DOMAIN, unique_id=unique_id, data=data)
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
def mock_api_cls():
    """Patch the KamerplanterApi class in config_flow."""
    with patch("custom_components.kamerplanter.config_flow.KamerplanterApi") as cls:
        api = cls.return_value
        api.async_get_health = AsyncMock(return_value=load_fixture("health.json"))
        api.async_get_current_user = AsyncMock(
            return_value=load_fixture("user_me.json")
        )
        api.async_get_tenants = AsyncMock(
            return_value=[{"slug": "garden", "name": "My Garden"}]
        )
        api.async_check_tenant_access = AsyncMock(return_value=None)
        yield api


async def test_user_flow_success_single_tenant(
    hass: HomeAssistant, mock_api_cls
) -> None:
    """Test successful user config flow with single tenant."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_URL: "http://localhost:8000", CONF_API_KEY: "kp_test"},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Kamerplanter (garden)"
    assert result["data"][CONF_URL] == "http://localhost:8000"
    assert result["data"][CONF_API_KEY] == "kp_test"
    assert result["data"][CONF_TENANT_SLUG] == "garden"


async def test_user_flow_multi_tenant(hass: HomeAssistant, mock_api_cls) -> None:
    """Test user flow with multiple tenants shows tenant step."""
    mock_api_cls.async_get_tenants.return_value = [
        {"slug": "garden-1", "name": "Garden 1"},
        {"slug": "garden-2", "name": "Garden 2"},
    ]

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_URL: "http://localhost:8000", CONF_API_KEY: "kp_test"},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "tenant"


async def test_user_flow_cannot_connect(hass: HomeAssistant, mock_api_cls) -> None:
    """Test user flow with connection error."""
    from custom_components.kamerplanter.api import KamerplanterConnectionError

    mock_api_cls.async_get_health.side_effect = KamerplanterConnectionError("fail")

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_URL: "http://bad-host:8000", CONF_API_KEY: "kp_test"},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"]["base"] == "cannot_connect"


async def test_user_flow_invalid_auth(hass: HomeAssistant, mock_api_cls) -> None:
    """Test user flow with invalid API key."""
    from custom_components.kamerplanter.api import KamerplanterAuthError

    mock_api_cls.async_get_current_user.side_effect = KamerplanterAuthError("bad key")

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_URL: "http://localhost:8000", CONF_API_KEY: "kp_bad"},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"]["base"] == "invalid_auth"


async def test_user_flow_no_tenants(hass: HomeAssistant, mock_api_cls) -> None:
    """Test user flow when no tenants are available."""
    mock_api_cls.async_get_tenants.return_value = []

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_URL: "http://localhost:8000", CONF_API_KEY: "kp_test"},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"]["base"] == "no_tenants"


async def test_user_flow_light_mode(hass: HomeAssistant, mock_api_cls) -> None:
    """Test user flow in light mode (no API key required)."""
    mock_api_cls.async_get_health.return_value = {
        "status": "healthy",
        "version": "1.0.0",
        "mode": "light",
    }

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_URL: "http://localhost:8000"},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["light_mode"] is True


async def test_tenant_step(hass: HomeAssistant, mock_api_cls) -> None:
    """Test tenant selection step."""
    mock_api_cls.async_get_tenants.return_value = [
        {"slug": "garden-1", "name": "Garden 1"},
        {"slug": "garden-2", "name": "Garden 2"},
    ]

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_URL: "http://localhost:8000", CONF_API_KEY: "kp_test"},
    )
    assert result["step_id"] == "tenant"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_TENANT_SLUG: "garden-2"},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_TENANT_SLUG] == "garden-2"


# --- Zeroconf discovery flow ---


async def test_zeroconf_flow_success_full_mode(
    hass: HomeAssistant, mock_api_cls
) -> None:
    """Zeroconf discovery asks for API key and creates entry with instance_id."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ZEROCONF},
        data=_make_zeroconf_info(),
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "discovery_confirm"
    assert _suggested_url(result) == "http://192.168.1.42:8000"
    assert result["description_placeholders"]["mode"] == "Full"
    assert result["description_placeholders"]["version"] == "1.0.0"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_API_KEY: "kp_test"},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_URL] == "http://192.168.1.42:8000"
    assert result["data"][CONF_API_KEY] == "kp_test"
    assert result["data"][CONF_INSTANCE_ID] == "kp-homelab-01"
    assert result["data"][CONF_TENANT_SLUG] == "garden"


async def test_zeroconf_flow_light_mode_skips_api_key(
    hass: HomeAssistant, mock_api_cls
) -> None:
    """In light mode the confirmation dialog creates the entry without an API key."""
    mock_api_cls.async_get_health.return_value = {
        "status": "healthy",
        "version": "1.0.0",
        "mode": "light",
    }

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ZEROCONF},
        data=_make_zeroconf_info(mode="light"),
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "discovery_confirm"
    assert result["description_placeholders"]["mode"] == "Light"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["light_mode"] is True
    assert CONF_API_KEY not in result["data"]


async def test_zeroconf_flow_missing_instance_id_aborts(
    hass: HomeAssistant, mock_api_cls
) -> None:
    """A discovery without instance_id TXT record must abort with a clear reason."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ZEROCONF},
        data=_make_zeroconf_info(instance_id=""),
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "missing_instance_id"


async def test_zeroconf_flow_unreachable_guess_is_correctable(
    hass: HomeAssistant, mock_api_cls
) -> None:
    """A wrong URL guess (HTTPS setup) keeps the form open for a correction."""
    result = await _discover(hass)
    assert result["type"] is FlowResultType.FORM

    mock_api_cls.async_get_health.side_effect = KamerplanterConnectionError("fail")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_API_KEY: "kp_test"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "discovery_confirm"
    assert result["errors"] == {"base": "cannot_connect"}

    mock_api_cls.async_get_health.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_URL: "https://kp.example.com/", CONF_API_KEY: "kp_test"},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_URL] == "https://kp.example.com"
    assert result["result"].unique_id == "https://kp.example.com_garden"


async def test_zeroconf_flow_duplicate_instance_aborts(
    hass: HomeAssistant, mock_api_cls
) -> None:
    """A discovery for a known instance_id aborts and leaves the entry alone."""
    existing = MockConfigEntry(
        domain=DOMAIN,
        unique_id="kp-homelab-01",
        data={
            CONF_URL: "http://10.0.0.5:8000",
            CONF_API_KEY: "kp_existing",
            CONF_INSTANCE_ID: "kp-homelab-01",
            CONF_TENANT_SLUG: "garden",
            "light_mode": False,
        },
    )
    existing.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ZEROCONF},
        data=_make_zeroconf_info(host="192.168.1.42"),
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert existing.data[CONF_URL] == "http://10.0.0.5:8000"


async def test_zeroconf_flow_ignores_announced_tenant(
    hass: HomeAssistant, mock_api_cls
) -> None:
    """The tenant comes from the server, never from the announcement."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ZEROCONF},
        data=_make_zeroconf_info(tenant="indoor"),
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_API_KEY: "kp_test"}
    )

    assert mock_api_cls.async_get_tenants.await_count == 1
    assert result.get("data", {}).get(CONF_TENANT_SLUG) != "indoor"


async def test_zeroconf_flow_default_api_path_not_persisted(
    hass: HomeAssistant, mock_api_cls
) -> None:
    """A default api_path of /api is not stored in the config entry data."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ZEROCONF},
        data=_make_zeroconf_info(),
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_API_KEY: "kp_test"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert CONF_API_PATH not in result["data"]


async def test_zeroconf_flow_custom_api_path_persisted(
    hass: HomeAssistant, mock_api_cls
) -> None:
    """A non-default api_path TXT (reverse-proxy prefix) is stored on the entry."""
    custom_path = "/kamerplanter/api"

    with patch("custom_components.kamerplanter.config_flow.KamerplanterApi") as cls:
        instances: list[object] = []

        def factory(**kwargs):  # noqa: ANN001 — patch helper
            inst = cls.return_value
            instances.append(kwargs)
            return inst

        cls.side_effect = factory
        api = cls.return_value
        api.async_get_health = AsyncMock(return_value=load_fixture("health.json"))
        api.async_get_current_user = AsyncMock(
            return_value=load_fixture("user_me.json")
        )
        api.async_get_tenants = AsyncMock(
            return_value=[{"slug": "garden", "name": "My Garden"}]
        )

        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_ZEROCONF},
            data=_make_zeroconf_info(api_path=custom_path),
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_API_KEY: "kp_test"}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_API_PATH] == custom_path
    # Every API client constructed during the flow received the custom api_path
    assert instances, "expected at least one KamerplanterApi instantiation"
    assert all(call.get("api_path") == custom_path for call in instances)


async def test_zeroconf_flow_empty_api_path_falls_back_to_default(
    hass: HomeAssistant, mock_api_cls
) -> None:
    """An empty api_path TXT value is treated as the /api default."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ZEROCONF},
        data=_make_zeroconf_info(api_path=""),
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_API_KEY: "kp_test"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert CONF_API_PATH not in result["data"]


@pytest.mark.parametrize(
    ("port", "expected"),
    [
        (443, "https://192.168.1.42"),
        (80, "http://192.168.1.42"),
        (8443, "http://192.168.1.42:8443"),
    ],
)
async def test_zeroconf_flow_guesses_scheme_from_port(
    hass: HomeAssistant, mock_api_cls, port: int, expected: str
) -> None:
    """The announcement has no scheme, so only the port hints at it."""
    result = await _discover(hass, port=port)
    assert _suggested_url(result) == expected


@pytest.mark.parametrize(
    "extra",
    [
        {"version": None, "mode": None, "api_path": None},
        {"mode": "LIGHT?", "api_path": "../../x y", "scheme": "javascript"},
        {"tenant": None, "unknown_key": None},
    ],
)
async def test_zeroconf_flow_odd_txt_values(
    hass: HomeAssistant, mock_api_cls, extra: dict[str, str | None]
) -> None:
    """Empty or unexpected TXT values still lead to a usable form."""
    result = await _discover(hass, extra=extra)
    assert result["type"] is FlowResultType.FORM
    assert _suggested_url(result) == "http://192.168.1.42:8000"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_API_KEY: "kp_test"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_zeroconf_flow_instance_id_without_value_aborts(
    hass: HomeAssistant, mock_api_cls
) -> None:
    """An ``instance_id`` key without a value counts as missing."""
    result = await _discover(hass, extra={"instance_id": None})
    assert result["reason"] == "missing_instance_id"


async def test_zeroconf_flow_unique_id_matches_manual_setup(
    hass: HomeAssistant, mock_api_cls
) -> None:
    """Discovery and manual setup of one server share the unique_id."""
    result = await _discover(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_API_KEY: "kp_test"}
    )
    assert result["result"].unique_id == "http://192.168.1.42:8000_garden"

    # Neither a repeated discovery nor a manual setup creates a second entry.
    assert (await _discover(hass))["reason"] == "already_configured"
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USER},
        data={CONF_URL: "http://192.168.1.42:8000/", CONF_API_KEY: "kp_test"},
    )
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize(
    "url",
    [
        "http://192.168.1.42:8000",
        "https://192.168.1.42:8000",
        "http://kp-homelab-01.local:8000",
    ],
)
async def test_zeroconf_flow_manual_entry_aborts(
    hass: HomeAssistant, mock_api_cls, url: str
) -> None:
    """A manually configured server is not offered again."""
    entry = _add_entry(hass, unique_id=f"{url}_garden", url=url)

    result = await _discover(hass)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_URL] == url
    assert entry.unique_id == f"{url}_garden"


async def test_zeroconf_flow_other_server_is_offered(
    hass: HomeAssistant, mock_api_cls
) -> None:
    """Entries of other servers (or with an unusable URL) do not block."""
    for url in ("http://192.168.1.7:8000", "http://192.168.1.42:9000", "http://[bad"):
        _add_entry(hass, unique_id=f"{url}_garden", url=url)

    assert (await _discover(hass))["type"] is FlowResultType.FORM


async def test_manual_setup_recognises_old_discovery_entry(
    hass: HomeAssistant, mock_api_cls
) -> None:
    """An entry keyed on the instance id is kept and still blocks a duplicate."""
    entry = _add_entry(
        hass,
        unique_id="kp-homelab-01_garden",
        url="http://192.168.1.42:8000",
        instance_id="kp-homelab-01",
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USER},
        data={CONF_URL: "http://192.168.1.42:8000", CONF_API_KEY: "kp_test"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.unique_id == "kp-homelab-01_garden"


async def test_zeroconf_flow_never_moves_an_entry(
    hass: HomeAssistant, mock_api_cls
) -> None:
    """An announcement is unauthenticated and must not redirect the API key."""
    entries = [
        _add_entry(
            hass,
            unique_id="http://10.0.0.5:8000_garden",
            url="http://10.0.0.5:8000",
            instance_id="kp-homelab-01",
        ),
        _add_entry(
            hass,
            unique_id="kp-homelab-01_indoor",
            url="http://10.0.0.5:8000",
            tenant="indoor",
            instance_id="kp-homelab-01",
        ),
    ]
    before = [(dict(e.data), e.unique_id) for e in entries]

    result = await _discover(hass)

    assert result["reason"] == "already_configured"
    assert [(dict(e.data), e.unique_id) for e in entries] == before


@pytest.mark.parametrize("url", ["https://kp.example.com", "https://10.0.0.5"])
async def test_zeroconf_flow_keeps_user_chosen_url(
    hass: HomeAssistant, mock_api_cls, url: str
) -> None:
    """A host name or a proxy port is never replaced by the announced address."""
    entry = _add_entry(
        hass, unique_id=f"{url}_garden", url=url, instance_id="kp-homelab-01"
    )

    assert (await _discover(hass))["reason"] == "already_configured"
    assert entry.data[CONF_URL] == url


# --- Reconfigure flow ---


async def test_reconfigure_revalidates_api_key(
    hass: HomeAssistant, mock_api_cls
) -> None:
    """Pointing reconfigure at a different host re-checks /users/me before saving."""
    from custom_components.kamerplanter.api import KamerplanterAuthError

    existing = MockConfigEntry(
        domain=DOMAIN,
        unique_id="kp-homelab-01",
        data={
            CONF_URL: "http://10.0.0.5:8000",
            CONF_API_KEY: "kp_existing",
            CONF_INSTANCE_ID: "kp-homelab-01",
            CONF_TENANT_SLUG: "garden",
            "light_mode": False,
        },
    )
    existing.add_to_hass(hass)

    mock_api_cls.async_get_current_user.side_effect = KamerplanterAuthError("nope")

    result = await existing.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_URL: "http://10.0.0.99:8000"},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"]["base"] == "invalid_auth"
    # The original URL must remain — no silent token reuse against the new host.
    assert existing.data[CONF_URL] == "http://10.0.0.5:8000"


async def test_reconfigure_persists_api_path_change(
    hass: HomeAssistant, mock_api_cls
) -> None:
    """Reconfigure now accepts api_path and persists non-default values."""
    existing = MockConfigEntry(
        domain=DOMAIN,
        unique_id="kp-homelab-01",
        data={
            CONF_URL: "http://10.0.0.5:8000",
            CONF_API_KEY: "kp_existing",
            CONF_INSTANCE_ID: "kp-homelab-01",
            CONF_TENANT_SLUG: "garden",
            "light_mode": False,
        },
    )
    existing.add_to_hass(hass)

    result = await existing.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_URL: "http://10.0.0.5:8000",
            CONF_API_PATH: "/proxy/api",
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert existing.data[CONF_API_PATH] == "/proxy/api"


# --- WP-12: hardened error handling ---


async def test_user_flow_connection_error_on_user_check(
    hass: HomeAssistant, mock_api_cls
) -> None:
    """A connection error during the credentials check maps to cannot_connect."""
    from custom_components.kamerplanter.api import KamerplanterConnectionError

    mock_api_cls.async_get_current_user.side_effect = KamerplanterConnectionError("net")

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_URL: "http://localhost:8000", CONF_API_KEY: "kp_test"},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"]["base"] == "cannot_connect"


async def test_user_flow_auth_error_on_tenants(
    hass: HomeAssistant, mock_api_cls
) -> None:
    """An auth error while fetching tenants maps to invalid_auth, not unknown."""
    from custom_components.kamerplanter.api import KamerplanterAuthError

    mock_api_cls.async_get_tenants.side_effect = KamerplanterAuthError("revoked")

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_URL: "http://localhost:8000", CONF_API_KEY: "kp_test"},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"]["base"] == "invalid_auth"


async def test_user_flow_unexpected_error_maps_to_unknown(
    hass: HomeAssistant, mock_api_cls
) -> None:
    """Any unexpected exception surfaces as the generic unknown error."""
    mock_api_cls.async_get_tenants.side_effect = RuntimeError("boom")

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_URL: "http://localhost:8000", CONF_API_KEY: "kp_test"},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"]["base"] == "unknown"


async def test_reconfigure_url_change_updates_unique_id(
    hass: HomeAssistant, mock_api_cls
) -> None:
    """A URL change on a URL-derived unique_id keeps the unique_id in sync."""
    existing = MockConfigEntry(
        domain=DOMAIN,
        unique_id="http://10.0.0.5:8000_garden",
        data={
            CONF_URL: "http://10.0.0.5:8000",
            CONF_API_KEY: "kp_existing",
            CONF_TENANT_SLUG: "garden",
            "light_mode": False,
        },
    )
    existing.add_to_hass(hass)

    result = await existing.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_URL: "http://10.0.0.9:8000"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert existing.data[CONF_URL] == "http://10.0.0.9:8000"
    assert existing.unique_id == "http://10.0.0.9:8000_garden"


async def test_reconfigure_url_change_keeps_instance_unique_id(
    hass: HomeAssistant, mock_api_cls
) -> None:
    """An instance-based (zeroconf) unique_id is not rewritten on URL change."""
    existing = MockConfigEntry(
        domain=DOMAIN,
        unique_id="kp-homelab-01",
        data={
            CONF_URL: "http://10.0.0.5:8000",
            CONF_API_KEY: "kp_existing",
            CONF_INSTANCE_ID: "kp-homelab-01",
            CONF_TENANT_SLUG: "garden",
            "light_mode": False,
        },
    )
    existing.add_to_hass(hass)

    result = await existing.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_URL: "http://10.0.0.9:8000"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert existing.data[CONF_URL] == "http://10.0.0.9:8000"
    assert existing.unique_id == "kp-homelab-01"


# --- 403: valid credentials, refused request ---


@pytest.mark.parametrize("method", ["async_get_current_user", "async_get_tenants"])
async def test_user_flow_forbidden_is_not_invalid_auth(
    hass: HomeAssistant, mock_api_cls, method: str
) -> None:
    """A 403 does not blame the API key."""
    getattr(mock_api_cls, method).side_effect = KamerplanterPermissionError("403")

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_URL: "http://localhost:8000", CONF_API_KEY: "kp_x"},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"]["base"] == "access_denied"


@pytest.mark.parametrize(
    ("user_error", "tenant_error", "expected"),
    [
        (KamerplanterAuthError("401"), None, "invalid_auth"),
        (None, KamerplanterTenantAccessError("403"), "access_denied"),
        (None, KamerplanterConnectionError("down"), "cannot_connect"),
        (None, None, None),
    ],
)
async def test_reauth_checks_tenant_access(
    hass: HomeAssistant, mock_api_cls, user_error, tenant_error, expected
) -> None:
    """Only a key that reaches the configured tenant is stored."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_URL: "http://10.0.0.5:8000",
            CONF_API_KEY: "kp_old",
            CONF_TENANT_SLUG: "garden",
        },
    )
    entry.add_to_hass(hass)
    mock_api_cls.async_get_current_user.side_effect = user_error
    mock_api_cls.async_check_tenant_access.side_effect = tenant_error

    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_API_KEY: "kp_new"}
    )
    await hass.async_block_till_done()

    if expected:
        assert result["errors"]["base"] == expected
        assert entry.data[CONF_API_KEY] == "kp_old"
    else:
        assert result["reason"] == "reauth_successful"
        assert entry.data[CONF_API_KEY] == "kp_new"


@pytest.mark.parametrize(
    ("txt", "api_path", "version"),
    [
        (
            {"api_path": "/kp/api", "version": "1.4.0-rc.1+build5"},
            "/kp/api",
            "1.4.0-rc.1+build5",
        ),
        (
            {"api_path": "@evil.example/x", "version": "[click](http://evil)"},
            None,
            "unknown",
        ),
        ({"api_path": "../../x y", "version": "9" * 40}, None, "unknown"),
    ],
)
async def test_zeroconf_flow_only_keeps_well_formed_txt_values(
    hass: HomeAssistant, mock_api_cls, txt: dict, api_path: str | None, version: str
) -> None:
    """A device on the network cannot put text into the dialog or the entry."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ZEROCONF},
        data=_make_zeroconf_info(**txt),
    )
    assert result["description_placeholders"]["version"] == version

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_API_KEY: "kp_test"}
    )
    assert result["data"].get(CONF_API_PATH) == api_path


async def test_options_drop_the_former_alert_interval(hass: HomeAssistant) -> None:
    """The option is not offered any more and does not survive a save."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_URL: "http://localhost:8000"},
        options={"poll_interval_alerts": 30, "poll_interval_tasks": 600},
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    fields = {str(key) for key in result["data_schema"].schema}
    assert "poll_interval_tasks" in fields
    assert "poll_interval_alerts" not in fields

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"poll_interval_tasks": 120}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["poll_interval_tasks"] == 120
    assert "poll_interval_alerts" not in entry.options
