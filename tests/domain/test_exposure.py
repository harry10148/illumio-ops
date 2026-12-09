"""The exposure graph (spec §6.5.1 "可能性"): observed management-port edges, now vs all enforced."""
import random
import time
from collections import deque
from datetime import UTC, datetime, timedelta

from illumio_ops.domain.exposure import (
    EdgeIn,
    ExposureResult,
    Foothold,
    articulation_points,
    pivots,
    build_graph,
    collapse,
    compute_exposure,
    cross_env,
    edge_state,
    paths_to,
    reach_counts,
    suggest_cuts,
)
from illumio_ops.domain.lateral import HostInfo
from illumio_ops.domain.values import EdgeState

A, P, U = EdgeState.ALLOWED, EdgeState.POTENTIALLY_BLOCKED, EdgeState.UNKNOWN
NOW = datetime(2026, 10, 25, 12, tzinfo=UTC)


def e(src, dst, state=P, port=22, proto=6):
    return EdgeIn(src, dst, port, proto, state)


def _bfs_reach(g, v, hops):
    seen, q = {v}, deque([(v, 0)])
    while q:
        node, d = q.popleft()
        if d == hops:
            continue
        for u in g.out[node]:
            if u not in seen:
                seen.add(u)
                q.append((u, d + 1))
    return len(seen) - 1


def test_edge_state_mapping():
    assert edge_state("allowed") is A and edge_state("potentially_blocked") is P
    assert edge_state("blocked") is None and edge_state("blocked_by_boundary") is None
    assert edge_state("unknown") is U and edge_state(None) is U


def test_reach_counts_match_bfs_on_random_graphs():
    rnd = random.Random(7)
    for _ in range(200):
        n = rnd.randint(2, 25)
        edges = [e(f"h{rnd.randrange(n)}", f"h{rnd.randrange(n)}") for _ in range(rnd.randint(1, 60))]
        g = build_graph(edges, enforced=False)
        hops = rnd.randint(1, 4)
        assert reach_counts(g, hops) == [_bfs_reach(g, i, hops) for i in range(len(g.nodes))]


def test_enforced_graph_keeps_only_allowed():
    g = build_graph([e("a", "b", A), e("b", "c", P), e("c", "d", U)], enforced=True)
    assert g.nodes == ("a", "b") and len(g.edge_info) == 1


def test_unknown_edges_in_now_marked():
    g = build_graph([e("a", "b", U), e("a", "b", U, port=445), e("b", "c", P)], enforced=False)
    states = {(g.nodes[a], g.nodes[b]): info[1] for (a, b), info in g.edge_info.items()}
    assert states == {("a", "b"): U, ("b", "c"): P}
    ports = next(info[0] for (a, b), info in g.edge_info.items() if g.nodes[a] == "a")
    assert ports == ((22, 6), (445, 6))
    # the strongest state of parallel ports wins
    g2 = build_graph([e("a", "b", U), e("a", "b", A, port=3389)], enforced=False)
    assert next(iter(g2.edge_info.values()))[1] is A


def test_blocked_edges_excluded():
    # blocked observations never reach build_graph (edge_state returns None); self-loops are dropped
    g = build_graph([e("a", "a"), e("a", "b")], enforced=False)
    assert g.nodes == ("a", "b") and reach_counts(g, 3) == [1, 0]


def test_articulation_points_on_deep_chain():
    chain = [e(f"n{i:05d}", f"n{i + 1:05d}") for i in range(10_000)]
    pts = articulation_points(build_graph(chain, enforced=False))
    assert len(pts) == 9_999 and "n00000" not in pts and "n10000" not in pts
    star = build_graph([e("hub", x) for x in "abc"], enforced=False)
    assert articulation_points(star) == frozenset({"hub"})


def test_paths_shortest_and_deterministic():
    g = build_graph([e("a", "b"), e("b", "t"), e("a", "c"), e("c", "t"), e("d", "a")], enforced=False)
    p = paths_to(g, "t", 3)
    assert p["a"] == ("a", "b", "t")  # b before c by name: the same path every run
    assert p["d"] == ("d", "a", "b", "t") and "t" not in p
    assert "d" not in paths_to(g, "t", 2)


def test_cross_env_requires_both_envs():
    g = build_graph([e("a", "b"), e("a", "c"), e("b", "c")], enforced=False)
    out = cross_env(g, {"a": "Dev", "b": "Prod", "c": None})
    assert [(x.src, x.dst, x.src_env, x.dst_env) for x in out] == [("a", "b", "Dev", "Prod")]


def test_collapse_by_label():
    g = build_graph([e("a1", "b1"), e("a2", "b1", A), e("a1", "a2"), e("x", "b1")], enforced=False)
    gg = collapse(g, {"a1": "app-a", "a2": "app-a", "b1": "app-b"})
    edges = {(s, d): (n, st) for s, d, n, st in gg.edges}
    assert edges[("app-a", "app-b")] == (2, A) and edges[("app-a", "app-a")] == (1, P)
    assert edges[(None, "app-b")] == (1, P) and set(gg.groups) == {"app-a", "app-b", None}


def test_cut_suggestion_reduces_reach():
    # seven sources reach fin-db through bak-01 → fin-db; two have their own way in
    edges = [e(f"s{i}", "bak-01") for i in range(5)] + [e("bak-01", "fin-db", port=3389)]
    edges += [e("x1", "y1"), e("y1", "fin-db"), e("x1", "bak-01")]
    g = build_graph(edges, enforced=False)
    before = len(paths_to(g, "fin-db", 3))
    cuts = suggest_cuts(g, "fin-db", 3)
    best = cuts[0]
    assert (best.kind, best.src, best.dst, best.before) == ("edge", "bak-01", "fin-db", before)
    assert best.ports == [(3389, 6)] and best.after == 2  # y1 and x1 still get in


def _host(key, critical=False):
    return HostInfo(key=key, href=key, hostname=key, managed=True, labels={}, enforcement_mode=None,
                    visibility_level=None, os_id=None, ven_href=None, critical=critical, admin_group=False)


def test_compute_exposure_shape_and_asset_limit():
    edges = [e("a", "b", A), e("b", "c"), e("c", "d", U), e("x", "c")]
    hosts = {k: _host(k, critical=k in ("c", "d")) for k in "abcdx"}
    r = compute_exposure(edges, hosts, [Foothold(host="c", name="RDP", port=3389, proto=6, severity="critical")],
                         hops=3, critical=frozenset({"c", "d"}), env_of={}, computed_at=NOW,
                         observation_from=NOW - timedelta(days=30), observation_to=NOW, max_assets=1)
    assert (r.nodes, r.edges_now, r.edges_enforced, r.unknown_edges) == (5, 4, 1, 1)
    by_key = {h.key: h for h in r.hosts}
    assert (by_key["a"].reach_now, by_key["a"].reach_enforced) == (3, 1)
    assert r.hosts[0].key == "a"
    first, second = r.assets
    assert first.key == "d" and first.sources_now == 4 and first.paths and first.cuts  # most reachable first
    assert second.key == "c" and second.paths == [] and second.cuts == [] and "assets" in r.limits_hit
    assert r.footholds[0].host == "c"


def test_compute_exposure_performance():
    rnd = random.Random(11)
    n = 2_000
    edges = [e(f"h{rnd.randrange(n):04d}", f"h{rnd.randrange(n):04d}", rnd.choice([A, P, P, U]))
             for _ in range(60_000)]
    hosts = {f"h{i:04d}": _host(f"h{i:04d}", critical=i < 20) for i in range(n)}
    start = time.monotonic()
    r = compute_exposure(edges, hosts, [], hops=3, critical=frozenset(f"h{i:04d}" for i in range(20)), env_of={},
                         computed_at=NOW, observation_from=NOW - timedelta(days=30), observation_to=NOW)
    assert time.monotonic() - start < 120
    assert r.nodes == n and len(r.assets) == 20


def test_cross_env_list_capped_with_total_and_limit():
    # P3 Task 15 scale: 153k cross-environment edges were stored every hour (a 24 MB result).
    edges = [e(f"a{i}", f"b{i}", A if i < 3 else P) for i in range(30)]
    env = {f"a{i}": "Prod" for i in range(30)} | {f"b{i}": "Dev" for i in range(30)}
    hosts = {k: _host(k) for k in env}
    r = compute_exposure(edges, hosts, [], hops=3, critical=frozenset(), env_of=env, computed_at=NOW,
                         observation_from=NOW - timedelta(days=30), observation_to=NOW, max_cross_env=10)
    assert len(r.cross_env) == 10 and r.cross_env_total == 30 and "cross_env" in r.limits_hit
    assert [x.state for x in r.cross_env[:3]] == [A, A, A]  # the edges that pass after enforcement first


def test_reverse_graph_built_once_per_graph(monkeypatch):
    # P3 Task 15 scale: rebuilding the reverse graph for every critical asset took 451 of 561 s.
    from illumio_ops.domain import exposure as mod
    calls = []
    real = mod._reverse
    monkeypatch.setattr(mod, "_reverse", lambda g: calls.append(1) or real(g))
    edges = [e("a", "b"), e("b", "c"), e("c", "d", A), e("x", "c"), e("d", "e")]
    hosts = {k: _host(k, critical=k in "cde") for k in "abcdex"}
    compute_exposure(edges, hosts, [], hops=3, critical=frozenset("cde"), env_of={}, computed_at=NOW,
                     observation_from=NOW - timedelta(days=30), observation_to=NOW)
    assert len(calls) <= 2


# ── P6c: the lateral page's summary view by label ─────────────────────────────

def _hosts(keys):
    return {k: _host(k) for k in keys}


def test_groups_collapsed_by_label():
    edges = [e("a1", "b1", A), e("a2", "b1"), e("a1", "a2")]
    r = compute_exposure(edges, _hosts(["a1", "a2", "b1"]), [], hops=3, critical=frozenset(), env_of={},
                         computed_at=NOW, observation_from=NOW - timedelta(days=30), observation_to=NOW,
                         group_of={"app": {"a1": "web", "a2": "web", "b1": "db"}})
    edges_by = {(s, d): (n, st) for s, d, n, st in r.groups["app"].edges}
    assert edges_by[("web", "db")] == (2, A) and edges_by[("web", "web")] == (1, P)
    assert "groups:app" not in r.limits_hit


def test_group_edges_capped():
    edges = [e("a1", "b1"), e("b1", "c1")]
    r = compute_exposure(edges, _hosts(["a1", "b1", "c1"]), [], hops=3, critical=frozenset(), env_of={},
                         computed_at=NOW, observation_from=NOW - timedelta(days=30), observation_to=NOW,
                         group_of={"app": {"a1": "x", "b1": "y", "c1": "z"}}, max_group_edges=1)
    assert len(r.groups["app"].edges) == 1 and "groups:app" in r.limits_hit


def test_result_without_groups_loads():
    r = compute_exposure([e("a", "b")], _hosts(["a", "b"]), [], hops=3, critical=frozenset(), env_of={},
                         computed_at=NOW, observation_from=NOW - timedelta(days=30), observation_to=NOW)
    stored = r.model_dump(mode="json")
    stored.pop("groups")  # a result computed before P6c
    assert ExposureResult.model_validate(stored).groups == {}


def test_host_cut_counts_what_its_deny_rule_leaves():
    """Lab acceptance 2026-10-30: "isolate batch: 6 → 1" was simulated as 6 → 2. A host cut is the deny rule
    "everything into the host": the host itself still reaches the asset on its own way out, so it stays a source."""
    edges = [e("s1", "bak"), e("s2", "bak"), e("bak", "fin", port=3389), e("x", "fin")]
    g = build_graph(edges, enforced=False)
    [node] = [c for c in suggest_cuts(g, "fin", 3, top=10) if c.kind == "node"]
    assert node.src == "bak" and node.before == 4 and node.after == 2  # bak itself and x


def test_a_pivot_is_a_host_a_path_goes_through():
    """6.19.2 reader test (.106): ftp was a pivot once all are in Full, reaching no host. A host only reached splits
    the undirected graph but no path goes through it; one only reaching hosts neither."""
    reached = build_graph([e("a", "ftp"), e("b", "ftp")], enforced=False)
    assert articulation_points(reached) == frozenset({"ftp"}) and pivots(reached) == frozenset()
    reaching = build_graph([e("jump", "a"), e("jump", "b")], enforced=False)
    assert articulation_points(reaching) == frozenset({"jump"}) and pivots(reaching) == frozenset()
    through = build_graph([e("a", "v"), e("v", "b")], enforced=False)
    assert pivots(through) == frozenset({"v"})
    # in from one side and out to the same: still a pivot, b's way in (b -> v -> c) has no other way
    side = build_graph([e("a", "v"), e("v", "c"), e("c", "a"), e("b", "v")], enforced=False)
    assert pivots(side) == frozenset({"v"})
    chain = build_graph([e(f"n{i:05d}", f"n{i + 1:05d}") for i in range(10_000)], enforced=False)
    assert len(pivots(chain)) == 9_999
