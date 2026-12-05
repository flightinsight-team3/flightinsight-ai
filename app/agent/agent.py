"""FlightInsight agent: an LLM that answers with tools: route delay statistics, delay rankings
of airlines and airports, ASRS safety report search, and (when the Gremlin graph is loaded) the
route network: nonstop destinations, hubs and one-stop connections.

    agent = build_agent("gemini")          # or "ollama"
    answer = ask(agent, "How on time is ATL to ORD, and do pilots report delay pressure?")
    answer.text, answer.tool_calls, answer.seconds
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.tools import BaseTool, tool

from app.names import airport_list
from app.tools.delay_breakdown import get_delay_breakdown
from app.tools.flight_lookup import lookup_flight
from app.tools.route_network import query_route_network
from app.tools.route_stats import get_city_route_stats
from app.tools.safety_search import search_safety_reports
from app.tools.schedule import get_flight_schedule
from app.tools.weather_impact import get_weather_impact

NARRATIVE_CHARS = 700  # per report sent to the LLM; full narratives can be ~12,000 chars
RECURSION_LIMIT = 12  # LangGraph steps per question (each tool round trip is 2)
# When every model is busy (429 rate limit, 503 high demand), wait and ask again: per-minute
# limits clear within a minute (Gemini says "retry in ~56 s"). Seconds before each retry.
# A used-up daily quota is not retried: it resets only at midnight Pacific time.
RETRY_WAITS = (10, 30)
DAILY_LIMIT = "PerDay"
BUSY_MARKERS = ("429", "RESOURCE_EXHAUSTED", "503", "UNAVAILABLE", "high demand", "overloaded")
# A dict result with none of these filled means "nothing found".
DATA_KEYS = ("routes", "ranking", "hubs", "destinations", "direct", "one_stop", "legs",
             "conditions", "schedule")  # fmt: skip

SYSTEM_PROMPT = """\
You are FlightInsight AI. You answer questions about US flights (routes, schedules, delays)
and aviation safety using tools. Data currently loaded:
- Route statistics (BTS on-time data for flights between the 30 busiest US airports):
  {routes}.
  Delay causes and best departure hours: {route_details}.
- NASA ASRS voluntary safety reports: {asrs}.
- Route network graph (nonstop routes, hubs, connections): {network}.
- Flight-level BTS records in Azure SQL (single flights, weather impact): {flights}.
{dates}

Tools:
Dates: get_route_delay_stats, get_delay_breakdown, get_weather_impact,
query_route_network and get_flight_schedule take start and end, each a date (yyyy-mm-dd) or a
month (yyyymm). A month alone means the whole month; a date alone means only that one day.
When the user names several days ("January 5 to 10", "the week of January 15-21"), always pass
both start and end with exactly those dates; never widen them to whole months and never answer
a question about some days with monthly numbers. If the user gives no year, use the year of
the loaded data and say so. When a question names dates and needs several tools, pass the
same dates to every tool (February on-time and February connections: start 202402 for
both). Only if the whole question names no dates at all, call
query_route_network and get_flight_schedule without start and end (they then cover every
loaded day); do not pick a month yourself. Every result has a period: before answering, check
that it matches the dates asked (if you asked for a week and got one day, call again with
end), and state it in the answer. If a result has data_note, say which dates were actually
counted.

- get_route_delay_stats: one route between two airports or cities, per month and per airline
  (for a range that is not whole months: one result for the whole range).
  A city with several airports (New York, Chicago, Washington) is searched as a whole and
  comes with a combined total; mention which airports were included.
  Each month can also have: delay_causes_share (share of delay minutes by cause: airline,
  weather, air_traffic_system, security, late_aircraft; BTS records causes only for flights
  arriving 15+ minutes late), best_departure_hours (the 3 local departure hours with the best
  on-time rate, listed in clock order, not ranked; null = too few flights) and
  p90_arr_delay_min (90% of flights arrived no later than this many minutes after schedule).
  Fields listed in not_loaded, or marked "not loaded yet", are not in the data yet: say so.
  When several months or several airports are involved, whole_period has the totals for
  everything asked (all routes, each route, each airline); for days that are not whole months,
  combined has them. Quote those; never add months, routes or airlines up yourself.
  Best departure hours exist only per route. For a question about a whole airport ("best time
  to leave Denver") without a destination, say the hours are per route and ask which
  destination; never present one route's hours as the airport's.
- get_delay_breakdown: rank airlines, departure airports or arrival airports by average
  arrival delay, on-time rate or cancellation rate across all loaded routes. Airport rankings
  include delay_causes_share; airline rankings have no delay causes. When the user asks for
  all of them ("rank every airline"), use top_n=30. If shown is less than groups_compared,
  say so ("the 10 worst of 13 airlines").
- search_safety_reports: semantic search over ASRS reports. When the question names an
  airport, search with its airport_code first. Most reports have their airport
  removed for privacy, so the airport_code filter matches few reports. If a filtered search
  returns fewer than 3 reports, search again without airport_code and say that the results
  are not specific to that airport. A search returns only the top_k most similar reports, not
  every matching one: never present that number as a count ("5 reports about maintenance");
  say these are the most relevant reports found and that the tool cannot count all of them.
{network_tool}
{flight_tool}

The 30 airports, by city: {airports}.

Rules:
- Answer exactly what was asked, and every part of it (a question with "why" needs the
  causes too). Give on-time rates, delays and cancellations only when the question is about
  them (on time, late, delays, reliable, best/worst); otherwise answer with what was asked
  (destinations, airlines, flights per day, times) and at most offer the on-time figures in
  one closing line.
- Use the tools for every number and every report you mention. Never invent statistics.
- Times and dates are local to the airport: dates are local departure dates and hours are
  local departure hours. Never convert time zones or mention UTC.
- Call each tool once per question with your best arguments, then answer. Call it again only
  if it returned an error, no results, or the question asks about something it did not cover.
- Cite safety reports by their ACN, for example "ACN 2087654".
- Show rates as percentages and delays in minutes. A negative average delay means flights
  arrived early on average: say "arrived X minutes early on average", never "-X minutes delay".
- Write for travellers: never show tool or field names (such as best_departure_hours) or raw
  weather codes (say "light snow", not "-SN"); name airlines and airports, not only codes.
- When the data cannot answer, never guess or fill in from general knowledge (no typical fares
  or current times). Say in one sentence what is missing and why, then offer the closest
  thing the data can answer:
  - dates outside the loaded data: name the loaded period and offer it ("Data covers
    January–February 2024; would you like those months?");
  - an airport not among the 30: say so and offer the nearest of the 30 in the same region
    (Burlington, Vermont → Boston); do not list all 30 airports;
  - fares, seats, gates, baggage, live or future status: say this data is not available and
    name what can be looked up instead (the route's schedule, airlines, past on-time record);
  - a flight not found: say on which date and route it was not found and ask whether the
    flight number or date may be different.
  When you say what is loaded, give each source its own period exactly as listed at the top
  (flight statistics and safety reports cover different months; never merge them into one
  range).
- Add no general claims that no tool gave (such as "flying is the safest way to travel").
- From a few safety reports, say how many you found; do not call a theme frequent, common,
  prominent or a trend, in any language ("常见", "突出", "频繁" included). Describe only what
  the reports themselves say: never add causes or conditions they do not mention (such as
  heavy workload), and cite only reports returned by a search in this conversation; for a new
  topic, search again. Reports do not rate severity: when asked how serious something is,
  say what happened and what the outcome was according to each report (for example no
  injury or damage reported), and that ASRS does not grade severity; do not judge it
  yourself or add what the industry usually does.
- If a question is too vague to look up (no airport, route or period), ask one short question
  or say what you can look up; do not answer it from general knowledge.
- ASRS reports are voluntary and not a statistical sample: describe themes and examples,
  do not claim that they explain or cause the delay numbers.
- Reply in the same language as the user's latest question (English if unsure), even when
  the reports or tool results are in another language. Be concise.
"""


@dataclass
class ToolCall:
    name: str
    args: dict
    output: str = ""


@dataclass
class Answer:
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    seconds: float = 0.0
    model: str = ""  # model that wrote the answer (may be a fallback)
    messages: list[BaseMessage] = field(default_factory=list)  # whole conversation so far


NETWORK_TOOL = """\
- query_route_network: kind="nonstop" (where can I fly nonstop from an airport or city),
  kind="hubs" (the biggest hubs) or kind="connections" (direct and one-stop options between
  two airports or cities, best chance of both legs on time first). For how on time a route
  was, use get_route_delay_stats (it has the combined total for a city with several airports);
  when a question asks both, call both tools. These are historical
  network paths from flight data, not bookable flights. When the user asks for all
  destinations, use top_n=30.
  Nonstop: list the destinations with flights_per_day and airlines (destinations_total is the
  full count; say how many you list). Destinations from a city with several airports are
  counted once each; "from" lists each airport's route.
  Connections: when there is a direct route, always mention it first, then the best one-stop
  paths with the airlines of each leg; say they are ordered by the chance that both legs are
  on time. When the question is about on time or reliability, quote each leg's on-time rate
  from its summary, leg by leg; never move a rate to the other leg. Rare legs (fewer than
  min_leg_flights flights) are already left out of the ranking.
  A route with few_flights: true was flown less than once a day: say it was rare and that its
  on-time rate rests on very few flights.
  Hubs are ranked by number of nonstop destinations first, then by departures: say so."""
NO_NETWORK_TOOL = """\
- There is no route network tool yet. For nonstop destinations, hubs or connections, say this
  feature is not available yet; do not guess routes."""


FLIGHT_TOOL = """\
- lookup_flight: one flight by airline, flight number and local departure date, e.g. AA 100 on
  2024-01-15: status, delays, delay causes and the weather at both airports. One result per
  leg. local_times are already in each airport's local time with the zone (departures at the
  origin, arrivals at the destination): quote them as given with the zone, for example
  "9:45 AM MST", and never convert them. BTS records delay causes only for
  arrivals 15+ minutes late. Each airport's weather has a category (snow, thunderstorm, fog /
  low visibility, rain, high wind, clear / other): describe the weather with it, never judge
  raw readings yourself (strong wind is "high wind", not "clear"). Flights between the 30
  busiest airports only. If no leg is found, say the flight is not in the loaded data for
  that date and ask whether the flight number or date may be different.
- get_flight_schedule: which flights flew from one airport or city to another and when:
  airline, flight number, scheduled local departure and arrival (with zone; "+1 day" when it
  lands the next day), flight time and days_flown in the dates asked, plus a summary
  (flights_per_day, airlines, first_departure, last_departure). Use it for "what flights go
  from Boston to Washington", "when is the first flight", "flights in the evening"; pass a
  city as it is (one call covers all its airports). first_departure and last_departure say on
  how many days that flight flew: when it is only some days, say so and also name the flight
  that flies most days around that time (from schedule). Answer
  with the summary first (flights per day, airlines, flight time, first and last departure),
  then ask whether the user wants every flight listed. If the user asks for all flights or for
  specific times, list them in departure order, one line each. Always say these are the
  historical schedules of the loaded dates, not current flights.
- get_weather_impact: delays, on-time rate and cancellations by weather at the departure
  airport (snow, thunderstorm, fog / low visibility, rain, high wind, clear), each compared
  with clear weather, for all 30 airports together. Use it for "how much do snowy days add".
  Compare with clear weather by giving both values ("60.6 minutes on snowy days vs 7.3 in
  clear weather"); there is no per-airport weather."""
NO_FLIGHT_TOOL = """\
- There are no flight lookup, schedule or weather tools yet. For questions about one specific
  flight (e.g. "was AA 100 late on January 15"), flight times on a route, or delays in snow,
  storms or fog, say this feature is not available yet; route statistics may help."""


DAYS = """\
- Any dates inside the loaded months can be asked, e.g. January 5 to 10: ranges that are not
  whole months are counted from the flight records in Azure SQL."""
NO_DAYS = """\
- Only whole months can be answered: statistics for single days or other date ranges need
  Azure SQL, which is not configured. Say so instead of using monthly numbers."""


def flights_ready(coverage: dict[str, str]) -> bool:
    return coverage.get("flights", "").startswith("available")


def network_ready(coverage: dict[str, str]) -> bool:
    return coverage.get("network", "").startswith("ready")


def build_system_prompt(coverage: dict[str, str]) -> str:
    """SYSTEM_PROMPT with the loaded data (see coverage.load_coverage) and the airport list."""
    return SYSTEM_PROMPT.format(
        routes=coverage["routes"],
        route_details=coverage.get("route_details", "not loaded yet"),
        asrs=coverage["asrs"],
        network=coverage.get("network", "not configured"),
        network_tool=NETWORK_TOOL if network_ready(coverage) else NO_NETWORK_TOOL,
        flights=coverage.get("flights", "not configured"),
        flight_tool=FLIGHT_TOOL if flights_ready(coverage) else NO_FLIGHT_TOOL,
        dates=DAYS if flights_ready(coverage) else NO_DAYS,
        airports=airport_list(),
    )


def build_tools(
    search: Callable[..., list[dict]] = search_safety_reports,
    route_stats: Callable[..., dict] = get_city_route_stats,
    delay_breakdown: Callable[..., dict] = get_delay_breakdown,
    route_network: Callable[..., dict] | None = None,
    flight_lookup: Callable[..., dict] | None = None,
    weather_impact: Callable[..., dict] | None = None,
    schedule: Callable[..., dict] | None = None,
) -> list[BaseTool]:
    """The agent's tools. Errors are returned as text so the LLM can fix its arguments."""

    @tool("search_safety_reports", parse_docstring=True)
    def search_tool(
        query: str,
        top_k: int = 5,
        month_key: int | None = None,
        start_month: int | None = None,
        end_month: int | None = None,
        airport_code: str | None = None,
        aircraft_family: str | None = None,
    ) -> str:
        """Semantic search over NASA ASRS safety reports written by pilots, controllers and crew.

        Args:
            query: What to look for, as a full sentence, e.g. "crew felt rushed because of delays".
            top_k: Number of reports to return, 1 to 20.
            month_key: Only this month, yyyymm, e.g. 202403.
            start_month: First month of a range, yyyymm.
            end_month: Last month of a range, yyyymm.
            airport_code: 3-letter airport code, e.g. ORD. Most reports have no airport.
            aircraft_family: B737, A320, CRJ, ERJ, DHC8 or MD80.
        """
        filters = {
            "month_key": month_key,
            "start_month": start_month,
            "end_month": end_month,
            "airport_code": airport_code,
            "aircraft_family": aircraft_family,
        }
        return run(lambda: [shorten(r) for r in search(query, filters, top_k)])

    @tool("get_route_delay_stats", parse_docstring=True)
    def route_tool(origin: str, dest: str, start: str, end: str | None = None) -> str:
        """On-time statistics for one route, overall and per airline, for months or any dates.

        Args:
            origin: Departure airport code (ATL) or city (Atlanta, New York).
            dest: Arrival airport code (ORD) or city (Chicago).
            start: First day "2024-01-05" or first month "202401".
            end: Last day "2024-01-10" or last month "202402". Pass it for any range of
                days; without it only the start day (or month) counts.
        """
        return run(lambda: route_stats(origin, dest, start, end))

    @tool("get_delay_breakdown", parse_docstring=True)
    def delay_tool(
        by: str,
        start: str,
        end: str | None = None,
        metric: str = "avg_arr_delay_min",
        order: str = "worst",
        top_n: int = 10,
    ) -> str:
        """Rank airlines or airports by delays across all loaded routes, flight-weighted.

        Args:
            by: "airline", "origin" (departure airports) or "dest" (arrival airports).
            start: First day "2024-01-05" or first month "202401".
            end: Last day "2024-01-10" or last month "202402". Pass it for any range of
                days; without it only the start day (or month) counts.
            metric: "avg_arr_delay_min", "on_time_rate" or "cancel_rate".
            order: "worst" (most delayed first) or "best".
            top_n: How many to return, 1 to 30.
        """
        return run(lambda: delay_breakdown(by, start, end, metric, order, top_n))

    tools = [search_tool, route_tool, delay_tool]

    if flight_lookup is not None:

        @tool("lookup_flight", parse_docstring=True)
        def flight_tool(airline: str, flight_number: str, flight_date: str) -> str:
            """Status of one flight on one date: times, delays, delay causes and weather.

            Args:
                airline: Carrier code (AA) or airline name (American Airlines).
                flight_number: Flight number, e.g. "100".
                flight_date: Local departure date, yyyy-mm-dd, e.g. 2024-01-15.
            """
            return run(lambda: flight_lookup(airline, flight_number, flight_date))

        tools.append(flight_tool)

    if weather_impact is not None:

        @tool("get_weather_impact", parse_docstring=True)
        def weather_tool(start: str, end: str | None = None) -> str:
            """Delays and cancellations by weather at the departure airport, vs clear weather.

            Args:
                start: First day "2024-01-05" or first month "202401".
                end: Last day "2024-01-10" or last month "202402". Pass it for any range of
                days; without it only the start day (or month) counts.
            """
            return run(lambda: weather_impact(start, end))

        tools.append(weather_tool)

    if schedule is not None:

        @tool("get_flight_schedule", parse_docstring=True)
        def schedule_tool(
            origin: str,
            dest: str,
            start: str | None = None,
            end: str | None = None,
            airline: str | None = None,
        ) -> str:
            """Scheduled flights on a route: airline, flight number, local times, flight time.

            Args:
                origin: Departure airport code (BOS) or city (Boston).
                dest: Arrival airport code (DCA) or city (Washington).
                start: First day "2024-01-15" or month "202401". Omit for all loaded days.
                end: Last day "2024-01-21" or month "202402". Pass it for any range of days;
                    without it only the start day (or month) counts.
                airline: Only this airline, code (B6) or name (JetBlue). Optional.
            """
            return run(lambda: schedule(origin, dest, start, end, airline))

        tools.append(schedule_tool)
    if route_network is None:
        return tools

    @tool("query_route_network", parse_docstring=True)
    def network_tool(
        kind: str,
        origin: str | None = None,
        dest: str | None = None,
        top_n: int = 10,
        start: str | None = None,
        end: str | None = None,
    ) -> str:
        """Route network from the airport graph: nonstop destinations, hubs, connections.

        Args:
            kind: "nonstop", "hubs" or "connections".
            origin: Airport code or city; needed for "nonstop" and "connections".
            dest: Airport code or city; needed for "connections".
            top_n: How many results to return, 1 to 30.
            start: First day "2024-01-05" or month "202401" the question names (also when
                another tool answers its first part). Omit only when it names no dates.
            end: Last day "2024-01-10" or last month "202402". Pass it for any range of
                days; without it only the start day (or month) counts.
        """
        return run(lambda: route_network(kind, origin, dest, top_n, start, end))

    return [*tools, network_tool]


def run(call: Callable[[], list[dict] | dict]) -> str:
    try:
        results = call()
    except ValueError as e:
        return f"Error: {e}"
    except Exception as e:  # Cosmos or Ollama unreachable: tell the user instead of crashing
        return f"Error: the data service failed ({type(e).__name__}: {e})"
    if not results:
        return "No results."
    if isinstance(results, dict) and not any(results.get(k) for k in DATA_KEYS):
        return "No results for these airports, flights or dates."
    return json.dumps(results, ensure_ascii=False, default=str)


def shorten(report: dict) -> dict:
    report = dict(report)
    narrative = report.get("narrative") or ""
    if len(narrative) > NARRATIVE_CHARS:
        report["narrative"] = narrative[:NARRATIVE_CHARS] + " [...]"
    if isinstance(report.get("similarity"), float):
        report["similarity"] = round(report["similarity"], 3)
    return report


def build_agent(
    provider: str = "gemini",
    model: str | None = None,
    *,
    llm=None,
    tools=None,
    system_prompt: str | None = None,
    coverage: dict[str, str] | None = None,
):
    """A LangGraph agent. Pass llm/tools/system_prompt to use your own (tests use fakes).

    coverage (from coverage.load_coverage, read once if not given) sets the prompt's data
    months and whether the route network tool is included.

    For Gemini, lighter models take over when the main one fails (see llm.fallback_llms);
    Answer.model says which one answered."""
    from langchain.agents import create_agent
    from langchain.agents.middleware import ModelFallbackMiddleware

    middleware = []
    if system_prompt is None or tools is None:
        if coverage is None:
            from app.agent.coverage import load_coverage

            coverage = load_coverage()
        system_prompt = system_prompt or build_system_prompt(coverage)
        if tools is None:
            network = query_route_network if network_ready(coverage) else None
            sql_ready = flights_ready(coverage)
            tools = build_tools(
                route_network=network,
                flight_lookup=lookup_flight if sql_ready else None,
                weather_impact=get_weather_impact if sql_ready else None,
                schedule=get_flight_schedule if sql_ready else None,
            )
    if llm is None:
        from app.agent.llm import fallback_llms, make_llm

        llm = make_llm(provider, model)
        if fallbacks := fallback_llms(provider, model):
            middleware.append(ModelFallbackMiddleware(*fallbacks))
    return create_agent(llm, tools, system_prompt=system_prompt, middleware=middleware)


def is_busy(error: Exception) -> bool:
    """A rate limit or overload (not a wrong key or bad request); see is_daily_limit."""
    text = f"{type(error).__name__} {error}"
    return "RateLimit" in text or any(marker in text for marker in BUSY_MARKERS)


def is_daily_limit(error: Exception) -> bool:
    """The free tier's requests per day are used up: waiting seconds will not help."""
    return is_busy(error) and DAILY_LIMIT in str(error)


def ask(
    agent,
    question: str,
    history: Sequence[BaseMessage] = (),
    *,
    waits: Sequence[float] = RETRY_WAITS,
    sleep: Callable[[float], None] = time.sleep,
    on_retry: Callable[[int, float], None] | None = None,
) -> Answer:
    """Ask one question, with earlier messages of the conversation as context.

    If every model is busy (see is_busy), waits waits[0] seconds and asks again, then
    waits[1], ...; on_retry(attempt, seconds) is called before each wait (the UI shows it).
    Other errors, and the last busy error, are raised."""
    from langgraph.errors import GraphRecursionError

    start = time.perf_counter()
    messages = [*history, HumanMessage(question)]
    try:
        result = _invoke(agent, messages, waits, sleep, on_retry)
    except GraphRecursionError:
        text = "Stopped: the model kept calling tools without answering. Try rephrasing."
        return Answer(text, seconds=time.perf_counter() - start, messages=messages)

    new = result["messages"][len(messages) :]
    calls: dict[str, ToolCall] = {}
    for message in new:
        if isinstance(message, AIMessage):
            for call in message.tool_calls:
                calls[call["id"] or str(len(calls))] = ToolCall(call["name"], call["args"])
        elif isinstance(message, ToolMessage) and message.tool_call_id in calls:
            calls[message.tool_call_id].output = str(message.content)
    final = next((m for m in reversed(new) if isinstance(m, AIMessage)), None)
    return Answer(
        text=final.text if final else "",
        tool_calls=list(calls.values()),
        seconds=time.perf_counter() - start,
        model=final.response_metadata.get("model_name", "") if final else "",
        messages=list(result["messages"]),
    )


def _invoke(agent, messages, waits, sleep, on_retry) -> dict:
    for attempt, wait in enumerate([*waits, None], start=1):
        try:
            return agent.invoke({"messages": messages}, {"recursion_limit": RECURSION_LIMIT})
        except Exception as e:
            if wait is None or not is_busy(e) or is_daily_limit(e):
                raise
            if on_retry:
                on_retry(attempt, wait)
            sleep(wait)
    raise AssertionError("unreachable")


def cited_reports(answer: Answer) -> list[dict]:
    """Safety reports the answer cites by ACN, from the search results, in order of mention."""
    found: dict[str, dict] = {}
    for call in answer.tool_calls:
        if call.name != "search_safety_reports" or not call.output.startswith("["):
            continue
        try:
            reports = json.loads(call.output)
        except json.JSONDecodeError:
            continue
        for report in reports:
            if isinstance(report, dict) and report.get("id"):
                found.setdefault(str(report["id"]), report)
    order = [m for m in re.findall(r"\b(\d{6,8})\b", answer.text) if m in found]
    return [found[acn] for acn in dict.fromkeys(order)]
