"""Summary of the HTTP response times from the API access log (docs/implementation/TELEMETRY.md Section 3.9).

The API writes one line for each request (logger ``claire.api.access``, ``SafeAccessLogMiddleware``) and one line for each measured control response of a browser (logger ``claire.web.interaction``) to ``<log directory>/claire/api.log``. This module reads those lines and makes one summary: totals, each route, bursts of requests, and each control.

The time at the start of an access line is the end of the request. The start of the request is that time minus ``duration_ms``. The time covers the API process only: not the edge, not the network, not the browser.
"""

from __future__ import annotations

import heapq
import json
import math
import re
from array import array
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..core.log_paths import claire_log_dir, dated_log_date, dated_log_files
from ..core.timefmt import parse_instant, utc_text

__all__ = [
    "API_LOG_NAME",
    "BURST_GAP_MS",
    "BURST_MIN_REQUESTS",
    "DEFAULT_BUDGET_MS",
    "NO_ROUTE_LABEL",
    "AccessRecord",
    "InteractionRecord",
    "collect_request_latency",
    "latest_api_start_at",
    "parse_access_line",
    "parse_interaction_line",
    "route_label",
    "summarize",
]

API_LOG_NAME = "api.log"
# The budget that the Support Bundle and the CLI use when the caller gives no other value.
DEFAULT_BUDGET_MS = 250.0
# The label of a path that has no route in ``ROUTE_POLICY``, or that the prefix parser refuses or redirects.
NO_ROUTE_LABEL = "(no route)"
# A request joins the current burst when it starts not later than this time after the latest end time in the burst.
BURST_GAP_MS = 500.0
# A burst with fewer requests is not in the summary.
BURST_MIN_REQUESTS = 5

_MAX_ROUTES = 200
_MAX_CONTROLS = 200
_MAX_WINDOW_ROUTES = 20
_MAX_WINDOW_CONTROLS = 20
_MAX_SLOWEST_BURSTS = 10
_MAX_BURST_REQUESTS = 5
_MAX_REPEATED_ROUTES = 30
_DAY_SECONDS = 86400.0
_HOST_API_LOG_NAME = "host-api.log"
_HEALTH_ROUTES = frozenset({"/health", "/metrics"})
# The route label of each ``(method, path)`` of one summary is kept up to this number of paths. A path with a token is different for each item, thus the table has a limit.
_MAX_LABEL_CACHE = 50_000

_ACCESS_MARK = "[claire.api.access] request "
_INTERACTION_MARK = "[claire.web.interaction] interaction "
_NUMBER = r"\d+(?:\.\d+)?"
# ``path`` is greedy: a path can have a space, and a path can have the text " status=200 duration_ms=1.0". The last "status" and "duration_ms" of the line are the real fields. The fields after ``duration_ms`` (``accept``, ``agent_server``) are ignored.
_ACCESS_RE = re.compile(rf"^(?P<time>\S+) +\S+ +\[claire\.api\.access\] request id=\S+ method=(?P<method>\S+) path=(?P<path>.*) status=(?P<status>\d+) duration_ms=(?P<duration>{_NUMBER})(?: .*)?$")
# ``page`` and ``slowest`` are route labels. The label ``(no route)`` has a space, thus the two fields are greedy.
_INTERACTION_RE = re.compile(rf"^(?P<time>\S+) +\S+ +\[claire\.web\.interaction\] interaction kind=(?P<kind>\S+) page=(?P<page>.*) control=(?P<control>\S+) ack_ms=(?P<ack>{_NUMBER}) duration_ms=(?P<duration>{_NUMBER}) requests=(?P<requests>\d+) slowest=(?P<slowest>.*) slowest_ms=(?P<slowest_ms>{_NUMBER})(?: .*)?$")


@dataclass(frozen=True, slots=True)
class AccessRecord:
    """One line of the logger ``claire.api.access``."""

    at: float            # Unix seconds of the line: the end of the request.
    method: str
    path: str            # The full request path with the namespace prefix, without the query string.
    status: int
    duration_ms: float


@dataclass(frozen=True, slots=True)
class InteractionRecord:
    """One line of the logger ``claire.web.interaction``."""

    at: float            # Unix seconds of the line.
    kind: str            # ``click`` or ``navigation``.
    page: str            # The route label of the page.
    control: str
    ack_ms: float        # The time to the first visible change.
    duration_ms: float   # The time until the response of the control is complete.
    requests: int
    slowest: str         # ``<METHOD>:<route label>`` of the slowest request, or ``-`` when ``requests`` is 0.
    slowest_ms: float


def route_label(method: str, path: str) -> str:
    """The label of a request path for grouping. The label has no user name, number, or token.

    ``path`` is the full request path without the query string. The prefix parser of ``claire.api.namespace`` splits the namespace prefix, and ``lookup_route_key`` gives the route template of the remaining path. The label is the prefix kind plus the template: ``/@{username}`` for a user prefix, ``/kb/{number}`` for a knowledge base prefix, ``/themes/{number}`` for the old theme prefix (after the user prefix when the path has the two), and the template alone for a path without a prefix. A path that has no route, or that the prefix parser refuses or redirects, gets ``NO_ROUTE_LABEL``. The function raises no error for a string input.
    """
    # The imports are here because ``claire.api`` modules import ``claire.ops`` modules.
    from ..api.namespace import PathRedirect, PathRejected, parse_request_path
    from ..api.security import lookup_route_key

    try:
        parsed = parse_request_path(path, None)
    except (PathRejected, PathRedirect):
        return NO_ROUTE_LABEL
    template = lookup_route_key(method, parsed.inner_path)
    if template is None:
        return NO_ROUTE_LABEL
    if parsed.kb_number is not None:
        return "/kb/{number}" + template
    prefix = "" if parsed.username is None else "/@{username}"
    if parsed.theme_number is not None:
        prefix += "/themes/{number}"
    return prefix + template


def parse_access_line(line: str) -> AccessRecord | None:
    """The record of an access line, or ``None`` for each other line. Fields after ``duration_ms`` are permitted and ignored."""
    if _ACCESS_MARK not in line:
        return None
    match = _ACCESS_RE.match(line.rstrip("\r\n"))
    if match is None:
        return None
    try:
        at = parse_instant(match.group("time"))
    except ValueError:
        return None
    return AccessRecord(at=at, method=match.group("method"), path=match.group("path"), status=int(match.group("status")), duration_ms=float(match.group("duration")))


def parse_interaction_line(line: str) -> InteractionRecord | None:
    """The record of an interaction line, or ``None`` for each other line. Fields after ``slowest_ms`` are permitted and ignored."""
    if _INTERACTION_MARK not in line:
        return None
    match = _INTERACTION_RE.match(line.rstrip("\r\n"))
    if match is None:
        return None
    try:
        at = parse_instant(match.group("time"))
    except ValueError:
        return None
    return InteractionRecord(
        at=at,
        kind=match.group("kind"),
        page=match.group("page"),
        control=match.group("control"),
        ack_ms=float(match.group("ack")),
        duration_ms=float(match.group("duration")),
        requests=int(match.group("requests")),
        slowest=match.group("slowest"),
        slowest_ms=float(match.group("slowest_ms")),
    )


def _percentile(sorted_values: Any, percent: float) -> float | None:
    """The nearest-rank percentile of a sorted sequence, rounded to 0.1 ms. ``None`` for an empty sequence."""
    count = len(sorted_values)
    if count == 0:
        return None
    rank = max(1, math.ceil(percent / 100.0 * count))
    return round(sorted_values[rank - 1], 1)


def _over(values: Iterable[float], budget_ms: float) -> int:
    return sum(1 for value in values if value > budget_ms)


def _burst_summary(members: list[int], wall_ms: float, starts: Any, durations: Any, keys: Any, key_names: list[tuple[str, str]], repeated: list[tuple[int, int]]) -> dict[str, Any]:
    slowest = heapq.nlargest(_MAX_BURST_REQUESTS, members, key=durations.__getitem__)
    return {
        "start": utc_text(starts[members[0]]),
        "wall_ms": round(wall_ms, 1),
        "requests": len(members),
        "slowest_requests": [{"method": key_names[keys[i]][0], "route": key_names[keys[i]][1], "duration_ms": round(durations[i], 1)} for i in slowest],
        "repeated": [{"method": key_names[key][0], "route": key_names[key][1], "count": count} for key, count in repeated],
    }


def _summarize_bursts(ends: Any, durations: Any, keys: Any, key_names: list[tuple[str, str]]) -> dict[str, Any]:
    """Group the requests into bursts and report the bursts with ``BURST_MIN_REQUESTS`` requests or more."""
    starts = array("d", (end - duration / 1000.0 for end, duration in zip(ends, durations)))
    gap = BURST_GAP_MS / 1000.0
    walls = array("d")
    # The bursts with the longest wall time: a heap of ``(wall_ms, -sequence, members, repeated)``. Of two bursts with the same wall time, the earlier burst stays.
    longest: list[tuple[float, int, list[int], list[tuple[int, int]]]] = []
    repeated_bursts: Counter[int] = Counter()
    repeated_highest: dict[int, int] = {}
    sequence = 0

    def close(members: list[int], latest_end: float) -> None:
        nonlocal sequence
        if len(members) < BURST_MIN_REQUESTS:
            return
        wall_ms = (latest_end - starts[members[0]]) * 1000.0
        walls.append(wall_ms)
        counts = Counter(keys[i] for i in members)
        repeated = sorted(((key, count) for key, count in counts.items() if count > 1), key=lambda pair: (-pair[1], key_names[pair[0]]))
        for key, count in repeated:
            repeated_bursts[key] += 1
            if count > repeated_highest.get(key, 0):
                repeated_highest[key] = count
        sequence += 1
        item = (wall_ms, -sequence, members, repeated)
        if len(longest) < _MAX_SLOWEST_BURSTS:
            heapq.heappush(longest, item)
        elif item[:2] > longest[0][:2]:
            heapq.heapreplace(longest, item)

    members: list[int] = []
    latest_end = 0.0
    for index in sorted(range(len(starts)), key=starts.__getitem__):
        if members and starts[index] > latest_end + gap:
            close(members, latest_end)
            members = []
        if not members or ends[index] > latest_end:
            latest_end = ends[index]
        members.append(index)
    if members:
        close(members, latest_end)

    sorted_walls = sorted(walls)
    repeated_routes = sorted(repeated_bursts, key=lambda key: (-repeated_bursts[key], -repeated_highest[key], key_names[key]))[:_MAX_REPEATED_ROUTES]
    return {
        "gap_ms": BURST_GAP_MS,
        "min_requests": BURST_MIN_REQUESTS,
        "count": len(sorted_walls),
        "wall_ms": {"p50_ms": _percentile(sorted_walls, 50), "p95_ms": _percentile(sorted_walls, 95), "max_ms": _percentile(sorted_walls, 100)},
        "slowest": [_burst_summary(item[2], item[0], starts, durations, keys, key_names, item[3]) for item in sorted(longest, key=lambda item: (-item[0], -item[1]))],
        "repeated_routes": [{"method": key_names[key][0], "route": key_names[key][1], "bursts": repeated_bursts[key], "max_count": repeated_highest[key]} for key in repeated_routes],
    }


def _requests_summary(durations: Any, budget_ms: float) -> dict[str, Any]:
    ordered = sorted(durations)
    return {
        "count": len(ordered),
        "over_budget": _over(ordered, budget_ms),
        "p50_ms": _percentile(ordered, 50),
        "p95_ms": _percentile(ordered, 95),
        "p99_ms": _percentile(ordered, 99),
        "max_ms": _percentile(ordered, 100),
    }


def _summarize_routes(
    indices: Iterable[int],
    durations: Any,
    keys: Any,
    key_names: list[tuple[str, str]],
    *,
    budget_ms: float,
    limit: int,
) -> tuple[list[dict[str, Any]], int]:
    route_durations: dict[int, Any] = {}
    for index in indices:
        key = keys[index]
        bucket = route_durations.get(key)
        if bucket is None:
            bucket = route_durations[key] = array("d")
        bucket.append(durations[index])
    routes: list[dict[str, Any]] = []
    for key, values in route_durations.items():
        method, route = key_names[key]
        ordered = sorted(values)
        routes.append({"method": method, "route": route, "count": len(ordered), "p50_ms": _percentile(ordered, 50), "p95_ms": _percentile(ordered, 95), "max_ms": _percentile(ordered, 100), "over_budget": _over(ordered, budget_ms)})
    routes.sort(key=lambda item: (-item["over_budget"], -item["p95_ms"], item["method"], item["route"]))
    return routes[:limit], max(0, len(routes) - limit)


def _summarize_interactions(
    indices: Iterable[int],
    interaction_durations: Any,
    interaction_acks: Any,
    interaction_controls: Any,
    control_names: list[tuple[str, str, str]],
    interaction_slowest: list[str],
    *,
    budget_ms: float,
    limit: int,
) -> dict[str, Any]:
    # For each ``(kind, page, control)``: the durations, the times to the first visible change, and the ``slowest`` texts of the records over the budget.
    controls: dict[int, tuple[Any, Any, Counter[str]]] = {}
    count = 0
    for index in indices:
        count += 1
        control_key = interaction_controls[index]
        group = controls.get(control_key)
        if group is None:
            group = controls[control_key] = (array("d"), array("d"), Counter())
        duration = interaction_durations[index]
        group[0].append(duration)
        group[1].append(interaction_acks[index])
        if duration > budget_ms:
            group[2][interaction_slowest[index]] += 1

    control_items: list[dict[str, Any]] = []
    for control_key, (control_durations, acks, slowest) in controls.items():
        kind, page, control = control_names[control_key]
        ordered = sorted(control_durations)
        control_items.append({
            "kind": kind,
            "page": page,
            "control": control,
            "count": len(ordered),
            "p50_ms": _percentile(ordered, 50),
            "p95_ms": _percentile(ordered, 95),
            "max_ms": _percentile(ordered, 100),
            "ack_p95_ms": _percentile(sorted(acks), 95),
            "over_budget": _over(ordered, budget_ms),
            # The most frequent ``slowest`` text of the records over the budget: ``<METHOD>:<route label>``, or ``-`` when those records sent no request. ``None`` when no record is over the budget.
            "slowest_request": min(slowest, key=lambda text: (-slowest[text], text)) if slowest else None,
        })
    control_items.sort(key=lambda item: (-item["over_budget"], -item["p95_ms"], item["kind"], item["page"], item["control"]))
    return {
        "count": count,
        "over_budget": sum(item["over_budget"] for item in control_items),
        "ack_over_budget": sum(_over(group[1], budget_ms) for group in controls.values()),
        "controls": control_items[:limit],
        "controls_omitted": max(0, len(control_items) - limit),
    }


def _summarize_window(
    access_indices: list[int],
    interaction_indices: list[int],
    *,
    ends: Any,
    durations: Any,
    keys: Any,
    key_names: list[tuple[str, str]],
    is_health: Any,
    interaction_ats: Any,
    interaction_durations: Any,
    interaction_acks: Any,
    interaction_controls: Any,
    control_names: list[tuple[str, str, str]],
    interaction_slowest: list[str],
    budget_ms: float,
    cutoff: float | None,
) -> dict[str, Any]:
    first: float | None = None
    last: float | None = None
    window_durations = array("d")
    window_excl_health = array("d")
    for index in access_indices:
        at = ends[index]
        if first is None or at < first:
            first = at
        if last is None or at > last:
            last = at
        duration = durations[index]
        window_durations.append(duration)
        if not is_health[index]:
            window_excl_health.append(duration)
    for index in interaction_indices:
        at = interaction_ats[index]
        if first is None or at < first:
            first = at
        if last is None or at > last:
            last = at
    routes, routes_omitted = _summarize_routes(access_indices, durations, keys, key_names, budget_ms=budget_ms, limit=_MAX_WINDOW_ROUTES)
    interactions = _summarize_interactions(
        interaction_indices,
        interaction_durations,
        interaction_acks,
        interaction_controls,
        control_names,
        interaction_slowest,
        budget_ms=budget_ms,
        limit=_MAX_WINDOW_CONTROLS,
    )
    return {
        "period": {
            "from": None if first is None else utc_text(first),
            "to": None if last is None else utc_text(last),
            "access_lines": len(access_indices),
            "interaction_lines": len(interaction_indices),
            "cutoff": None if cutoff is None else utc_text(cutoff),
        },
        "requests": _requests_summary(window_durations, budget_ms),
        "requests_excl_health": _requests_summary(window_excl_health, budget_ms),
        "routes": routes,
        "routes_omitted": routes_omitted,
        "interactions": interactions,
    }


def _summarize_by_day(
    *,
    ends: Any,
    durations: Any,
    is_health: Any,
    interaction_ats: Any,
    interaction_durations: Any,
    interaction_acks: Any,
    budget_ms: float,
) -> list[dict[str, Any]]:
    days_requests: dict[str, tuple[Any, Any]] = {}
    days_interactions: dict[str, tuple[Any, Any]] = {}
    for at, duration, health in zip(ends, durations, is_health):
        day = datetime.fromtimestamp(at, tz=timezone.utc).date().isoformat()
        bucket = days_requests.get(day)
        if bucket is None:
            bucket = days_requests[day] = (array("d"), array("d"))
        bucket[0].append(duration)
        if not health:
            bucket[1].append(duration)
    for at, duration, ack in zip(interaction_ats, interaction_durations, interaction_acks):
        day = datetime.fromtimestamp(at, tz=timezone.utc).date().isoformat()
        bucket = days_interactions.get(day)
        if bucket is None:
            bucket = days_interactions[day] = (array("d"), array("d"))
        bucket[0].append(duration)
        bucket[1].append(ack)

    out: list[dict[str, Any]] = []
    for day in sorted(set(days_requests) | set(days_interactions)):
        req_all, req_excl = days_requests.get(day, ((), ()))
        int_dur, int_ack = days_interactions.get(day, ((), ()))
        out.append({
            "date": day,
            "requests": _requests_summary(req_all, budget_ms),
            "requests_excl_health": _requests_summary(req_excl, budget_ms),
            "interactions": {
                "count": len(int_dur),
                "over_budget": _over(int_dur, budget_ms),
                "ack_over_budget": _over(int_ack, budget_ms),
            },
        })
    return out


def summarize(
    records: Iterable[AccessRecord | InteractionRecord],
    *,
    budget_ms: float,
    now: float | None = None,
    since_restart_at: float | None = None,
) -> dict[str, Any]:
    """The summary of access records and interaction records, as a value that ``json.dumps`` accepts.

    ``records`` is read one time, in any order. A value is over the budget when it is more than ``budget_ms``. A percentile is the nearest-rank value of the sorted list, rounded to 0.1 ms; it is ``None`` when there is no record.
    """
    ends = array("d")
    durations = array("d")
    keys = array("I")
    is_health = array("B")
    key_index: dict[tuple[str, str], int] = {}
    key_names: list[tuple[str, str]] = []
    label_cache: dict[tuple[str, str], tuple[int, bool]] = {}

    interaction_ats = array("d")
    interaction_durations = array("d")
    interaction_acks = array("d")
    interaction_controls = array("I")
    control_index: dict[tuple[str, str, str], int] = {}
    control_names: list[tuple[str, str, str]] = []
    interaction_slowest: list[str] = []

    first: float | None = None
    last: float | None = None

    for record in records:
        if first is None or record.at < first:
            first = record.at
        if last is None or record.at > last:
            last = record.at
        if isinstance(record, AccessRecord):
            cache_key = (record.method, record.path)
            cached = label_cache.get(cache_key)
            if cached is None:
                route = route_label(record.method, record.path)
                name = (record.method.upper(), route)
                key = key_index.get(name)
                if key is None:
                    key = key_index[name] = len(key_names)
                    key_names.append(name)
                health = route in _HEALTH_ROUTES or record.path in _HEALTH_ROUTES
                if len(label_cache) >= _MAX_LABEL_CACHE:
                    label_cache.clear()
                cached = label_cache[cache_key] = (key, health)
            else:
                key, health = cached
            ends.append(record.at)
            durations.append(record.duration_ms)
            keys.append(key)
            is_health.append(1 if health else 0)
        else:
            control_key_tuple = (record.kind, record.page, record.control)
            control_key = control_index.get(control_key_tuple)
            if control_key is None:
                control_key = control_index[control_key_tuple] = len(control_names)
                control_names.append(control_key_tuple)
            interaction_ats.append(record.at)
            interaction_durations.append(record.duration_ms)
            interaction_acks.append(record.ack_ms)
            interaction_controls.append(control_key)
            interaction_slowest.append(record.slowest)

    excl_health_durations = array("d", (duration for duration, health in zip(durations, is_health) if not health))
    routes, routes_omitted = _summarize_routes(range(len(durations)), durations, keys, key_names, budget_ms=budget_ms, limit=_MAX_ROUTES)
    interactions = _summarize_interactions(
        range(len(interaction_durations)),
        interaction_durations,
        interaction_acks,
        interaction_controls,
        control_names,
        interaction_slowest,
        budget_ms=budget_ms,
        limit=_MAX_CONTROLS,
    )

    recent_anchor = float(now) if now is not None else last
    recent_cutoff = None if recent_anchor is None else recent_anchor - _DAY_SECONDS
    recent_access = [i for i, at in enumerate(ends) if recent_cutoff is not None and at >= recent_cutoff]
    recent_interactions = [i for i, at in enumerate(interaction_ats) if recent_cutoff is not None and at >= recent_cutoff]
    recent_24h = _summarize_window(
        recent_access,
        recent_interactions,
        ends=ends,
        durations=durations,
        keys=keys,
        key_names=key_names,
        is_health=is_health,
        interaction_ats=interaction_ats,
        interaction_durations=interaction_durations,
        interaction_acks=interaction_acks,
        interaction_controls=interaction_controls,
        control_names=control_names,
        interaction_slowest=interaction_slowest,
        budget_ms=budget_ms,
        cutoff=recent_cutoff,
    )

    result: dict[str, Any] = {
        "budget_ms": float(budget_ms),
        "period": {"from": None if first is None else utc_text(first), "to": None if last is None else utc_text(last), "access_lines": len(durations), "interaction_lines": len(interaction_durations)},
        "requests": _requests_summary(durations, budget_ms),
        "requests_excl_health": _requests_summary(excl_health_durations, budget_ms),
        "by_day": _summarize_by_day(
            ends=ends,
            durations=durations,
            is_health=is_health,
            interaction_ats=interaction_ats,
            interaction_durations=interaction_durations,
            interaction_acks=interaction_acks,
            budget_ms=budget_ms,
        ),
        "recent_24h": recent_24h,
        "routes": routes,
        "routes_omitted": routes_omitted,
        "bursts": _summarize_bursts(ends, durations, keys, key_names),
        "interactions": interactions,
    }
    if since_restart_at is not None:
        restart_cutoff = float(since_restart_at)
        restart_access = [i for i, at in enumerate(ends) if at >= restart_cutoff]
        restart_interactions = [i for i, at in enumerate(interaction_ats) if at >= restart_cutoff]
        since_restart = _summarize_window(
            restart_access,
            restart_interactions,
            ends=ends,
            durations=durations,
            keys=keys,
            key_names=key_names,
            is_health=is_health,
            interaction_ats=interaction_ats,
            interaction_durations=interaction_durations,
            interaction_acks=interaction_acks,
            interaction_controls=interaction_controls,
            control_names=control_names,
            interaction_slowest=interaction_slowest,
            budget_ms=budget_ms,
            cutoff=restart_cutoff,
        )
        result["since_restart"] = {"started_at": utc_text(restart_cutoff), **since_restart}
    return result


def latest_api_start_at(log_dir: Path | None) -> float | None:
    """The timestamp of the latest ``start`` event in ``claire/host-api.log`` (or its newest dated file), else ``None``."""
    directory = claire_log_dir(log_dir)
    if directory is None or not directory.is_dir():
        return None
    candidates: list[Path] = []
    current = directory / _HOST_API_LOG_NAME
    if current.is_file():
        candidates.append(current)
    for dated in dated_log_files(directory, _HOST_API_LOG_NAME):
        if not dated.name.endswith(".gz"):
            candidates.append(dated)
    for path in candidates:
        latest: float | None = None
        try:
            with open(path, encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    try:
                        record = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(record, dict) or record.get("event") != "start":
                        continue
                    service = record.get("service")
                    if service is not None and service != "api":
                        continue
                    at = record.get("at")
                    if isinstance(at, (int, float)) and not isinstance(at, bool):
                        value = float(at)
                        if latest is None or value > latest:
                            latest = value
        except OSError:
            continue
        if latest is not None:
            return latest
    return None


def _read_records(paths: list[Path], cutoff_timestamp: float, unreadable: list[str]) -> Iterator[AccessRecord | InteractionRecord]:
    """The records of the files at or after ``cutoff_timestamp``, one line at a time. The name of a file that cannot be read goes to ``unreadable``."""
    for path in paths:
        try:
            with open(path, encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    record: AccessRecord | InteractionRecord | None = parse_access_line(line)
                    if record is None:
                        record = parse_interaction_line(line)
                    if record is not None and record.at >= cutoff_timestamp:
                        yield record
        except OSError:
            unreadable.append(path.name)


def collect_request_latency(
    log_dir: Path | None,
    *,
    cutoff_timestamp: float,
    budget_ms: float,
    now: float | None = None,
    since_restart_at: float | None = None,
) -> dict[str, Any]:
    """The summary of the API log files of ``log_dir`` for the records at or after ``cutoff_timestamp`` (Unix seconds).

    The function reads ``claire/api.log`` and each dated file ``api.log.<YYYY-MM-DD>`` whose day is not before the UTC day of the cutoff. It does not read a ``.gz`` file. It guesses no path: without a log directory the result is ``{"state": "absent", "reason": "log_dir_not_set"}``, and when the ``claire`` subdirectory has no ``api.log`` file and no dated ``api.log`` file the result is ``{"state": "absent", "reason": "no_api_log_file"}``. Each other result has ``"state": "present"``, the keys of ``summarize``, and ``files`` (the names of the files that were read, of the ``.gz`` files of the period that were not read, and of the files that could not be read).
    """
    directory = claire_log_dir(log_dir)
    if directory is None:
        return {"state": "absent", "reason": "log_dir_not_set"}
    current = directory / API_LOG_NAME
    dated = dated_log_files(directory, API_LOG_NAME)
    if not current.is_file() and not dated:
        return {"state": "absent", "reason": "no_api_log_file"}
    cutoff_day = datetime.fromtimestamp(float(cutoff_timestamp), tz=timezone.utc).date()
    paths: list[Path] = []
    compressed: list[str] = []
    for path in reversed(dated):
        day = dated_log_date(path)
        if day is None or day < cutoff_day:
            continue
        if path.name.endswith(".gz"):
            compressed.append(path.name)
        else:
            paths.append(path)
    if current.is_file():
        paths.append(current)
    unreadable: list[str] = []
    summary = summarize(
        _read_records(paths, float(cutoff_timestamp), unreadable),
        budget_ms=budget_ms,
        now=now,
        since_restart_at=since_restart_at,
    )
    summary["period"]["cutoff"] = utc_text(cutoff_timestamp)
    if "since_restart" in summary and since_restart_at is not None:
        summary["since_restart"]["truncated_by_cutoff"] = float(since_restart_at) < float(cutoff_timestamp)
    files = {"read": [path.name for path in paths if path.name not in unreadable], "compressed_not_read": compressed, "unreadable": unreadable}
    return {"state": "present", **summary, "files": files}
