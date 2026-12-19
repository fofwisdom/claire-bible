"""Deterministic graph intelligence precomputation and 3-tier A4-compliant cache.

Pure Python 3.15 + stdlib ``compression.zstd`` (zero external dependencies, zero SQLite schema changes).
All derived disk artifacts live exclusively under ``{data_dir}/cache/graph_intel/``.
"""

from __future__ import annotations

from collections import defaultdict
import compression.zstd as zstd
from concurrent.futures import Future, ThreadPoolExecutor
import hashlib
import json
import math
import os
from pathlib import Path
import threading
import time
from typing import Any, Literal

from ..api.response_cache import DbBodyCache
from . import db as dbm
from .queries import graph_json, theme_graph_payload, theme_member_shared_kbs

ALGO_VERSION = "gt-v2"
SYNC_BUILD_NODE_LIMIT = 4000
DISK_CACHE_MAX_FILES = 256
DISK_CACHE_MAX_BYTES = 64 * 1024 * 1024
ZSTD_LEVEL = 3
RETRY_AFTER_MS = 500
HULL_GAP = 96.0
_SPATIAL_CELL = 256.0
_GOLDEN_ANGLE = 2.399963229728653
_SUPERELLIPSE_P = 2.0 / 3.0

BrandesMode = Literal["exact", "stratified_k256", "stratified_k128"]
OrbitKind = Literal["unit", "pair", "isolated"]

# Tier-1 RAM cache (DbBodyCache): revalidates via db_change_token + graph/theme content_token.
_INTEL_RAM_CACHE = DbBodyCache(max_bytes=48 * 1024 * 1024)

# Single-flight coordination and single-worker background pool for N > SYNC_BUILD_NODE_LIMIT.
_META_LOCK = threading.Lock()
_KEY_LOCKS: dict[str, threading.Lock] = {}
_DISK_PRUNE_LOCK = threading.Lock()
_BUILDING_FUTURES: dict[str, Future[None]] = {}
_BG_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="claire-graph-intel")


def hash32(text: str, seed: int = 0x9E3779B9) -> int:
    """Deterministic 32-bit unsigned hash (FNV-1a + Murmur3 finalizer), independent of PYTHONHASHSEED."""
    h = seed & 0xFFFFFFFF
    for byte in text.encode("utf-8"):
        h ^= byte
        h = (h * 0x01000193) & 0xFFFFFFFF
    h ^= h >> 16
    h = (h * 0x85EBCA6B) & 0xFFFFFFFF
    h ^= h >> 13
    h = (h * 0xC2B2AE35) & 0xFFFFFFFF
    h ^= h >> 16
    return h


def select_brandes_mode(active_count: int) -> BrandesMode:
    """Select deterministic tiered Brandes pivot policy based on active node count."""
    if active_count <= 256:
        return "exact"
    if active_count <= 2500:
        return "stratified_k256"
    return "stratified_k128"


def clear_ram_cache() -> None:
    """Clear the Tier-1 RAM intelligence cache."""
    _INTEL_RAM_CACHE.clear()


def wait_for_background_builds(timeout: float = 10.0) -> None:
    """Wait for any queued background graph intelligence builds to complete."""
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        with _META_LOCK:
            futures = list(_BUILDING_FUTURES.values())
        if not futures:
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        for fut in futures:
            try:
                fut.result(timeout=max(0.01, deadline - time.monotonic()))
            except Exception:  # noqa: BLE001
                pass


def _get_key_lock(key_digest: str) -> threading.Lock:
    with _META_LOCK:
        lock = _KEY_LOCKS.get(key_digest)
        if lock is None:
            if len(_KEY_LOCKS) > 512:
                # Reclaim unheld locks to bound memory over long uptimes.
                stale = [k for k, lk in _KEY_LOCKS.items() if not lk.locked()]
                for k in stale[:256]:
                    _KEY_LOCKS.pop(k, None)
            lock = threading.Lock()
            _KEY_LOCKS[key_digest] = lock
        return lock


def _canonical_key_digest(full_key: tuple[Any, ...]) -> str:
    encoded = json.dumps(full_key, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:24]


def _disk_cache_dir(data_dir: str | Path) -> Path:
    return Path(data_dir) / "cache" / "graph_intel"


def _disk_cache_path(data_dir: str | Path, key_digest: str) -> Path:
    return _disk_cache_dir(data_dir) / f"{key_digest}.json.zst"


def _read_disk_cache(path: Path, *, expected_token: str) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        compressed = path.read_bytes()
        raw = zstd.decompress(compressed)
        payload = json.loads(raw.decode("utf-8"))
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("algo_version") != ALGO_VERSION:
        return None
    if payload.get("content_token") != expected_token:
        return None
    if payload.get("status") != "ready":
        return None
    stats = payload.get("stats")
    if isinstance(stats, dict):
        stats["cached"] = True
    return payload


def _prune_disk_cache(
    cache_dir: Path,
    *,
    keep_path: Path | None = None,
    max_files: int = DISK_CACHE_MAX_FILES,
    max_bytes: int = DISK_CACHE_MAX_BYTES,
) -> None:
    with _DISK_PRUNE_LOCK:
        if not cache_dir.is_dir():
            return
        entries: list[tuple[float, str, int, Path]] = []
        total_bytes = 0
        try:
            for item in cache_dir.iterdir():
                if not item.is_file() or not item.name.endswith(".json.zst"):
                    continue
                try:
                    st = item.stat()
                except OSError:
                    continue
                entries.append((st.st_mtime, item.name, st.st_size, item))
                total_bytes += st.st_size
        except OSError:
            return
        if len(entries) <= max_files and total_bytes <= max_bytes:
            return
        entries.sort(key=lambda row: (row[0], row[1]))
        count = len(entries)
        for _mtime, _name, size, item_path in entries:
            if count <= max_files and total_bytes <= max_bytes:
                break
            if keep_path is not None and item_path == keep_path:
                continue
            try:
                item_path.unlink(missing_ok=True)
                count -= 1
                total_bytes -= size
            except OSError:
                continue


def _write_disk_cache(
    data_dir: str | Path,
    key_digest: str,
    payload: dict[str, Any],
    *,
    max_files: int = DISK_CACHE_MAX_FILES,
    max_bytes: int = DISK_CACHE_MAX_BYTES,
) -> Path | None:
    cache_dir = _disk_cache_dir(data_dir)
    target = cache_dir / f"{key_digest}.json.zst"
    tmp_path = cache_dir / f".{key_digest}.tmp.{os.getpid()}.{threading.get_ident()}"
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        compressed = zstd.compress(raw, level=ZSTD_LEVEL)
        with open(tmp_path, "wb") as fh:
            fh.write(compressed)
            fh.flush()
        os.replace(tmp_path, target)
    except OSError:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        return None
    _prune_disk_cache(cache_dir, keep_path=target, max_files=max_files, max_bytes=max_bytes)
    return target


def _percentile_ranks(values: list[float], ids: list[str], *, zero_floor: bool = False) -> list[float]:
    n = len(values)
    if n == 0:
        return []
    if n == 1:
        return [0.0 if (zero_floor and values[0] <= 0.0) else 1.0]
    if zero_floor and max(values) <= 0.0:
        return [0.0] * n
    # Sort ascending by (value, reverse-id) so higher value gets higher rank, deterministic ties.
    order = sorted(range(n), key=lambda i: (values[i], ids[i]))
    ranks = [0.0] * n
    denom = float(n - 1)
    idx = 0
    while idx < n:
        end = idx + 1
        v = values[order[idx]]
        while end < n and values[order[end]] == v:
            end += 1
        avg_pos = 0.5 * (idx + end - 1)
        r = 0.0 if (zero_floor and v <= 0.0) else (avg_pos / denom)
        for pos in range(idx, end):
            ranks[order[pos]] = r
        idx = end
    return ranks


def compute_composite_weights(
    node_ids: list[str],
    node_docs: list[frozenset[str]],
    edges: list[dict[str, Any]],
) -> tuple[list[list[tuple[int, float]]], dict[tuple[int, int], float], list[set[int]]]:
    """Compute deterministic composite tie weights W(u, v) over undirected pairs.

    Combines assertedDocs, sharedDocs, sharedNeighbors, multiRel, and inferred evidence.
    """
    n = len(node_ids)
    index_of = {eid: idx for idx, eid in enumerate(node_ids)}
    pair_asserted_docs: dict[tuple[int, int], set[str]] = {}
    pair_asserted_cnt: dict[tuple[int, int], int] = defaultdict(int)
    pair_inferred_cnt: dict[tuple[int, int], int] = defaultdict(int)
    pair_rel_types: dict[tuple[int, int], set[str]] = defaultdict(set)
    adj_sets: list[set[int]] = [set() for _ in range(n)]

    for edge in edges:
        src = str(edge.get("from") or edge.get("source_id") or "")
        dst = str(edge.get("to") or edge.get("target_id") or "")
        u = index_of.get(src)
        v = index_of.get(dst)
        if u is None or v is None or u == v:
            continue
        pair = (u, v) if u < v else (v, u)
        adj_sets[u].add(v)
        adj_sets[v].add(u)
        rel_type = str(edge.get("label") or edge.get("type") or "")
        if rel_type:
            pair_rel_types[pair].add(rel_type)
        is_inf = bool(edge.get("inferred")) or str(edge.get("origin") or "") == "rule_inferred"
        if is_inf:
            pair_inferred_cnt[pair] += 1
        else:
            pair_asserted_cnt[pair] += 1
            raw_srcs = edge.get("sources") or ()
            if raw_srcs:
                bucket = pair_asserted_docs.setdefault(pair, set())
                for s in raw_srcs:
                    if s:
                        bucket.add(str(s))

    pair_weights: dict[tuple[int, int], float] = {}
    adj: list[list[tuple[int, float]]] = [[] for _ in range(n)]
    all_pairs = sorted(set(pair_asserted_cnt.keys()) | set(pair_inferred_cnt.keys()))
    for pair in all_pairs:
        u, v = pair
        a_cnt = pair_asserted_cnt.get(pair, 0)
        i_cnt = pair_inferred_cnt.get(pair, 0)
        a_docs = len(pair_asserted_docs.get(pair, ()))
        s_docs = len(node_docs[u] & node_docs[v]) if (node_docs[u] and node_docs[v]) else 0
        # Fast smaller-set intersection for common neighbors.
        su, sv = adj_sets[u], adj_sets[v]
        if len(su) <= len(sv):
            s_nbrs = sum(1 for x in su if x in sv)
        else:
            s_nbrs = sum(1 for x in sv if x in su)
        multi_rel = max(0, len(pair_rel_types.get(pair, ())) - 1)
        if a_cnt > 0:
            asserted_evidence = a_docs if a_docs > 0 else a_cnt
            w = (
                1.0
                + math.log1p(asserted_evidence)
                + 0.65 * math.log1p(s_docs)
                + 0.45 * math.log1p(s_nbrs)
                + 0.35 * math.log1p(multi_rel)
                + 0.15 * math.log1p(i_cnt)
            )
        else:
            w = (
                0.45
                + 0.25 * math.log1p(i_cnt)
                + 0.40 * math.log1p(s_docs)
                + 0.30 * math.log1p(s_nbrs)
                + 0.20 * math.log1p(multi_rel)
            )
        pair_weights[pair] = w
        adj[u].append((v, w))
        adj[v].append((u, w))

    for u in range(n):
        if len(adj[u]) > 1:
            adj[u].sort(key=lambda item: item[0])
    return adj, pair_weights, adj_sets


def compute_disparity_alpha(
    adj: list[list[tuple[int, float]]],
    pair_weights: dict[tuple[int, int], float],
) -> dict[tuple[int, int], float]:
    """Compute Serrano et al. disparity filter p-value alpha(u, v) for each weighted undirected edge."""
    n = len(adj)
    strengths = [sum(w for _, w in adj[u]) for u in range(n)]
    degrees = [len(adj[u]) for u in range(n)]
    alphas: dict[tuple[int, int], float] = {}
    for pair, w in pair_weights.items():
        u, v = pair
        ku, kv = degrees[u], degrees[v]
        if ku <= 1 or strengths[u] <= 0.0:
            au = 0.0
        else:
            pu = min(1.0, max(0.0, w / strengths[u]))
            au = (1.0 - pu) ** (ku - 1)
        if kv <= 1 or strengths[v] <= 0.0:
            av = 0.0
        else:
            pv = min(1.0, max(0.0, w / strengths[v]))
            av = (1.0 - pv) ** (kv - 1)
        alphas[pair] = au if au < av else av
    return alphas


def _compute_pagerank(adj: list[list[tuple[int, float]]], rounds: int = 60, damping: float = 0.85) -> list[float]:
    n = len(adj)
    if n == 0:
        return []
    strengths = [sum(w for _, w in nbrs) for nbrs in adj]
    dangling = [u for u in range(n) if strengths[u] <= 0.0]
    active = [u for u in range(n) if strengths[u] > 0.0]
    inv_s = [1.0 / strengths[u] if strengths[u] > 0.0 else 0.0 for u in range(n)]
    pr = [1.0 / n] * n
    inv_n = 1.0 / n
    teleport = (1.0 - damping) * inv_n
    for _ in range(rounds):
        dang_sum = 0.0
        for u in dangling:
            dang_sum += pr[u]
        base = teleport + damping * dang_sum * inv_n
        nxt = [base] * n
        for u in active:
            factor = damping * pr[u] * inv_s[u]
            for v, w in adj[u]:
                nxt[v] += factor * w
        pr = nxt
    return pr


def _compute_brandes(
    adj: list[list[tuple[int, float]]],
    node_ids: list[str],
) -> tuple[list[float], BrandesMode]:
    n = len(adj)
    active = [u for u in range(n) if adj[u]]
    n_active = len(active)
    mode = select_brandes_mode(n_active)
    bc = [0.0] * n
    if n_active <= 2:
        return bc, mode

    if mode == "exact":
        pivots = active
    else:
        if mode == "stratified_k256":
            hub_k, hash_k = 64, 192
        else:
            hub_k, hash_k = 32, 96
        hub_sorted = sorted(active, key=lambda u: (-len(adj[u]), node_ids[u]))
        hubs = hub_sorted[:hub_k]
        hub_set = set(hubs)
        rest = [u for u in active if u not in hub_set]
        rest.sort(key=lambda u: (hash32(node_ids[u], 0x9E3779B9), node_ids[u]))
        pivots = hubs + rest[:hash_k]

    neighbors_only = [[v for v, _ in adj[u]] for u in range(n)]
    for s in pivots:
        pred: list[list[int]] = [[] for _ in range(n)]
        sigma = [0.0] * n
        dist = [-1] * n
        sigma[s] = 1.0
        dist[s] = 0
        queue = [s]
        head = 0
        while head < len(queue):
            v = queue[head]
            head += 1
            dv = dist[v]
            next_d = dv + 1
            sv = sigma[v]
            for w in neighbors_only[v]:
                dw = dist[w]
                if dw < 0:
                    dist[w] = next_d
                    queue.append(w)
                    sigma[w] = sv
                    pred[w].append(v)
                elif dw == next_d:
                    sigma[w] += sv
                    pred[w].append(v)
        delta = [0.0] * n
        for idx in range(len(queue) - 1, -1, -1):
            w = queue[idx]
            sw = sigma[w]
            if sw > 0.0:
                coeff = (1.0 + delta[w]) / sw
                for v in pred[w]:
                    delta[v] += sigma[v] * coeff
            if w != s:
                bc[w] += delta[w]

    if mode == "exact":
        for u in range(n):
            bc[u] *= 0.5
    return bc, mode


def _louvain_phase1(
    adj: list[list[tuple[int, float]]],
    self_loops: list[float],
    order: list[int],
    max_passes: int = 20,
) -> tuple[list[int], bool]:
    n = len(adj)
    k = [self_loops[u] + sum(w for _, w in adj[u]) for u in range(n)]
    m2 = sum(k)
    comm = list(range(n))
    if m2 <= 0.0:
        return comm, False
    tot = list(k)
    inv_m2 = 1.0 / m2
    any_moved_overall = False
    for _ in range(max_passes):
        moved = False
        for u in order:
            ku = k[u]
            if ku <= 0.0:
                continue
            c_old = comm[u]
            tot[c_old] -= ku
            w_to: dict[int, float] = {}
            for v, w in adj[u]:
                cv = comm[v]
                w_to[cv] = w_to.get(cv, 0.0) + w
            w_old = w_to.get(c_old, 0.0)
            best_c = c_old
            best_gain = w_old - tot[c_old] * ku * inv_m2
            for c, wc in w_to.items():
                if c == c_old:
                    continue
                gain = wc - tot[c] * ku * inv_m2
                if gain > best_gain + 1e-9 or (abs(gain - best_gain) <= 1e-9 and c < best_c and gain > (w_old - tot[c_old] * ku * inv_m2) + 1e-9):
                    best_gain = gain
                    best_c = c
            comm[u] = best_c
            tot[best_c] += ku
            if best_c != c_old:
                moved = True
                any_moved_overall = True
        if not moved:
            break
    return comm, any_moved_overall


def _weighted_louvain(
    sub_adj: list[list[tuple[int, float]]],
    sub_ids: list[str],
    *,
    max_levels: int = 6,
) -> list[int]:
    """Deterministic multi-level weighted Louvain on an induced node list."""
    n = len(sub_adj)
    if n == 0:
        return []
    cur_adj = sub_adj
    cur_loops = [0.0] * n
    node_to_super = list(range(n))
    # Initial deterministic order: highest degree first, tie-broken by entity_id.
    init_order = sorted(range(n), key=lambda u: (-len(sub_adj[u]), sub_ids[u]))

    for level in range(max_levels):
        m_nodes = len(cur_adj)
        order = init_order if level == 0 else list(range(m_nodes))
        comm, moved = _louvain_phase1(cur_adj, cur_loops, order)
        # Re-index communities deterministically by smallest member index.
        remap: dict[int, int] = {}
        new_comm = [0] * m_nodes
        for u in range(m_nodes):
            c = comm[u]
            cid = remap.get(c)
            if cid is None:
                cid = len(remap)
                remap[c] = cid
            new_comm[u] = cid
        num_c = len(remap)
        node_to_super = [new_comm[s] for s in node_to_super]
        if not moved or num_c == m_nodes or num_c <= 1:
            break
        # Aggregate super-graph.
        next_loops = [0.0] * num_c
        edge_acc: dict[tuple[int, int], float] = defaultdict(float)
        for u in range(m_nodes):
            cu = new_comm[u]
            next_loops[cu] += cur_loops[u]
            for v, w in cur_adj[u]:
                cv = new_comm[v]
                if cu == cv:
                    next_loops[cu] += w
                elif cu < cv:
                    edge_acc[(cu, cv)] += w
        next_adj: list[list[tuple[int, float]]] = [[] for _ in range(num_c)]
        for (cu, cv), w in sorted(edge_acc.items()):
            next_adj[cu].append((cv, w))
            next_adj[cv].append((cu, w))
        cur_adj = next_adj
        cur_loops = next_loops
    return node_to_super


def _subsplit_large_units(
    unit_groups: list[list[int]],
    adj: list[list[tuple[int, float]]],
    node_ids: list[str],
    *,
    max_unit_size: int = 40,
) -> list[list[int]]:
    """Run a deterministic 1-pass weighted Louvain sub-split on any unit with size > max_unit_size."""
    refined: list[list[int]] = []
    for members in unit_groups:
        if len(members) <= max_unit_size:
            refined.append(members)
            continue
        sorted_members = sorted(members)
        local_idx = {u: i for i, u in enumerate(sorted_members)}
        m = len(sorted_members)
        sub_adj: list[list[tuple[int, float]]] = [[] for _ in range(m)]
        for i, u in enumerate(sorted_members):
            for v, w in adj[u]:
                j = local_idx.get(v)
                if j is not None:
                    sub_adj[i].append((j, w))
        order = sorted(range(m), key=lambda i: (-len(sub_adj[i]), node_ids[sorted_members[i]]))
        comm, moved = _louvain_phase1(sub_adj, [0.0] * m, order, max_passes=12)
        if not moved:
            refined.append(sorted_members)
            continue
        buckets: dict[int, list[int]] = defaultdict(list)
        for i, c in enumerate(comm):
            buckets[c].append(sorted_members[i])
        if len(buckets) < 2:
            refined.append(sorted_members)
            continue
        # Merge tiny 1-2 node remnants back into their strongest neighbor sub-unit so hulls stay coherent.
        major = {c: grp for c, grp in buckets.items() if len(grp) >= 3}
        if len(major) < 2:
            refined.append(sorted_members)
            continue
        node_to_major: dict[int, int] = {}
        for c, grp in major.items():
            for u in grp:
                node_to_major[u] = c
        fallback_c = sorted(major.keys(), key=lambda c: (-len(major[c]), c))[0]
        for c, grp in sorted(buckets.items()):
            if c in major:
                continue
            for u in grp:
                best_c = fallback_c
                best_w = -1.0
                for v, w in adj[u]:
                    mc = node_to_major.get(v)
                    if mc is not None and (w > best_w or (w == best_w and mc < best_c)):
                        best_w = w
                        best_c = mc
                major[best_c].append(u)
                node_to_major[u] = best_c
        for grp in major.values():
            refined.append(sorted(grp))
    return refined


def _connected_components(adj: list[list[tuple[int, float]]]) -> list[list[int]]:
    n = len(adj)
    visited = [False] * n
    comps: list[list[int]] = []
    for start in range(n):
        if visited[start]:
            continue
        visited[start] = True
        if not adj[start]:
            comps.append([start])
            continue
        queue = [start]
        head = 0
        while head < len(queue):
            u = queue[head]
            head += 1
            for v, _ in adj[u]:
                if not visited[v]:
                    visited[v] = True
                    queue.append(v)
        comps.append(queue)
    return comps


def _layout_intra_unit(
    members: list[int],
    importance: list[float],
    degrees: list[int],
    node_ids: list[str],
) -> tuple[dict[int, tuple[float, float]], float, float]:
    """Place unit members on an equal-area superellipse (p=2/3) + AABB relaxation."""
    ordered = sorted(members, key=lambda u: (-importance[u], -degrees[u], node_ids[u]))
    size = len(ordered)
    if size == 0:
        return {}, 52.0, 42.0
    if size == 1:
        return {ordered[0]: (0.0, 0.0)}, 52.0, 42.0

    step = 52.0
    rx_inner = max(44.0, step * math.sqrt(size) * 0.96)
    ry_inner = max(36.0, step * math.sqrt(size) * 0.78)
    xs = [0.0] * size
    ys = [0.0] * size
    for i in range(1, size):
        theta = i * _GOLDEN_ANGLE
        frac = math.sqrt(i / float(size))
        ct = math.cos(theta)
        st = math.sin(theta)
        sx = math.copysign(abs(ct) ** _SUPERELLIPSE_P, ct)
        sy = math.copysign(abs(st) ** _SUPERELLIPSE_P, st)
        xs[i] = frac * rx_inner * sx
        ys[i] = frac * ry_inner * sy

    # Bounded intra-unit AABB relaxation to separate close members while keeping anchor near origin.
    min_dx = 44.0
    min_dy = 32.0
    relax_passes = 6 if size <= 48 else 3
    if size <= 160:
        for _ in range(relax_passes):
            moved = False
            for i in range(size):
                xi = xs[i]
                yi = ys[i]
                for j in range(i + 1, size):
                    dx = xs[j] - xi
                    dy = ys[j] - yi
                    ox = min_dx - abs(dx)
                    oy = min_dy - abs(dy)
                    if ox > 0.0 and oy > 0.0:
                        moved = True
                        if ox <= oy:
                            push = 0.5 * ox + 0.5
                            sign = 1.0 if dx >= 0.0 else -1.0
                            if i == 0:
                                xs[j] += sign * ox
                            else:
                                xs[i] -= sign * push
                                xs[j] += sign * push
                                xi = xs[i]
                        else:
                            push = 0.5 * oy + 0.5
                            sign = 1.0 if dy >= 0.0 else -1.0
                            if i == 0:
                                ys[j] += sign * oy
                            else:
                                ys[i] -= sign * push
                                ys[j] += sign * push
                                yi = ys[i]
            if not moved:
                break

    # Center bounding box symmetrically so rx, ry accurately describe hull extents around (cx, cy).
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    mid_x = 0.5 * (min_x + max_x)
    mid_y = 0.5 * (min_y + max_y)
    local_coords: dict[int, tuple[float, float]] = {}
    max_abs_x = 0.0
    max_abs_y = 0.0
    for i, u in enumerate(ordered):
        lx = xs[i] - mid_x
        ly = ys[i] - mid_y
        local_coords[u] = (lx, ly)
        if abs(lx) > max_abs_x:
            max_abs_x = abs(lx)
        if abs(ly) > max_abs_y:
            max_abs_y = abs(ly)

    rx = max(52.0, max_abs_x + 34.0)
    ry = max(42.0, max_abs_y + 28.0)
    return local_coords, rx, ry


class _SpatialAABBGrid:
    """Spatial hash grid for fast O(1) expected unit-hull AABB collision checks."""

    def __init__(self, cell_size: float = _SPATIAL_CELL, gap: float = HULL_GAP) -> None:
        self._cell = cell_size
        self._gap = gap
        self._boxes: list[tuple[float, float, float, float]] = []
        self._grid: dict[tuple[int, int], list[int]] = defaultdict(list)
        self.max_extent: float = 0.0

    def _cells_for(self, cx: float, cy: float, rx: float, ry: float) -> tuple[int, int, int, int]:
        pad = self._gap
        inv = 1.0 / self._cell
        return (
            math.floor((cx - rx - pad) * inv),
            math.floor((cx + rx + pad) * inv),
            math.floor((cy - ry - pad) * inv),
            math.floor((cy + ry + pad) * inv),
        )

    def overlaps(self, cx: float, cy: float, rx: float, ry: float) -> bool:
        x0, x1, y0, y1 = self._cells_for(cx, cy, rx, ry)
        gap = self._gap
        seen: set[int] = set()
        for gx in range(x0, x1 + 1):
            for gy in range(y0, y1 + 1):
                bucket = self._grid.get((gx, gy))
                if not bucket:
                    continue
                for idx in bucket:
                    if idx in seen:
                        continue
                    seen.add(idx)
                    bx, by, brx, bry = self._boxes[idx]
                    if abs(cx - bx) < (rx + brx + gap) and abs(cy - by) < (ry + bry + gap):
                        return True
        return False

    def insert(self, cx: float, cy: float, rx: float, ry: float) -> None:
        idx = len(self._boxes)
        self._boxes.append((cx, cy, rx, ry))
        x0, x1, y0, y1 = self._cells_for(cx, cy, rx, ry)
        for gx in range(x0, x1 + 1):
            for gy in range(y0, y1 + 1):
                self._grid[(gx, gy)].append(idx)
        extent = math.hypot(cx, cy) + math.hypot(rx, ry)
        if extent > self.max_extent:
            self.max_extent = extent


def _place_units_meta_layout(
    units_meta: list[dict[str, Any]],
    unit_affinity: dict[tuple[int, int], float],
) -> list[tuple[float, float]]:
    """Place Thought Unit hulls via affinity-guided adaptive spiral + spatial AABB collision check + perimeter fallback (0.0% overlap)."""
    num_units = len(units_meta)
    if num_units == 0:
        return []
    centers: list[tuple[float, float]] = [(0.0, 0.0)] * num_units
    placed_flags = [False] * num_units
    grid = _SpatialAABBGrid(cell_size=_SPATIAL_CELL, gap=HULL_GAP)

    # Precompute neighbor unit lists for affinity centroid lookup.
    unit_nbrs: list[list[tuple[int, float]]] = [[] for _ in range(num_units)]
    for (u1, u2), w in unit_affinity.items():
        unit_nbrs[u1].append((u2, w))
        unit_nbrs[u2].append((u1, w))

    # Place unit 0 at the origin.
    grid.insert(0.0, 0.0, units_meta[0]["rx"], units_meta[0]["ry"])
    placed_flags[0] = True

    for uid in range(1, num_units):
        rx = units_meta[uid]["rx"]
        ry = units_meta[uid]["ry"]
        anchor_id = units_meta[uid]["anchor_entity_id"]

        # Target center: affinity-weighted average of already-placed connected units, else origin.
        w_sum = 0.0
        tx = 0.0
        ty = 0.0
        for other_u, w in unit_nbrs[uid]:
            if placed_flags[other_u]:
                ox, oy = centers[other_u]
                tx += ox * w
                ty += oy * w
                w_sum += w
        if w_sum > 0.0:
            tx /= w_sum
            ty /= w_sum
        else:
            tx, ty = 0.0, 0.0

        base_angle = (hash32(anchor_id, 0x9E3779B9) / 4294967296.0) * (2.0 * math.pi)
        step = max(26.0, 0.32 * (rx + ry))
        chosen: tuple[float, float] | None = None

        if not grid.overlaps(tx, ty, rx, ry):
            chosen = (tx, ty)
        else:
            for k in range(1, 900):
                angle = base_angle + k * 0.55
                radius = step * math.sqrt(float(k))
                cx = tx + radius * math.cos(angle)
                cy = ty + radius * math.sin(angle)
                if not grid.overlaps(cx, cy, rx, ry):
                    chosen = (cx, cy)
                    break

        if chosen is None:
            # Perimeter fallback guarantees 0.0% hull AABB overlap for arbitrarily dense unit counts.
            r = grid.max_extent + max(rx, ry) + HULL_GAP * 2.0
            rad_step = max(rx, ry) + HULL_GAP
            while True:
                cx = r * math.cos(base_angle)
                cy = r * math.sin(base_angle)
                if not grid.overlaps(cx, cy, rx, ry):
                    chosen = (cx, cy)
                    break
                r += rad_step

        centers[uid] = chosen
        placed_flags[uid] = True
        grid.insert(chosen[0], chosen[1], rx, ry)

    return centers


def _place_outer_orbits(
    pair_components: list[list[int]],
    isolated_nodes: list[int],
    node_ids: list[str],
    unit_outer_radius: float,
) -> dict[int, tuple[float, float]]:
    """Place disconnected pairs (band 0) and isolated nodes (band 1) on HD11 outer orbits."""
    coords: dict[int, tuple[float, float]] = {}

    # Band 0: Dyads (2-node components)
    pair_radius = max(160.0, unit_outer_radius + 120.0)
    sorted_pairs = sorted(
        (sorted(comp, key=lambda u: node_ids[u]) for comp in pair_components),
        key=lambda c: (node_ids[c[0]], node_ids[c[1]]),
    )
    pair_idx = 0
    cur_r = pair_radius
    while pair_idx < len(sorted_pairs):
        capacity = max(6, int((2.0 * math.pi * cur_r) / 96.0))
        ring_slice = sorted_pairs[pair_idx : pair_idx + capacity]
        step_ang = (2.0 * math.pi) / max(1, len(ring_slice))
        for slot, comp in enumerate(ring_slice):
            ang = slot * step_ang
            cx = cur_r * math.cos(ang)
            cy = cur_r * math.sin(ang)
            # Offset pair tangentially by +/- 19px.
            tx = -math.sin(ang) * 19.0
            ty = math.cos(ang) * 19.0
            coords[comp[0]] = (cx - tx, cy - ty)
            coords[comp[1]] = (cx + tx, cy + ty)
        pair_idx += len(ring_slice)
        if pair_idx < len(sorted_pairs):
            cur_r += 90.0

    # Band 1: Isolated nodes (degree 0)
    iso_radius = (cur_r + 110.0) if sorted_pairs else max(160.0, unit_outer_radius + 110.0)
    sorted_iso = sorted(isolated_nodes, key=lambda u: node_ids[u])
    iso_idx = 0
    cur_r = iso_radius
    while iso_idx < len(sorted_iso):
        capacity = max(8, int((2.0 * math.pi * cur_r) / 48.0))
        ring_slice = sorted_iso[iso_idx : iso_idx + capacity]
        step_ang = (2.0 * math.pi) / max(1, len(ring_slice))
        for slot, u in enumerate(ring_slice):
            ang = slot * step_ang + 0.17
            coords[u] = (cur_r * math.cos(ang), cur_r * math.sin(ang))
        iso_idx += len(ring_slice)
        if iso_idx < len(sorted_iso):
            cur_r += 60.0

    return coords


def compute_graph_intelligence(
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    *,
    content_token: str,
) -> dict[str, Any]:
    """Run the full deterministic graph intelligence pipeline on normalized graph nodes and edges."""
    t0 = time.perf_counter()

    # Deduplicate and sort nodes deterministically by entity ID.
    node_doc_map: dict[str, frozenset[str]] = {}
    for n_item in nodes:
        eid = str(n_item.get("id") or "")
        if not eid:
            continue
        raw_sources = n_item.get("sources") or ()
        node_doc_map[eid] = frozenset(str(s) for s in raw_sources if s)

    node_ids = sorted(node_doc_map.keys())
    n = len(node_ids)
    if n == 0:
        build_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {
            "status": "ready",
            "retry_after_ms": None,
            "algo_version": ALGO_VERSION,
            "content_token": content_token,
            "brandes_mode": "exact",
            "units": [],
            "entity_metrics": {},
            "stats": {
                "units": 0,
                "modularity": 0.0,
                "build_ms": build_ms,
                "cached": False,
            },
        }

    node_docs = [node_doc_map[eid] for eid in node_ids]
    adj, pair_weights, _adj_sets = compute_composite_weights(node_ids, node_docs, edges)
    _disparity_alpha = compute_disparity_alpha(adj, pair_weights)
    degrees = [len(adj[u]) for u in range(n)]

    # Centrality: PageRank (60 rounds) + Tiered Stratified Brandes Betweenness.
    pr_raw = _compute_pagerank(adj, rounds=60)
    bc_raw, brandes_mode = _compute_brandes(adj, node_ids)
    pr_ranks = _percentile_ranks(pr_raw, node_ids, zero_floor=False)
    bc_ranks = _percentile_ranks(bc_raw, node_ids, zero_floor=True)
    deg_ranks = _percentile_ranks([float(d) for d in degrees], node_ids, zero_floor=True)
    importance = [
        round(min(1.0, max(0.0, 0.50 * pr_ranks[u] + 0.30 * bc_ranks[u] + 0.20 * deg_ranks[u])), 6)
        for u in range(n)
    ]

    # Partition components into units (size >= 3), pairs (size == 2), and isolated (size == 1).
    components = _connected_components(adj)
    unit_nodes: list[int] = []
    pair_components: list[list[int]] = []
    isolated_nodes: list[int] = []
    for comp in components:
        csize = len(comp)
        if csize == 1:
            isolated_nodes.append(comp[0])
        elif csize == 2:
            pair_components.append(comp)
        else:
            unit_nodes.extend(comp)

    unit_nodes.sort()
    unit_groups: list[list[int]] = []
    if unit_nodes:
        u_idx = {u: i for i, u in enumerate(unit_nodes)}
        sub_adj: list[list[tuple[int, float]]] = [[] for _ in range(len(unit_nodes))]
        for i, u in enumerate(unit_nodes):
            for v, w in adj[u]:
                j = u_idx.get(v)
                if j is not None:
                    sub_adj[i].append((j, w))
        sub_ids = [node_ids[u] for u in unit_nodes]
        comm_labels = _weighted_louvain(sub_adj, sub_ids)
        buckets: dict[int, list[int]] = defaultdict(list)
        for i, c in enumerate(comm_labels):
            buckets[c].append(unit_nodes[i])
        raw_groups = [sorted(grp) for grp in buckets.values()]
        unit_groups = _subsplit_large_units(raw_groups, adj, node_ids, max_unit_size=40)

    # Order units deterministically by (-size, -anchor_importance, anchor_entity_id).
    unit_records: list[dict[str, Any]] = []
    for members in unit_groups:
        anchor_u = min(members, key=lambda u: (-importance[u], -degrees[u], node_ids[u]))
        unit_records.append(
            {
                "members": members,
                "anchor_u": anchor_u,
                "anchor_entity_id": node_ids[anchor_u],
                "size": len(members),
                "anchor_imp": importance[anchor_u],
            }
        )
    unit_records.sort(key=lambda r: (-r["size"], -r["anchor_imp"], r["anchor_entity_id"]))

    node_unit = [-1] * n
    node_orbit: list[OrbitKind] = ["isolated"] * n
    for comp in pair_components:
        for u in comp:
            node_orbit[u] = "pair"
    for uid, rec in enumerate(unit_records):
        for u in rec["members"]:
            node_unit[u] = uid
            node_orbit[u] = "unit"

    # Modularity Q and per-unit modularity_share over unit nodes.
    num_units = len(unit_records)
    unit_in = [0.0] * num_units
    unit_tot = [0.0] * num_units
    unit_affinity: dict[tuple[int, int], float] = defaultdict(float)
    m2_units = 0.0
    for u in unit_nodes:
        cu = node_unit[u]
        for v, w in adj[u]:
            cv = node_unit[v]
            unit_tot[cu] += w
            m2_units += w
            if cv == cu:
                unit_in[cu] += w
            elif cv >= 0 and cu < cv:
                unit_affinity[(cu, cv)] += w

    modularity_shares = [0.0] * num_units
    total_modularity = 0.0
    if m2_units > 0.0:
        for uid in range(num_units):
            share = (unit_in[uid] / m2_units) - ((unit_tot[uid] / m2_units) ** 2)
            modularity_shares[uid] = round(share, 6)
            total_modularity += share

    # Participation Coefficient P_i = 1 - sum_c (k_ic / k_i)^2
    participation = [0.0] * n
    for u in range(n):
        if node_orbit[u] != "unit" or not adj[u]:
            continue
        s_u = sum(w for _, w in adj[u])
        if s_u <= 0.0:
            continue
        by_c: dict[int, float] = defaultdict(float)
        for v, w in adj[u]:
            cv = node_unit[v]
            if cv >= 0:
                by_c[cv] += w
        sum_sq = sum((wc / s_u) ** 2 for wc in by_c.values())
        participation[u] = round(min(1.0, max(0.0, 1.0 - sum_sq)), 6)

    # Intra-unit superellipse layouts + Unit-First Meta Layout.
    intra_locals: list[dict[int, tuple[float, float]]] = []
    for uid, rec in enumerate(unit_records):
        loc, rx, ry = _layout_intra_unit(rec["members"], importance, degrees, node_ids)
        rec["rx"] = rx
        rec["ry"] = ry
        intra_locals.append(loc)

    unit_centers = _place_units_meta_layout(unit_records, unit_affinity)
    node_coords: dict[int, tuple[float, float]] = {}
    unit_outer_radius = 0.0
    units_out: list[dict[str, Any]] = []
    for uid, rec in enumerate(unit_records):
        cx, cy = unit_centers[uid]
        rx, ry = rec["rx"], rec["ry"]
        extent = math.hypot(cx, cy) + math.hypot(rx, ry)
        if extent > unit_outer_radius:
            unit_outer_radius = extent
        units_out.append(
            {
                "id": uid,
                "anchor_entity_id": rec["anchor_entity_id"],
                "size": rec["size"],
                "cx": round(cx, 2),
                "cy": round(cy, 2),
                "rx": round(rx, 2),
                "ry": round(ry, 2),
                "modularity_share": modularity_shares[uid],
            }
        )
        for u, (lx, ly) in intra_locals[uid].items():
            node_coords[u] = (cx + lx, cy + ly)

    outer_coords = _place_outer_orbits(pair_components, isolated_nodes, node_ids, unit_outer_radius)
    node_coords.update(outer_coords)

    entity_metrics: dict[str, dict[str, Any]] = {}
    for u, eid in enumerate(node_ids):
        px, py = node_coords.get(u, (0.0, 0.0))
        entity_metrics[eid] = {
            "unit_id": node_unit[u],
            "importance": importance[u],
            "pagerank_rank": round(pr_ranks[u], 6),
            "betweenness_rank": round(bc_ranks[u], 6),
            "participation": participation[u],
            "x": round(px, 2),
            "y": round(py, 2),
            "orbit": node_orbit[u],
        }

    build_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {
        "status": "ready",
        "retry_after_ms": None,
        "algo_version": ALGO_VERSION,
        "content_token": content_token,
        "brandes_mode": brandes_mode,
        "units": units_out,
        "entity_metrics": entity_metrics,
        "stats": {
            "units": len(units_out),
            "modularity": round(total_modularity, 6),
            "build_ms": build_ms,
            "cached": False,
        },
    }


def _building_response(content_token: str, active_count: int) -> dict[str, Any]:
    return {
        "status": "building",
        "retry_after_ms": RETRY_AFTER_MS,
        "algo_version": ALGO_VERSION,
        "content_token": content_token,
        "brandes_mode": select_brandes_mode(active_count),
        "units": [],
        "entity_metrics": {},
        "stats": {
            "units": 0,
            "modularity": 0.0,
            "build_ms": 0.0,
            "cached": False,
        },
    }


def _store_ram_cached(db_token: Any, ram_key: tuple[Any, ...], payload: dict[str, Any], content_token: str) -> None:
    if db_token is None:
        return
    cached_copy = dict(payload)
    stats_copy = dict(payload.get("stats") or {})
    stats_copy["cached"] = True
    cached_copy["stats"] = stats_copy
    raw = json.dumps(cached_copy, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    _INTEL_RAM_CACHE.put(db_token, ram_key, raw, secondary_token=content_token)


def _schedule_background_build(
    *,
    key_digest: str,
    ram_key: tuple[Any, ...],
    db_token: Any,
    data_dir: str | Path,
    content_token: str,
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
) -> None:
    with _META_LOCK:
        existing = _BUILDING_FUTURES.get(key_digest)
        if existing is not None and not existing.done():
            return

        def _worker() -> None:
            lock = _get_key_lock(key_digest)
            try:
                with lock:
                    disk_path = _disk_cache_path(data_dir, key_digest)
                    existing_disk = _read_disk_cache(disk_path, expected_token=content_token)
                    if existing_disk is not None:
                        _store_ram_cached(db_token, ram_key, existing_disk, content_token)
                        return
                    built = compute_graph_intelligence(nodes, edges, content_token=content_token)
                    _write_disk_cache(data_dir, key_digest, built)
                    _store_ram_cached(db_token, ram_key, built, content_token)
            finally:
                with _META_LOCK:
                    _BUILDING_FUTURES.pop(key_digest, None)

        _BUILDING_FUTURES[key_digest] = _BG_EXECUTOR.submit(_worker)


def _resolve_with_3tier_cache(
    *,
    db_file: str | Path,
    data_dir: str | Path,
    ram_key: tuple[Any, ...],
    full_key_builder: Any,
    revalidate_token_fn: Any,
    load_graph_fn: Any,
    sync_node_limit: int = SYNC_BUILD_NODE_LIMIT,
) -> dict[str, Any]:
    """Execute Tier-1 (RAM) -> Tier-2 (Disk zstd) -> Tier-3 (Single-flight sync/async build)."""
    db_token = dbm.db_change_token(db_file)

    # Tier-1 RAM fast path (primary token match -> zero SQLite reads; fallback revalidation via secondary token).
    ram_bytes = _INTEL_RAM_CACHE.peek(db_token, ram_key)
    if ram_bytes is None:
        ram_bytes = _INTEL_RAM_CACHE.get_or_revalidate(db_token, ram_key, revalidate_token_fn)
    if ram_bytes is not None:
        return json.loads(ram_bytes.decode("utf-8"))

    # Tier-2 Disk fast path before loading full graph rows: check disk cache via lightweight content_token.
    fast_token = revalidate_token_fn()
    if fast_token:
        fast_digest = _canonical_key_digest(full_key_builder(fast_token))
        fast_disk_hit = _read_disk_cache(_disk_cache_path(data_dir, fast_digest), expected_token=fast_token)
        if fast_disk_hit is not None:
            _store_ram_cached(db_token, ram_key, fast_disk_hit, fast_token)
            return fast_disk_hit

    # Load graph snapshot & exact content_token from a single read transaction.
    content_token, nodes, edges = load_graph_fn()
    full_key = full_key_builder(content_token)
    key_digest = _canonical_key_digest(full_key)
    disk_path = _disk_cache_path(data_dir, key_digest)

    # Tier-2 Disk check before acquiring per-key build lock (handles token change between fast check and snapshot).
    disk_hit = _read_disk_cache(disk_path, expected_token=content_token)
    if disk_hit is not None:
        _store_ram_cached(db_token, ram_key, disk_hit, content_token)
        return disk_hit

    # Tier-3 Build policy: async non-blocking for N > sync_node_limit; sync single-flight for N <= sync_node_limit.
    if len(nodes) > sync_node_limit:
        active_cnt = sum(1 for n_item in nodes if int(n_item.get("degree") or 0) > 0)
        _schedule_background_build(
            key_digest=key_digest,
            ram_key=ram_key,
            db_token=db_token,
            data_dir=data_dir,
            content_token=content_token,
            nodes=nodes,
            edges=edges,
        )
        return _building_response(content_token, active_cnt)

    lock = _get_key_lock(key_digest)
    with lock:
        # Double-check Tier-1 and Tier-2 after acquiring single-flight lock.
        ram_again = _INTEL_RAM_CACHE.peek(db_token, ram_key)
        if ram_again is not None:
            return json.loads(ram_again.decode("utf-8"))
        disk_again = _read_disk_cache(disk_path, expected_token=content_token)
        if disk_again is not None:
            _store_ram_cached(db_token, ram_key, disk_again, content_token)
            return disk_again

        built = compute_graph_intelligence(nodes, edges, content_token=content_token)
        _write_disk_cache(data_dir, key_digest, built)
        _store_ram_cached(db_token, ram_key, built, content_token)
        return built


def get_kb_graph_intelligence(
    db_file: str | Path,
    data_dir: str | Path,
    *,
    kb_id: int,
    include_hidden: bool = False,
    include_inferred: bool = True,
    as_of: str | None = None,
    sync_node_limit: int = SYNC_BUILD_NODE_LIMIT,
) -> dict[str, Any]:
    """Return precomputed graph intelligence for a single KB using the 3-tier A4-compliant cache.

    Intentionally omits entity_language/locale from the cache key so topology and coordinates share across viewer languages while isolating kb_id, include_hidden, include_inferred, as_of, and content_token.
    """
    db_str = str(db_file)
    as_of_key = as_of or ""
    ram_key = (
        "kb_intel",
        ALGO_VERSION,
        db_str,
        int(kb_id),
        bool(include_hidden),
        bool(include_inferred),
        as_of_key,
    )

    def _full_key(content_token: str) -> tuple[Any, ...]:
        return (*ram_key, content_token)

    def _revalidate() -> str | None:
        return dbm.graph_content_token(db_file, kb_id, include_layers=False)

    def _load_graph() -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
        conn = dbm.connect_existing(db_file, readonly=True)
        try:
            conn.execute("BEGIN")
            token = dbm.graph_content_token_from_conn(conn, kb_id, include_layers=False) or ""
            raw = graph_json(
                conn,
                include_hidden=include_hidden,
                kb_id=kb_id,
                include_inferred=include_inferred,
                as_of=as_of,
            )
            return token, list(raw.get("nodes") or []), list(raw.get("edges") or [])
        finally:
            try:
                conn.rollback()
            except Exception:  # noqa: BLE001
                pass
            conn.close()

    return _resolve_with_3tier_cache(
        db_file=db_file,
        data_dir=data_dir,
        ram_key=ram_key,
        full_key_builder=_full_key,
        revalidate_token_fn=_revalidate,
        load_graph_fn=_load_graph,
        sync_node_limit=sync_node_limit,
    )


def get_theme_graph_intelligence(
    db_file: str | Path,
    data_dir: str | Path,
    *,
    theme_id: int,
    kb_number: str | None = None,
    max_nodes: int = 600,
    sync_node_limit: int = SYNC_BUILD_NODE_LIMIT,
) -> dict[str, Any]:
    """Return precomputed graph intelligence for an aggregated theme graph using the 3-tier A4-compliant cache."""
    db_str = str(db_file)
    kb_filter = str(kb_number or "").strip()
    bounded_max_nodes = max(1, min(int(max_nodes), 1200))
    ram_key = (
        "theme_intel",
        ALGO_VERSION,
        db_str,
        int(theme_id),
        kb_filter,
        bounded_max_nodes,
    )

    def _full_key(content_token: str) -> tuple[Any, ...]:
        return (*ram_key, content_token)

    def _revalidate() -> str | None:
        return dbm.theme_graph_content_token(db_file, theme_id, include_layers=False)

    def _load_graph() -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
        conn = dbm.connect_existing(db_file, readonly=True)
        try:
            conn.execute("BEGIN")
            members = theme_member_shared_kbs(conn, theme_id)
            member_ids = [int(m["id"]) for m in members]
            token = dbm.theme_graph_content_token_from_conn(conn, theme_id, member_ids, include_layers=False) or ""
            raw = theme_graph_payload(
                conn,
                theme_id,
                kb_number=kb_filter or None,
                max_nodes=bounded_max_nodes,
                include_layers=False,
            )
            return token, list(raw.get("nodes") or []), list(raw.get("edges") or [])
        finally:
            try:
                conn.rollback()
            except Exception:  # noqa: BLE001
                pass
            conn.close()

    return _resolve_with_3tier_cache(
        db_file=db_file,
        data_dir=data_dir,
        ram_key=ram_key,
        full_key_builder=_full_key,
        revalidate_token_fn=_revalidate,
        load_graph_fn=_load_graph,
        sync_node_limit=sync_node_limit,
    )
