"""How endpoints, processes and accounts are named consistently across PCE records."""
from __future__ import annotations

import re

from illumio_ops.domain.netaddr import is_public

_PATH_SEP = re.compile(r"[\\/]")

# Accounts that run services rather than people; matched on the lower-cased full name.
SYSTEM_ACCOUNTS: frozenset[str] = frozenset({
    "nt authority\\system",
    "nt authority\\local service",
    "nt authority\\network service",
    "system",
    "root",
    "daemon",
    "nobody",
})
_SYSTEM_PREFIXES: tuple[str, ...] = ("systemd-", "_")  # systemd-timesync, macOS _trustd / _apt


def endpoint_key(href: str | None, ip: str) -> str:
    """A workload (managed or not) by its href, a bare address as ip:<address>."""
    return href if href else f"ip:{ip}"


def key_outside(key: str) -> bool:
    """An endpoint_key outside the estate: a bare public address or multicast group (netaddr.outside); a workload's
    href never is."""
    return key.startswith("ip:") and is_public(key[3:])


def normalize_process(name: str | None) -> str | None:
    """Drop the directory part; Windows names (.exe, or given with a backslash path) are
    case-insensitive and lower-cased, Linux names keep their case."""
    if not name:
        return None
    base = _PATH_SEP.split(name)[-1]
    if not base:
        return None
    if base.lower().endswith(".exe") or "\\" in name:
        return base.lower()
    return base


def split_user(name: str | None) -> tuple[str | None, str | None]:
    """(domain, account): DOMAIN\\acct, acct@domain, or a bare local account."""
    if not name:
        return None, None
    if "\\" in name:
        domain, _, account = name.rpartition("\\")
        return domain or None, account or None
    if "@" in name:
        account, _, domain = name.partition("@")
        return domain or None, account or None
    return None, name


def is_system_account(user: str | None) -> bool:
    """An operating-system account: the NT AUTHORITY principals, or a bare local account that is one by
    name. A domain account never is, whatever its name: the local-name heuristics applied to it would let
    anyone who can name a domain account hide it from the account analyses."""
    if not user:
        return False
    low = user.lower()
    if low in SYSTEM_ACCOUNTS:
        return True
    if "\\" in low or "@" in low:  # qualified (even with an empty domain): only the listed principals
        return False
    return any(low.startswith(p) for p in _SYSTEM_PREFIXES)


def account_key(user: str | None) -> str | None:
    """How an account is grouped: domain accounts (DOMAIN\\acct, acct@domain) case-insensitively, local
    Linux accounts as they are (the analysis segments group the same way)."""
    if not user:
        return None
    return user.lower() if "\\" in user or "@" in user else user
