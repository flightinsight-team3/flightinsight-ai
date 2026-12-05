"""FlightInsight AI chat. Run from the repo root:

    streamlit run app/ui/streamlit_app.py

Needs Ollama for embeddings (local, or the Azure container via EMBEDDING_BASE_URL; the chat
model only when "ollama" is chosen), `az login` or
COSMOS_NOSQL_KEY for Cosmos, and GOOGLE_API_KEY in .env for Gemini.
"""

from __future__ import annotations

import calendar
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # `streamlit run` adds only app/ui

import streamlit as st  # noqa: E402

from app.agent.agent import (  # noqa: E402
    ask,
    build_agent,
    cited_reports,
    is_busy,
    is_daily_limit,
)
from app.agent.coverage import load_coverage  # noqa: E402
from app.agent.health import check_ollama  # noqa: E402
from app.agent.llm import PROVIDERS, default_model  # noqa: E402

EXAMPLES = [
    "How on time was Atlanta to Chicago in January 2024, and which airline was best?",
    "Which airline had the longest average delays in February 2024?",
    "What risks do crews report when flights are delayed?",
    "Find reports about de-icing problems in snow for B737 aircraft.",
]


@st.cache_resource(show_spinner=False)
def coverage() -> dict[str, str]:
    """Loaded months, read from Cosmos once per server start."""
    return load_coverage()


st.set_page_config(page_title="FlightInsight AI", page_icon="✈️")
st.title("✈️ FlightInsight AI")
routes, asrs, network = (
    coverage()[key].split(" (the data")[0] for key in ("routes", "asrs", "network")
)
st.caption(f"Route statistics: {routes} · ASRS safety reports: {asrs} · Route network: {network}")


@st.cache_data(ttl=30, show_spinner=False)
def ollama_status():
    return check_ollama()


if not (status := ollama_status()).ok:
    st.warning(status.message, icon="⚠️")

with st.sidebar:
    provider = st.radio("Model provider", PROVIDERS, format_func=str.capitalize)
    model = st.text_input("Model", default_model(provider), key=f"model_{provider}")
    if st.button("New conversation"):
        st.session_state.pop("history", None)
        st.session_state.pop("turns", None)
    st.markdown("**Try:**\n" + "\n".join(f"- {q}" for q in EXAMPLES))


@st.cache_resource(show_spinner=False)
def agent_for(provider: str, model: str):
    return build_agent(provider, model, coverage=coverage())


def show_report(report: dict) -> None:
    """One cited ASRS report as a card: ACN, month, aircraft, phase, then the synopsis."""
    month = report.get("month_key")
    when = f"{calendar.month_name[month % 100]} {month // 100}" if isinstance(month, int) else ""
    details = [when, report.get("aircraft_family"), ", ".join(report.get("flight_phase") or [])]
    with st.container(border=True):
        st.markdown(f"**ACN {report['id']}** · " + " · ".join(d for d in details if d))
        st.write(report.get("synopsis") or "_(no synopsis)_")
        if report.get("anomaly"):
            st.caption("Anomaly: " + "; ".join(report["anomaly"]))


def show_turn(turn: dict) -> None:
    with st.chat_message("user"):
        st.markdown(turn["question"])
    with st.chat_message("assistant"):
        st.markdown(turn["text"] or "_(no answer)_")
        if turn.get("reports"):
            st.markdown("**Cited safety reports**")
            for report in turn["reports"]:
                show_report(report)
        label = f"{turn['model']} · {turn['seconds']:.1f}s · {len(turn['tools'])} tool call(s)"
        with st.expander(label):
            for call in turn["tools"]:
                st.markdown(f"**{call.name}**")
                st.code(json.dumps(call.args, ensure_ascii=False), language="json")
                st.text(call.output[:3000] + (" ..." if len(call.output) > 3000 else ""))


turns = st.session_state.setdefault("turns", [])
for turn in turns:
    show_turn(turn)

if question := st.chat_input("Ask about a route, a delay, or safety reports"):
    # Show the question at once; the answer bubble spins while the agent works.
    with st.chat_message("user"):
        st.markdown(question)
    with st.chat_message("assistant"), st.spinner(f"Thinking with {model}..."):
        busy_note = st.empty()

        def show_retry(attempt: int, seconds: float) -> None:
            busy_note.caption(f"The AI service is busy; trying again in {seconds:g} seconds...")

        try:
            answer = ask(agent_for(provider, model), question,
                         st.session_state.get("history", []), on_retry=show_retry)  # fmt: skip
        except Exception as e:  # still busy after the retries, or Ollama not running
            busy_note.empty()
            if is_daily_limit(e):
                st.error("Today's free Gemini quota is used up for every model. It resets at "
                         "midnight Pacific time.")  # fmt: skip
            elif is_busy(e):
                st.error("The AI service is busy right now (rate limit). Please ask again in a "
                         "minute.")  # fmt: skip
            else:
                st.error(f"{type(e).__name__}: {e}")
            st.stop()
    st.session_state["history"] = answer.messages
    turn = {
        "question": question,
        "text": answer.text,
        "tools": answer.tool_calls,
        "reports": cited_reports(answer),
        "seconds": answer.seconds,
        "model": answer.model or f"{provider}/{model}",
    }
    turns.append(turn)
    st.rerun()  # redraw from the stored turns, so the question is not shown twice
