"""Agent wiring with fake tools and a scripted fake chat model. No network, no LLM."""

import json

import pytest

pytest.importorskip("langchain")  # requirements-app.txt; not installed in CI

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel  # noqa: E402
from langchain_core.messages import AIMessage  # noqa: E402

from app.agent import agent as agent_module  # noqa: E402
from app.agent.agent import (  # noqa: E402
    NARRATIVE_CHARS,
    Answer,
    ToolCall,
    ask,
    build_agent,
    build_system_prompt,
    build_tools,
    cited_reports,
    is_busy,
    is_daily_limit,
)


class ScriptedModel(GenericFakeChatModel):
    """Replies with the scripted messages in order; tool binding is a no-op."""

    def bind_tools(self, tools, **kwargs):
        return self


PROMPT = "You are a test agent."


def tools_with(search=None, route_stats=None, breakdown=None):
    calls = []

    def fake_search(query, filters, top_k):
        calls.append(("search", query, filters, top_k))
        return search if search is not None else []

    def fake_route(origin, dest, start, end):
        calls.append(("route", origin, dest, start, end))
        if route_stats is ValueError:
            raise ValueError("origin must be a 3-letter IATA airport code")
        return route_stats or {}

    def fake_breakdown(by, start, end, metric, order, top_n):
        calls.append(("breakdown", by, start, end, metric, order, top_n))
        return breakdown or {}

    tools = build_tools(fake_search, fake_route, fake_breakdown)
    return {t.name: t for t in tools}, calls


def test_tool_names_match_the_python_tools():
    tools, _ = tools_with()
    assert set(tools) == {"search_safety_reports", "get_route_delay_stats", "get_delay_breakdown"}


def test_search_tool_passes_filters_and_shortens_narratives():
    long_report = {"id": "1", "narrative": "x" * (NARRATIVE_CHARS + 50), "similarity": 0.912345}
    tools, calls = tools_with(search=[long_report])

    out = json.loads(
        tools["search_safety_reports"].invoke({"query": "rushed", "month_key": 202403})
    )

    assert calls[0][1:] == ("rushed", {"month_key": 202403, "start_month": None,
                                       "end_month": None, "airport_code": None,
                                       "aircraft_family": None}, 5)  # fmt: skip
    assert out[0]["narrative"].endswith(" [...]")
    assert len(out[0]["narrative"]) == NARRATIVE_CHARS + len(" [...]")
    assert out[0]["similarity"] == 0.912


def test_tool_errors_are_returned_as_text():
    tools, _ = tools_with(route_stats=ValueError)
    out = tools["get_route_delay_stats"].invoke({"origin": "x", "dest": "ORD", "start": "1"})
    assert out.startswith("Error: origin must be")


def test_empty_result_says_no_results():
    tools, _ = tools_with()
    assert tools["search_safety_reports"].invoke({"query": "q"}) == "No results."
    empty_route = {"origin_airports": ["ATL"], "dest_airports": ["ORD"], "routes": []}
    tools, _ = tools_with(route_stats=empty_route)
    out = tools["get_route_delay_stats"].invoke({"origin": "ATL", "dest": "ORD", "start": "1"})
    assert out == "No results for these airports, flights or dates."


def test_delay_tool_passes_defaults():
    ranking = {"by": "airline", "ranking": [{"code": "F9", "avg_arr_delay_min": 30.0}]}
    tools, calls = tools_with(breakdown=ranking)
    out = json.loads(tools["get_delay_breakdown"].invoke({"by": "airline", "start": "202401"}))
    assert calls == [("breakdown", "airline", "202401", None, "avg_arr_delay_min", "worst", 10)]
    assert out["ranking"][0]["code"] == "F9"


def test_system_prompt_lists_coverage_and_airports():
    prompt = build_system_prompt({"routes": "January to February 2024", "asrs": "Q1 2024"})
    assert "January to February 2024" in prompt and "Q1 2024" in prompt
    assert "New York: EWR (Newark Liberty), JFK (John F. Kennedy), LGA (LaGuardia)" in prompt
    assert "Delay causes and best departure hours: not loaded yet." in prompt


def test_system_prompt_says_when_route_details_are_loaded():
    coverage = {"routes": "January 2024", "asrs": "Q1 2024", "route_details": "loaded"}
    prompt = build_system_prompt(coverage)
    assert "Delay causes and best departure hours: loaded." in prompt
    assert "listed in clock order, not ranked" in prompt
    assert "never show tool or field names" in prompt


def test_cited_reports_follow_the_answer_order():
    reports = [{"id": "2094555", "synopsis": "A"}, {"id": "2101363", "synopsis": "B"},
               {"id": "2000001", "synopsis": "not cited"}]  # fmt: skip
    answer = Answer(
        "See ACN 2101363 and ACN 2094555; ACN 2101363 again. 425 flights.",
        tool_calls=[ToolCall("search_safety_reports", {}, json.dumps(reports)),
                    ToolCall("get_route_delay_stats", {}, '{"routes": []}')],
    )  # fmt: skip
    assert [r["id"] for r in cited_reports(answer)] == ["2101363", "2094555"]
    no_hits = ToolCall("search_safety_reports", {}, "No results.")
    assert cited_reports(Answer("no reports", tool_calls=[no_hits])) == []


def test_ask_runs_tool_then_answers():
    stats = {"routes": [{"id": "ATL-ORD-202401", "totals": {"on_time_rate": 0.7724}}]}
    tools, calls = tools_with(route_stats=stats)
    call = {"name": "get_route_delay_stats", "id": "c1",
            "args": {"origin": "ATL", "dest": "ORD", "start": "202401"}}  # fmt: skip
    llm = ScriptedModel(
        messages=iter([AIMessage("", tool_calls=[call]), AIMessage("77.2% on time.")])
    )
    agent = build_agent(llm=llm, tools=list(tools.values()), system_prompt=PROMPT)

    answer = ask(agent, "How on time is ATL to ORD?")

    assert answer.text == "77.2% on time."
    assert calls == [("route", "ATL", "ORD", "202401", None)]
    assert [c.name for c in answer.tool_calls] == ["get_route_delay_stats"]
    assert json.loads(answer.tool_calls[0].output) == stats
    assert answer.messages[0].content == "How on time is ATL to ORD?"

    follow_up = ScriptedModel(messages=iter([AIMessage("Delta was best.")]))
    agent = build_agent(llm=follow_up, tools=list(tools.values()), system_prompt=PROMPT)
    again = ask(agent, "Which airline was best?", answer.messages)
    assert again.text == "Delta was best." and again.tool_calls == []
    assert len(again.messages) == len(answer.messages) + 2


def test_endless_tool_loop_is_stopped(monkeypatch):
    monkeypatch.setattr(agent_module, "RECURSION_LIMIT", 4)
    tools, _ = tools_with()
    loop = ({"name": "search_safety_reports", "id": f"c{i}", "args": {"query": "q"}}
            for i in range(100))  # fmt: skip
    llm = ScriptedModel(messages=(AIMessage("", tool_calls=[call]) for call in loop))

    answer = ask(build_agent(llm=llm, tools=list(tools.values()), system_prompt=PROMPT), "q")
    assert answer.text.startswith("Stopped")


def test_network_tool_only_when_given():
    tools, _ = tools_with()
    assert "query_route_network" not in tools
    calls = []

    def fake_network(kind, origin, dest, top_n, start, end):
        calls.append((kind, origin, dest, top_n, start, end))
        return {"kind": kind, "hubs": [{"code": "ATL"}]}

    with_network = {t.name: t for t in build_tools(route_network=fake_network)}
    out = json.loads(with_network["query_route_network"].invoke({"kind": "hubs"}))
    assert calls == [("hubs", None, None, 10, None, None)] and out["hubs"][0]["code"] == "ATL"


def test_prompt_and_tools_follow_the_network_status(monkeypatch):
    ready = {"routes": "r", "asrs": "a", "network": "ready (840 routes, 2024)"}
    off = {"routes": "r", "asrs": "a", "network": "not loaded yet"}
    assert "query_route_network:" in build_system_prompt(ready)
    assert "not available yet" in build_system_prompt(off)

    seen = []
    real_build_tools = agent_module.build_tools

    def recording_build_tools(**kwargs):
        seen.append(kwargs.get("route_network"))
        return real_build_tools(**kwargs)

    monkeypatch.setattr(agent_module, "build_tools", recording_build_tools)
    for coverage in (off, ready):
        build_agent(llm=ScriptedModel(messages=iter([AIMessage("ok")])), coverage=coverage)
    assert seen == [None, agent_module.query_route_network]


def test_flight_tool_only_when_given():
    tools, _ = tools_with()
    assert "lookup_flight" not in tools
    calls = []

    def fake_lookup(airline, flight_number, flight_date):
        calls.append((airline, flight_number, flight_date))
        return {"airline": "AA", "legs": [{"status": "On time"}]}

    with_flights = {t.name: t for t in build_tools(flight_lookup=fake_lookup)}
    args = {"airline": "AA", "flight_number": "100", "flight_date": "2024-01-15"}
    out = json.loads(with_flights["lookup_flight"].invoke(args))
    assert calls == [("AA", "100", "2024-01-15")] and out["legs"][0]["status"] == "On time"


def test_no_legs_says_no_results():
    tools = {t.name: t for t in build_tools(flight_lookup=lambda *a: {"airline": "AA", "legs": []})}
    args = {"airline": "AA", "flight_number": "1", "flight_date": "2024-01-15"}
    assert tools["lookup_flight"].invoke(args) == "No results for these airports, flights or dates."


def test_prompt_and_tools_follow_the_flight_status(monkeypatch):
    base = {"routes": "r", "asrs": "a", "network": "not configured"}
    ready = {**base, "flights": "available (the first lookup can take a minute)"}
    off = {**base, "flights": "not configured"}
    assert "- lookup_flight:" in build_system_prompt(ready)
    assert "- get_weather_impact:" in build_system_prompt(ready)
    assert "- get_flight_schedule:" in build_system_prompt(ready)
    assert "no flight lookup, schedule or weather tools yet" in build_system_prompt(off)

    seen = []
    real_build_tools = agent_module.build_tools

    def recording_build_tools(**kwargs):
        seen.append((kwargs.get("flight_lookup"), kwargs.get("weather_impact"),
                     kwargs.get("schedule")))  # fmt: skip
        return real_build_tools(**kwargs)

    monkeypatch.setattr(agent_module, "build_tools", recording_build_tools)
    for coverage in (off, ready):
        build_agent(llm=ScriptedModel(messages=iter([AIMessage("ok")])), coverage=coverage)
    assert seen == [(None, None, None), (agent_module.lookup_flight,
                                         agent_module.get_weather_impact,
                                         agent_module.get_flight_schedule)]  # fmt: skip


def test_weather_tool_only_when_given():
    tools, _ = tools_with()
    assert "get_weather_impact" not in tools
    calls = []

    def fake_weather(start, end):
        calls.append((start, end))
        return {"conditions": [{"condition": "Snow"}]}

    with_weather = {t.name: t for t in build_tools(weather_impact=fake_weather)}
    out = json.loads(with_weather["get_weather_impact"].invoke({"start": "202401"}))
    assert calls == [("202401", None)] and out["conditions"][0]["condition"] == "Snow"


def test_schedule_tool_only_when_given_and_passes_its_arguments():
    assert "get_flight_schedule" not in {t.name for t in build_tools()}
    calls = []

    def fake_schedule(origin, dest, start, end, airline):
        calls.append((origin, dest, start, end, airline))
        return {"period": "January 15–21, 2024", "schedule": [{"flight": "B6 455"}]}

    tools = {t.name: t for t in build_tools(schedule=fake_schedule)}
    args = {"origin": "Boston", "dest": "DCA", "start": "2024-01-15", "end": "2024-01-21"}
    out = json.loads(tools["get_flight_schedule"].invoke(args))
    assert calls == [("Boston", "DCA", "2024-01-15", "2024-01-21", None)]
    assert out["schedule"][0]["flight"] == "B6 455"
    empty = {t.name: t for t in build_tools(schedule=lambda *a: {"schedule": []})}
    assert empty["get_flight_schedule"].invoke(args).startswith("No results")


class BusyAgent:
    """Raises the given errors first, then answers."""

    def __init__(self, *errors):
        self.errors, self.calls = list(errors), 0

    def invoke(self, state, config):
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        return {"messages": [*state["messages"], AIMessage("DTW had the best on-time rate.")]}


class GoogleRateLimitError(Exception):
    pass


def test_busy_models_are_asked_again_after_a_wait():
    agent = BusyAgent(GoogleRateLimitError("429 RESOURCE_EXHAUSTED"),
                      RuntimeError("503 UNAVAILABLE: high demand"))  # fmt: skip
    waited, notes = [], []
    answer = ask(agent, "Best airport?", waits=(5, 15), sleep=waited.append,
                 on_retry=lambda attempt, seconds: notes.append((attempt, seconds)))  # fmt: skip
    assert answer.text == "DTW had the best on-time rate." and agent.calls == 3
    assert waited == [5, 15] and notes == [(1, 5), (2, 15)]


def test_still_busy_after_the_retries_raises():
    agent = BusyAgent(*(GoogleRateLimitError("429") for _ in range(3)))
    with pytest.raises(GoogleRateLimitError):
        ask(agent, "Best airport?", waits=(5, 15), sleep=lambda s: None)
    assert agent.calls == 3


def test_other_errors_are_not_retried():
    agent = BusyAgent(ValueError("API key not valid"))
    with pytest.raises(ValueError):
        ask(agent, "Best airport?", sleep=lambda s: pytest.fail("must not wait"))
    assert agent.calls == 1


def test_is_busy():
    assert is_busy(GoogleRateLimitError("quota"))
    assert is_busy(RuntimeError("503 The model is overloaded"))
    assert not is_busy(ValueError("API key not valid"))


def test_a_used_up_daily_quota_is_not_retried():
    daily = GoogleRateLimitError("429 RESOURCE_EXHAUSTED quotaId: "
                                 "GenerateRequestsPerDayPerProjectPerModel-FreeTier")  # fmt: skip
    agent = BusyAgent(daily)
    with pytest.raises(GoogleRateLimitError):
        ask(agent, "Best airport?", sleep=lambda s: pytest.fail("must not wait"))
    assert agent.calls == 1 and is_daily_limit(daily)
    assert not is_daily_limit(GoogleRateLimitError("GenerateRequestsPerMinutePerProjectPerModel"))
