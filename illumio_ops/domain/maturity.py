"""The segmentation maturity score of the security risk report (v6 definition, P5b-1 Task 4): five parts, each
0..1, weighted 40/25/15/10/10. A part without data is left out and the others rescaled to 100, so a missing input
never reads as 0. 5.x counted selective enforcement as full (its fallback path); here it is half.
The three parts scored on connections (policy, lateral, managed) are shares of the connections the PCE reported a
decision for (UI redesign spec §9.2, from 6.10.0): a connection without one is in none of them, and with no decided
connection the three are left out. Before 6.10.0 lateral and managed were shares of every connection, so a score
from an earlier version is not comparable. From 6.19.1 the policy part leaves the blocked connections out of its base
(a connection with no decision or one that was blocked is not one a rule should allow)."""
from __future__ import annotations

from dataclasses import dataclass

WEIGHTS = {"enforcement": 40, "policy": 25, "lateral": 15, "managed": 10, "ransomware": 10}
LATERAL_CAP = 0.30  # management-port connections not blocked: at 30% of the decided connections the part is 0
MANAGED_CAP = 0.50  # decided connections from unmanaged sources: at 50% the part is 0
GRADES = ((85, "A"), (70, "B"), (55, "C"), (40, "D"))


@dataclass(frozen=True)
class MaturityInputs:
    hosts_managed: int
    hosts_full: int
    hosts_selective: int
    connections: int  # every connection seen; the three connection parts are shares of connections - undecided
    allowed_connections: int
    admin_open_connections: int  # on management ports: decided, and the decision is not blocked
    unmanaged_source_connections: int  # of the decided connections
    ransomware_services: int | None  # critical/high services the PCE rated; None: no ransomware data
    ransomware_protected: int | None
    undecided_connections: int = 0  # no reported decision: in none of the three connection parts
    blocked_connections: int = 0  # decided and blocked: out of the policy part's base (6.19.1)


@dataclass(frozen=True)
class Maturity:
    score: float | None
    grade: str | None
    parts: dict[str, float | None]


def grade(score: float) -> str:
    return next((g for floor, g in GRADES if score >= floor), "F")


def losing_most(parts: dict[str, float | None]) -> str | None:
    """The part that costs the most points, or None when nothing loses any."""
    known = {k: v for k, v in parts.items() if v is not None}
    if not known:
        return None
    worst = max(known, key=lambda k: WEIGHTS[k] * (1 - known[k]))
    return worst if WEIGHTS[worst] * (1 - known[worst]) > 0 else None


def score_with(parts: dict[str, float | None], part: str) -> float | None:
    """The score with one part at full marks: what fixing the part that costs most would give."""
    known = {k: v for k, v in parts.items() if v is not None}
    if part not in known:
        return None
    known[part] = 1.0
    return 100 * sum(WEIGHTS[k] * v for k, v in known.items()) / sum(WEIGHTS[k] for k in known)


def maturity(m: MaturityInputs) -> Maturity:
    decided = m.connections - m.undecided_connections
    share = (lambda n: n / decided) if decided > 0 else None
    # policy: of the decided connections not blocked, the share a rule allows. A blocked connection is in neither
    # side: blocking what is not needed is the aim, so it must not cost points (before 6.19.1 it did, and a reader
    # asked why the score wants every connection allowed while the report says to block the rest).
    passing = decided - m.blocked_connections
    parts: dict[str, float | None] = {
        "enforcement": (m.hosts_full + 0.5 * m.hosts_selective) / m.hosts_managed if m.hosts_managed else None,
        "policy": m.allowed_connections / passing if passing > 0 else None,
        "lateral": 1 - min(share(m.admin_open_connections), LATERAL_CAP) / LATERAL_CAP if share else None,
        "managed": 1 - min(share(m.unmanaged_source_connections), MANAGED_CAP) / MANAGED_CAP if share else None,
        "ransomware": (m.ransomware_protected or 0) / m.ransomware_services if m.ransomware_services else None,
    }
    weight = sum(WEIGHTS[k] for k, v in parts.items() if v is not None)
    if not weight:
        return Maturity(score=None, grade=None, parts=parts)
    score = 100 * sum(WEIGHTS[k] * v for k, v in parts.items() if v is not None) / weight
    return Maturity(score=score, grade=grade(score), parts=parts)
