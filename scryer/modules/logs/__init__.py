"""logs module (parked: the registry does not call register). See docs/modules/logs.md.

    refs.py         Warcraft Logs report links and codes
    client.py       query guard, OAuth token, GraphQL POST
    credentials.py  the user's API client in the Windows Credential Manager
    ledger.py       points spent and what each query costs, shared by all windows
    status.py       logs_status
    combatlog.py    the client's WoWCombatLog files: header and encounter index
    probe.py        command line checks of the live API
"""
from __future__ import annotations

from scryer.core.envelope import envelope
from scryer.modules.logs import status


def register(host) -> None:
    ctx = host.context

    @host.tool("logs_status", title="Warcraft Logs access", open_world=True, description=(
        "Warcraft Logs API access: whether an API client is stored and signs in, the hour's points "
        "and database points (limit, spent, left, reset time), and what Scryer has stored from the "
        "API. Costs 1 point. Call it when a logs tool reports a limit or a refused sign-in."))
    def logs_status() -> dict:
        cfg = getattr(ctx, "config", None)
        if cfg is None:
            return envelope({"error": getattr(ctx, "config_error", None) or "no scryer.toml loaded"},
                            source=status.SOURCE, verified="unverified")
        return status.logs_status(cfg.data_root)
