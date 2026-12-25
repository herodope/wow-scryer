"""logs module (parked: registers nothing). See docs/modules/logs.md.

    refs.py         Warcraft Logs report links and codes
    client.py       query guard, OAuth token, GraphQL POST
    credentials.py  the user's API client in the Windows Credential Manager
    combatlog.py    the client's WoWCombatLog files: header and encounter index
    probe.py        command line checks of the live API
"""
from __future__ import annotations


def register(host) -> None:
    """Declares the module's tools. None while the module is parked."""
