"""query_route_network: nonstop destinations, hub airports and one-stop connections from the
Cosmos DB Gremlin graph `route_network` (see cosmos/graph-model.md).

The graph has one `route` edge per airport pair and year, airport → airport, with flights,
on_time_rate, avg_arr_delay_min and the first and last flight date it covers (the "period"
every answer reports, e.g. January 2024). With only 30 airports that is under 900 edges, so the tool
reads a year's edges once (cached for a few minutes) and answers in Python. Connections are
historical network paths, not bookable itineraries.

Same idea as find_alternative_routes in cosmos/graph_queries.py, but it uses the settings the
Function App and Bicep define (COSMOS_GREMLIN_*), takes a client so tests can pass a fake, and
reads raw edges so a missing property does not fail the whole query.

Gremlin on Cosmos DB has no Entra ID sign-in, so it needs the account key
(COSMOS_GREMLIN_KEY; in Azure a Key Vault reference). Without the settings, or with an empty
graph, the agent leaves this tool out and says the feature is not available yet.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

from app.names import AIRPORTS, resolve_airports

DEFAULT_YEAR = 2024
KINDS = ("nonstop", "hubs", "connections")
MAX_TOP_N = 30
CACHE_SECONDS = 600


@dataclass(frozen=True)
class Edge:
    origin: str
    dest: str
    flights: int
    on_time_rate: float | None
    avg_arr_delay_min: float | None
    first_date: int | None = None  # yyyymmdd date keys of the first and last flight counted
    last_date: int | None = None


# ── connection ──────────────────────────────────────────────────────────────────────────


def gremlin_settings() -> dict | None:
    """Endpoint, database, graph and key, or None when the graph is not configured.

    Reads COSMOS_GREMLIN_* (Function App / Bicep names); also accepts the GREMLIN_HOST /
    GREMLIN_KEY names used in cosmos/graph_queries.py."""
    from app.settings import load_dotenv

    load_dotenv()
    endpoint = os.getenv("COSMOS_GREMLIN_ENDPOINT")
    if not endpoint and os.getenv("GREMLIN_HOST"):
        endpoint = f"wss://{os.environ['GREMLIN_HOST']}:443/"
    key = os.getenv("COSMOS_GREMLIN_KEY") or os.getenv("GREMLIN_KEY")
    if not endpoint or not key:
        return None
    return {
        "endpoint": endpoint,
        "database": os.getenv("COSMOS_GREMLIN_DATABASE") or os.getenv("GREMLIN_DATABASE")
        or "flightinsight",
        "graph": os.getenv("COSMOS_GREMLIN_GRAPH") or os.getenv("GREMLIN_GRAPH")
        or "route_network",
        "key": key,
    }  # fmt: skip


def open_client(settings: dict):
    from gremlin_python.driver import client, serializer

    return client.Client(
        settings["endpoint"],
        "g",
        username=f"/dbs/{settings['database']}/colls/{settings['graph']}",
        password=settings["key"],
        message_serializer=serializer.GraphSONSerializersV2d0(),
    )


def fetch_edges(client, year: int) -> list[Edge]:
    """All route edges of a year. Cosmos returns GraphSON edges: outV, inV, properties."""
    rows = (
        client.submit(
            "g.E().hasLabel('route').has('year', edge_year)", bindings={"edge_year": year}
        )
        .all()
        .result()
    )
    edges = []
    for row in rows:
        props = row.get("properties") or {}
        edges.append(
            Edge(
                origin=str(row["outV"]).upper(),
                dest=str(row["inV"]).upper(),
                flights=int(props.get("flights") or 0),
                on_time_rate=_number(props.get("on_time_rate")),
                avg_arr_delay_min=_number(props.get("avg_arr_delay_min")),
                first_date=_date_key(props.get("first_date_key")),
                last_date=_date_key(props.get("last_date_key")),
            )
        )
    return edges


_cache: dict[int, tuple[float, list[Edge]]] = {}


def load_edges(
    year: int = DEFAULT_YEAR, *, settings: dict | None = None, opener=open_client
) -> list[Edge]:
    """Route edges of a year, cached for CACHE_SECONDS. Raises RuntimeError if not configured."""
    cached = _cache.get(year)
    if cached and time.monotonic() - cached[0] < CACHE_SECONDS:
        return cached[1]
    settings = settings or gremlin_settings()
    if settings is None:
        raise RuntimeError("The route network graph is not configured (COSMOS_GREMLIN_*).")
    client = opener(settings)
    try:
        edges = fetch_edges(client, year)
    finally:
        client.close()
    _cache[year] = (time.monotonic(), edges)
    return edges


def network_status(loader: Callable[[], list[Edge]] | None = None) -> str:
    """For the prompt and the UI: "ready (N routes, January 2024)", or why the tool is off."""
    if loader is None:
        if gremlin_settings() is None:
            return "not configured"
        loader = load_edges
    try:
        edges = loader()
    except Exception as exc:  # unreachable graph: the agent still starts
        return f"unavailable ({type(exc).__name__})"
    if not edges:
        return "not loaded yet (the graph has no route edges)"
    return f"ready ({len(edges)} routes, {period(edges)})"


# ── questions ───────────────────────────────────────────────────────────────────────────


def query_route_network(
    kind: str,
    origin: str | None = None,
    dest: str | None = None,
    top_n: int = 10,
    *,
    edges: list[Edge] | None = None,
) -> dict:
    """kind = "nonstop" (needs origin), "hubs", or "connections" (needs origin and dest).

    Cities with several airports (New York) count all of them."""
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}, got {kind!r}")
    if not isinstance(top_n, int) or not 1 <= top_n <= MAX_TOP_N:
        raise ValueError(f"top_n must be an integer from 1 to {MAX_TOP_N}, got {top_n!r}")
    if edges is None:
        edges = load_edges()
    if kind == "hubs":
        return {"kind": kind, "period": period(edges), "hubs": hubs(edges)[:top_n]}
    if not origin:
        raise ValueError(f"kind={kind!r} needs an origin airport or city")
    origins = resolve_airports(origin)
    if kind == "nonstop":
        found = nonstop(origins, edges)
        return {"kind": kind, "period": period(edges), "origin_airports": origins,
                "destinations_total": len(found), "destinations": found[:top_n]}  # fmt: skip
    if not dest:
        raise ValueError("kind='connections' needs a dest airport or city")
    dests = resolve_airports(dest)
    direct, one_stop = connections(origins, dests, edges)
    return {"kind": kind, "period": period(edges), "origin_airports": origins,
            "dest_airports": dests, "direct": direct, "one_stop_total": len(one_stop),
            "one_stop": one_stop[:top_n],
            "note": "historical network paths, not bookable itineraries"}  # fmt: skip


def nonstop(origins: list[str], edges: list[Edge]) -> list[dict]:
    """Nonstop destinations from any of the origin airports, busiest first."""
    rows = [_leg(e) for e in edges if e.origin in origins and e.dest not in origins]
    return sorted(rows, key=lambda r: -r["flights"])


def hubs(edges: list[Edge]) -> list[dict]:
    """Airports by number of nonstop destinations, then departures."""
    by_airport: dict[str, dict] = {}
    for e in edges:
        hub = by_airport.setdefault(e.origin, {"destinations": set(), "departures": 0})
        hub["destinations"].add(e.dest)
        hub["departures"] += e.flights
    rows = [
        {"code": code, "name": _name(code), "nonstop_destinations": len(h["destinations"]),
         "departures": h["departures"]}
        for code, h in by_airport.items()
    ]  # fmt: skip
    return sorted(rows, key=lambda r: (-r["nonstop_destinations"], -r["departures"]))


def connections(origins: list[str], dests: list[str], edges: list[Edge]) -> tuple[list, list]:
    """(direct routes, one-stop paths). One-stop paths are sorted by the chance both legs
    are on time (on-time rates multiplied), then by the smaller leg's flights."""
    out: dict[str, list[Edge]] = {}
    for e in edges:
        out.setdefault(e.origin, []).append(e)
    direct = [_leg(e) for o in origins for e in out.get(o, []) if e.dest in dests]
    paths = []
    for o in origins:
        for first in out.get(o, []):
            via = first.dest
            if via in origins or via in dests:
                continue
            for second in out.get(via, []):
                if second.dest not in dests:
                    continue
                both = (
                    round(first.on_time_rate * second.on_time_rate, 4)
                    if first.on_time_rate is not None and second.on_time_rate is not None
                    else None
                )
                paths.append({"path": [o, via, second.dest], "via": _name(via),
                              "both_legs_on_time": both,
                              "legs": [_leg(first), _leg(second)]})  # fmt: skip
    paths.sort(
        key=lambda p: (
            -(p["both_legs_on_time"] or 0),
            -min(leg["flights"] for leg in p["legs"]),
        )
    )
    return sorted(direct, key=lambda r: -r["flights"]), paths


def period(edges: list[Edge]) -> str:
    """The dates the edges cover: "January 2024", "January–February 2024", or the graph year
    when the edges have no dates."""
    firsts = [e.first_date for e in edges if e.first_date]
    lasts = [e.last_date for e in edges if e.last_date]
    if not firsts or not lasts:
        return str(DEFAULT_YEAR)
    start, end = _as_date(min(firsts)), _as_date(max(lasts))
    if (start.year, start.month) == (end.year, end.month):
        return start.strftime("%B %Y")
    if start.year == end.year:
        return f"{start:%B}–{end:%B %Y}"
    return f"{start:%B %Y}–{end:%B %Y}"


def _as_date(key: int) -> date:
    return date(key // 10000, key // 100 % 100, key % 100)


def _date_key(value) -> int | None:
    number = _number(value)
    return int(number) if number else None


def _leg(e: Edge) -> dict:
    return {"origin": e.origin, "dest": e.dest, "dest_name": _name(e.dest), "flights": e.flights,
            "on_time_rate": e.on_time_rate, "avg_arr_delay_min": e.avg_arr_delay_min}  # fmt: skip


def _name(code: str) -> str:
    city, airport = AIRPORTS.get(code, (code, code))
    return f"{airport}, {city}"


def _number(value) -> float | None:
    if isinstance(value, list):  # vertex-style property lists, just in case
        value = value[0].get("value") if value and isinstance(value[0], dict) else None
    try:
        return None if value is None else round(float(value), 4)
    except (TypeError, ValueError):
        return None
