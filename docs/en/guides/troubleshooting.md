---
title: Troubleshooting
audience:
  - self-hosting-admin
  - ha-end-users
content_mode: troubleshooting
track: user-docs
last_updated: 2026-12-27
---
# Troubleshooting

## Common Errors

| Error | Cause | Solution |
|-------|-------|---------|
| "Kamerplanter not reachable" | Backend offline or wrong URL | Check URL, start backend |
| "API key invalid" | Key revoked or incorrect | Generate new API key in Kamerplanter, then [reauthenticate](setup.md#reauthentication-reconfigure) |
| "Kamerplanter denied access (HTTP 403)" or the repair notice "No access to the Kamerplanter tenant" | The API key is valid, but the account has no access to the tenant | Check in Kamerplanter: the tenant exists and is active, the account is an active member of it, the API key is not restricted to another tenant. A new API key for the same account does not help |
| "Your Kamerplanter role may not confirm care reminders" | The account's role may not edit | Use an API key of an account that may edit |
| Discovered backend cannot be connected | The suggested URL is wrong (HTTPS, reverse proxy) | Correct the URL in the dialog, see [Setup](setup.md#automatic-discovery-on-the-network) |
| Entity shows "unavailable" | Coordinator update failed | Check logs, increase polling interval |
| Integration won't load | Wrong directory structure | Check path: `custom_components/kamerplanter/manifest.json` |
| Entities missing after update | Stale cache | Call [`kamerplanter.clear_cache`](services.md#kamerplanterclear_cache) service |

---

## Diagnostics

Find diagnostics data under **Settings** > **Integrations** > **Kamerplanter** > **Diagnostics**.

Diagnostics include three parts:

- **Configuration:** the URL, the tenant, and your options. HA redacts API keys for you.
- **Counters:** how many plants, locations, runs, overdue and open tasks, and sites with weather data the integration knows.
- **Polling intervals:** the interval of each coordinator in seconds.

!!! tip "Bug reports"
    Attach the diagnostics file to a bug report. It holds all you need, but no secrets.

---

## Checking Logs

=== "configuration.yaml"

    ```yaml
    logger:
      logs:
        custom_components.kamerplanter: debug
    ```

=== "HA UI"

    **Settings** > **System** > **Logs** and filter for `kamerplanter`.

!!! info "Disable debug logging"
    Debug logging produces many log entries. After troubleshooting, set the level back to `info` or `warning`.
