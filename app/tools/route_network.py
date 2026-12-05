"""query_route_network: nonstop destinations, hub airports and one-stop connections from the
Cosmos DB Gremlin graph `route_network` (see cosmos/graph-model.md).

The graph has one `route` edge per airport pair and year, airport → airport, with flights,
on_time_rate, avg_arr_delay_min and the first and last flight date it covers (the "period"
every answer reports, e.g. January 2024). With only 30 airports that is under 900 edges, so the tool
reads a year's edges once (cached for a few minutes) and answers in Python. Connections are
historical network paths, not bookable itineraries.

The edges add up every loaded month. For a question about other dates (January, or January
5-10) the graph still decides which airports connect, and each route's flights, on-time rate
and delay are recounted for those dates: from the monthly Cosmos route documents for whole
months, from the flight rows in Azure SQL for any other range. Routes with no flights in the
range are left out.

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

from app.names import AIRPORTS, airline_name, resolve_airports
from app.tools import flight_stats
from app.tools.period import Period, coverage_note, parse_period
from app.tools.stats import Sums

DEFAULT_YEAR = 2024
KINDS = ("nonstop", "hubs", "connections")
MAX_TOP_N = 30
CACHE_SECONDS = 600
MIN_LEG_FLIGHTS = 5  # a one-stop leg needs this many flights, and at least one a day on average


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
    start: int | str | None = None,
    end: int | str | None = None,
    *,
    edges: list[Edge] | None = None,
    container=None,
    fetch=None,
    airlines: Callable[..., dict] | None = None,
) -> dict:
    """kind = "nonstop" (needs origin), "hubs", or "connections" (needs origin and dest).

    Cities with several airports (New York) count all of them. start/end (optional): dates
    (2024-01-05) or months (202401); without them every loaded month counts.

    Nonstop and direct rows and connection legs also get the airlines that flew them and
    flights_per_day, from Azure SQL (airlines: flight_stats.route_airlines or a fake; by default
    only when the graph is read live, so tests that pass edges need no database)."""
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}, got {kind!r}")
    if not isinstance(top_n, int) or not 1 <= top_n <= MAX_TOP_N:
        raise ValueError(f"top_n must be an integer from 1 to {MAX_TOP_N}, got {top_n!r}")
    asked = parse_period(start, end) if start not in (None, "") else None
    if edges is None:
        edges = load_edges()
        airlines = airlines or flight_stats.route_airlines
    dates = asked or _edges_period(edges)
    extra: dict = {}
    if asked is None:
        covered = period(edges)
    else:
        edges, note = edges_for(asked, edges, container=container, fetch=fetch)
        covered = asked.label
        if note and edges:
            extra["data_note"] = note
    result = _answer(kind, origin, dest, top_n, edges, covered)
    if airlines is not None and dates is not None and kind != "hubs":
        add_airlines(result, dates, airlines, fetch)
    return result | extra


def add_airlines(result: dict, dates: Period, airlines: Callable[..., dict], fetch) -> None:
    """Airline names (busiest first) and flights_per_day on every route row of the result.
    If the database cannot be read, the answer goes on without them and says so."""
    rows = [*result.get("destinations", []), *result.get("direct", [])]
    rows += [leg for path in result.get("one_stop", []) for leg in path["legs"]]
    legs = [r for row in rows for r in row.get("from", [row])]
    if not legs:
        return
    try:
        found = airlines(dates, sorted({r["origin"] for r in legs}),
                         sorted({r["dest"] for r in legs}), fetch=fetch)  # fmt: skip
    except Exception as e:  # SQL paused or unreachable: the network answer still stands
        result["airlines_note"] = f"airlines not available right now ({type(e).__name__})"
        return
    days = found["days"]
    for row in rows:
        codes: dict[str, int] = {}
        for leg in row.get("from", [row]):
            flown = found["airlines"].get((leg["origin"], leg["dest"]), [])
            leg["airlines"] = [airline_name(code) for code, _ in flown]
            for code, flights in flown:
                codes[code] = codes.get(code, 0) + flights
            if days:
                leg["flights_per_day"] = round(leg["flights"] / days, 1)
        if "from" in row:
            row["airlines"] = [airline_name(c) for c in sorted(codes, key=lambda c: -codes[c])]
            if days:
                row["flights_per_day"] = round(row["flights"] / days, 1)


def _edges_period(edges: list[Edge]) -> Period | None:
    """The dates the edges cover, for the airline lookup when no dates were asked."""
    firsts = [e.first_date for e in edges if e.first_date]
    lasts = [e.last_date for e in edges if e.last_date]
    if not firsts or not lasts:
        return None
    return Period(_as_date(min(firsts)), _as_date(max(lasts)))


def _answer(kind, origin, dest, top_n, edges: list[Edge], covered: str) -> dict:
    if kind == "hubs":
        return {"kind": kind, "period": covered, "hubs": hubs(edges)[:top_n]}
    if not origin:
        raise ValueError(f"kind={kind!r} needs an origin airport or city")
    origins = resolve_airports(origin)
    least = min_leg_flights(edges)
    if kind == "nonstop":
        found = _flag_rare(nonstop(origins, edges), least)
        return {"kind": kind, "period": covered, "origin_airports": origins,
                "destinations_total": len(found), "destinations": found[:top_n],
                "few_flights_below": least}  # fmt: skip
    if not dest:
        raise ValueError("kind='connections' needs a dest airport or city")
    dests = resolve_airports(dest)
    direct, one_stop = connections(origins, dests, edges)
    direct = _flag_rare(direct, least)
    ranked = [p for p in one_stop if min(leg["flights"] for leg in p["legs"]) >= least]
    return {"kind": kind, "period": covered, "origin_airports": origins,
            "dest_airports": dests, "direct": direct, "one_stop_total": len(ranked),
            "one_stop": ranked[:top_n], "min_leg_flights": least,
            "one_stop_left_out": len(one_stop) - len(ranked),
            "note": "historical network paths, not bookable itineraries; one-stop paths with "
                    f"a leg of fewer than {least} flights are left out as too rare; a direct "
                    "route marked few_flights is flown less than once a day"}  # fmt: skip


def edges_for(
    asked: Period, edges: list[Edge], *, container=None, fetch=None
) -> tuple[list[Edge], str | None]:
    """The graph's routes with flights, on-time rate and delay recounted for the dates asked;
    routes without flights then are dropped. Also a note when the data covers fewer dates."""
    if asked.whole_months:
        stats, dates = _month_stats(asked, container)
    else:
        found = flight_stats.pair_stats(asked, fetch=fetch)
        stats, dates = found["pairs"], found["dates"]
    recounted = []
    for e in edges:
        pair = stats.get((e.origin, e.dest))
        if not pair or not pair["flights"]:
            continue
        sums = Sums()
        sums.add(pair)
        s = sums.stats()
        recounted.append(Edge(e.origin, e.dest, s["flights"], s["on_time_rate"],
                              s["avg_arr_delay_min"], *dates))  # fmt: skip
    return recounted, coverage_note(asked, *dates)


def _month_stats(asked: Period, container) -> tuple[dict, tuple[int | None, int | None]]:
    """Route totals added up over whole months from the Cosmos route documents."""
    if container is None:
        from app.asrs.store import route_container

        container = route_container()
    query = ("SELECT c.origin, c.dest, c.month_key, c.totals FROM c "
             "WHERE c.month_key >= @start AND c.month_key <= @end")  # fmt: skip
    parameters = [{"name": "@start", "value": asked.start_month},
                  {"name": "@end", "value": asked.end_month}]  # fmt: skip
    sums: dict[tuple[str, str], Sums] = {}
    months: set[int] = set()
    for doc in container.query_items(
        query, parameters=parameters, enable_cross_partition_query=True
    ):
        months.add(doc["month_key"])
        sums.setdefault((doc["origin"], doc["dest"]), Sums()).add(doc.get("totals") or {})
    stats = {pair: _as_stats(s) for pair, s in sums.items()}
    if not months:
        return stats, (None, None)
    counted = parse_period(min(months), max(months))
    return stats, (counted.start_key, counted.end_key)


def _as_stats(s: Sums) -> dict:
    """Sums back to stats fields with unrounded rates, so they can be added again exactly."""
    return {
        "flights": s.flights,
        "cancelled": s.cancelled,
        "completed_flights": s.completed,
        "on_time_rate": s.on_time / s.on_time_weight if s.on_time_weight else None,
        "avg_arr_delay_min": s.delay_minutes / s.delay_weight if s.delay_weight else None,
    }


def nonstop(origins: list[str], edges: list[Edge]) -> list[dict]:
    """Nonstop destinations from any of the origin airports, one row per destination, busiest
    first. From a city with several airports (New York) a destination served from two of them
    is still one destination: its row has the total flights and, under "from", each airport's
    route with its own on-time rate (rates of different routes are not averaged here)."""
    legs: dict[str, list[Edge]] = {}
    for e in edges:
        if e.origin in origins and e.dest not in origins:
            legs.setdefault(e.dest, []).append(e)
    rows = []
    for dest, found in legs.items():
        if len(origins) == 1:
            rows.append(_leg(found[0]))
            continue
        found.sort(key=lambda e: -e.flights)
        rows.append({"dest": dest, "dest_name": _name(dest),
                     "flights": sum(e.flights for e in found),
                     "from": [_leg(e) for e in found]})  # fmt: skip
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
                              "summary": _summary(first, second, both),
                              "legs": [_leg(first), _leg(second)]})  # fmt: skip
    paths.sort(
        key=lambda p: (
            -(p["both_legs_on_time"] or 0),
            -min(leg["flights"] for leg in p["legs"]),
        )
    )
    return sorted(direct, key=lambda r: -r["flights"]), paths


def _flag_rare(rows: list[dict], least: int) -> list[dict]:
    """few_flights: true on a route flown less than once a day on average (MDW→SFO, 3 flights
    in two months): its on-time rate says little, and the answer must say so."""
    for row in rows:
        if row["flights"] < least:
            row["few_flights"] = True
    return rows


def min_leg_flights(edges: list[Edge]) -> int:
    """Flights a one-stop leg needs to be ranked: one a day over the dates the edges cover,
    at least MIN_LEG_FLIGHTS. A leg flown once in January says nothing about its on-time rate."""
    firsts = [e.first_date for e in edges if e.first_date]
    lasts = [e.last_date for e in edges if e.last_date]
    if not firsts or not lasts:
        return MIN_LEG_FLIGHTS
    days = (_as_date(max(lasts)) - _as_date(min(firsts))).days + 1
    return max(MIN_LEG_FLIGHTS, days)


def _summary(first: Edge, second: Edge, both: float | None) -> str:
    """Each leg's on-time rate written out, so an answer quotes the right rate for each leg:
    "SEA→DEN 90.00% on time (400 flights); DEN→MIA 85.00% on time (150 flights);
    both legs 76.50%"."""
    legs = [f"{e.origin}→{e.dest} {_pct(e.on_time_rate)} on time ({e.flights} flights)"
            for e in (first, second)]  # fmt: skip
    return "; ".join([*legs, f"both legs {_pct(both)}"])


def _pct(rate: float | None) -> str:
    return "unknown" if rate is None else f"{rate * 100:.2f}%"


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
