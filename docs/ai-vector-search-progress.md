# AI & Vector Search: progress report

As of 2026-11-29 · Owner: Jing Chen (AI & Vector Search, integration lead)

The ASRS safety-report pipeline and the chat agent now work end to end:
1,291 NASA ASRS reports are embedded in Cosmos DB, a LangChain agent answers questions with
three tools, and a Streamlit UI runs locally. The first version was merged in #24.
Which questions the assistant can answer today, and who needs to do what for the rest, is in
[AI assistant: capability status](#ai-assistant-capability-status) at the end.

Scope of this module:

- **P3:** prepare the ASRS dataset, the Ollama embedding environment, and Cosmos DB vector search.
- **P4:** ASRS semantic search, the LangChain agent with a Streamlit UI, and overall integration.

## Why three months of ASRS data (January–March 2024)

We load ASRS reports for January to March 2024. One month is not enough; a full year is more
than we need right now.

1. **The vector index needs at least 1,000 vectors.** The Cosmos `quantizedFlat` index on
   `narrative_vector` requires 1,000 or more vectors. January 2024 alone has 412 reports;
   January to March has 1,291.
2. **It covers the flight data months.** Route statistics start in January 2024 (202401).
   ASRS reports can only be matched to flight statistics by month (and, where present,
   airport), so the ASRS data must include the months the route data covers.
3. **It matches the period in the P2 design document's demo question** (January to March 2024).
4. **It is cheap to build.** Embedding takes about 0.6 seconds per report on a laptop CPU, so
   1,291 reports took about 13 minutes. A full year would take several times longer and use
   more Cosmos throughput (the container has 400 RU/s).

The data set is reproducible: `scripts/download_asrs.py --start 2024-01 --end 2024-03`
downloads the same 1,291 reports. More months can be added later without reloading, because
`scripts/embed_asrs.py <export.csv> --skip-existing` skips reports already in Cosmos.

## Completed modules

All 15 modules are done. 200 unit tests pass and `ruff check` passes.

| Module | File | What it does | Verified by |
| --- | --- | --- | --- |
| ASRS download | `scripts/download_asrs.py` → `data/asrs_2024Q1.csv` (CSV not in git) | Downloads January–March 2024 reports from ASRS Database Online | Re-download gives the same 1,291 reports |
| ASRS parsing | `functions/etl/asrs_parse.py` | CSV → Cosmos documents: airport, aircraft family, flight phase, reporter, anomaly, narrative | Unit tests + JSON schema validation |
| Embeddings | `functions/etl/embeddings.py` | Ollama + `nomic-embed-text`, 768 dimensions | Unit tests + real run |
| Embedding loader | `scripts/embed_asrs.py` | Embeds reports in batches and writes them to Cosmos `asrs_reports`; can resume | All 1,291 reports loaded |
| Safety report search | `app/tools/safety_search.py` | `search_safety_reports`: semantic search with month, airport and aircraft filters | Real queries, about 0.1 s each |
| Route delay stats | `app/tools/route_stats.py` | `get_route_delay_stats`: reads Cosmos `route_summaries`; the team's only NoSQL route query (`cosmos/route_queries.py` was removed). Accepts city names; a city with several airports (New York: EWR, JFK, LGA) is queried as a whole with a flight-weighted combined total | Numbers match the Cosmos documents |
| Delay rankings | `app/tools/delay_breakdown.py` | `get_delay_breakdown`: ranks airlines, departure airports or arrival airports by average delay, on-time rate or cancellation rate, flight-weighted across all routes | Unit tests + real data |
| Airports and data coverage | `app/names.py`, `app/agent/coverage.py` | The 30 airports with their cities and airline names; the loaded months are read from Cosmos when the agent starts, so the prompt never goes stale | Unit tests + real data |
| LLM selection | `app/agent/llm.py` | Switches between Gemini and a local Ollama model; falls back to Gemini Flash-Lite when Gemini is overloaded (20 s timeout); Gemini thinking set to "low" (`GEMINI_THINKING`) | Unit tests + real run |
| ASRS cloud steps | `functions/etl/asrs.py`, `/api/asrs/ingest`, `/api/asrs/embed` | Download one month into `raw/asrs/<yyyymm>/` in the Data Lake; embed that month's new reports into Cosmos, one batch per call, ADF repeats until `done` | Unit tests; real download of January 2024 (412 reports) and a real embed run against Cosmos |
| Route network | `app/tools/route_network.py` | `query_route_network`: nonstop destinations, hubs and one-stop connections (best chance of both legs on time first) from the Gremlin graph; the agent includes it only when the graph is reachable and has route edges | Unit tests on a sample graph; with no graph the agent says the feature is not available instead of guessing |
| Health check | `app/agent/health.py` | The UI warns when Ollama is not running, is starting up, or lacks the embedding model | Unit tests + real run |
| Agent | `app/agent/agent.py` | LangGraph agent with three tools; cites report ACNs, uses only tool data, answers in the user's language, handles follow-up questions | Unit tests + real questions in English and Chinese, follow-ups with Gemini |
| Streamlit UI | `app/ui/streamlit_app.py` | Chat UI; cited safety reports appear as cards (ACN, month, aircraft, synopsis); each answer also shows its tool calls, arguments, results and time | Run locally |
| LLM comparison | `scripts/compare_llms.py` | Asks each model the same questions and writes a comparison table | One full run |

Cosmos access uses each person's Entra ID login (`az login`) with the Cosmos DB Built-in Data
Contributor role, so no account key is needed. App dependencies are in `requirements-app.txt`;
see also `app/README.md`, `scripts/README.md` and `.env.example`.

## Data status

ASRS data covers January–March 2024; route delay data covers January–February 2024.

| Data | Location | Count | Coverage | Limitations |
| --- | --- | --- | --- | --- |
| ASRS safety reports | Cosmos `asrs_reports` | 1,291 (202401: 412, 202402: 377, 202403: 498, other: 4) | January–March 2024 | Only 203 reports name an airport; ASRS replaces the rest with "ZZZ" to protect reporters. 550 have a known aircraft family. |
| Route delay statistics | Cosmos `route_summaries` | 1,650 documents (one per route and month; 828 routes in January) | January–February 2024 (202401–202402), between the 30 busiest US airports | `best_departure_hours`, `delay_causes_min` and `p90_arr_delay_min` are empty in all documents |

Missing airports are part of ASRS's de-identification and cannot be recovered. The agent is
told to search again without the airport filter when a filtered search returns fewer than
3 reports, and to say so in its answer.

## LLM comparison

We recommend Gemini as the main model and the local Ollama model as a fallback. On the same
6 questions, Gemini took 23.5 seconds per question on average with every number correct;
qwen2.5:7b took 177.6 seconds and got one answer wrong.

| Measure | Gemini 3.6 Flash (cloud) | qwen2.5:7b (local Ollama) |
| --- | --- | --- |
| Mean time per question (s) | 23.5 | 177.6 |
| Called the right tools | 6/6 | 6/6 |
| Correct numbers | 6/6, checked against Cosmos | 5/6: called AA's 13.67 min the lowest DFW→LAX delay; DL's 1.86 min was lowest |
| Reliability | Returns 503 when Google's servers are busy; the agent then falls back to Flash-Lite | No network needed, but slow on a laptop CPU |
| Cost | Free tier (quota per Google Cloud project) | Free |

Tested on an Intel Core i7 laptop with 16 GB RAM and no GPU. `gemini-3.8-flash` kept timing
out on the test day, so we first used `gemini-3.6-flash`. On a later test it returned 503 (high
demand) for 4 of 4 questions while `gemini-3.5-flash-lite` answered all 4 correctly in 2.5 s on
average, so the default is now `gemini-3.5-flash-lite` (set with `GEMINI_MODEL`).
Embeddings stay on Ollama + `nomic-embed-text` whichever chat model is used, because queries
must be embedded with the same model as the reports.

## Remaining work

Four items remain on this module; one waits on the graph database.

**This module**

- [x] Merge the first version (#24)
- [x] Keep one implementation of `get_route_delay_stats`: `app/tools/route_stats.py` (`cosmos/route_queries.py` removed)
- [x] Route network tool (`query_route_network`), switched on automatically when the graph has data
- [ ] Test the route network tool on the real graph once it is loaded; it connects with the Gremlin account key (`COSMOS_GREMLIN_KEY`), because Gremlin on Cosmos DB has no Entra ID sign-in
- [x] Make answers faster: about 39 s to about 3 s per question (3 test questions, same answers), mostly by lowering Gemini's thinking level
- [ ] Deploy the ASRS steps, Ollama and Streamlit to Azure (see "Moving to the cloud")
- [ ] Confirm the final LLM and write up the comparison in the P4 report
- [ ] Prepare the demo: pick the questions and record it

**Depends on other modules**

| Item | Effect on this module | Who |
| --- | --- | --- |
| Load the Gremlin `route_network` graph (sync in PR #30) and add nonstop and hub query functions | Route-network questions cannot be answered | Jing Yang Wang |
| Fill `best_departure_hours` and `delay_causes_min` in `route_summaries` | "Best departure time" and delay-cause questions cannot be answered | Jing Yang Wang or Chi Zhang (owner not confirmed) |
| Flight-level and flight-weather query functions in Azure SQL | Flight lookup and weather-delay questions cannot be answered | Chi Zhang, Jinkun Zhao |
| Install `requirements-app.txt` in CI | Agent tests are skipped in CI (they need LangChain) | Jinkun Zhao |

**Open questions for the team**

- Who owns the Power BI dashboards?
- The P2/P3 plans name Airflow, which the ADF master pipeline (`PL_Master_Monthly`) replaced.
  The report should explain the change.
- There is no source for holiday data yet.
- What should the route-network query functions return? Agree on the format before wiring them in.

## Moving to the cloud

The AI module is being prepared to run fully in Azure. Code that does not need new Azure
resources is written; deploying it waits on infrastructure.

| Part | Runs in | Ready in the repo | Needs in Azure (Jinkun Zhao) |
| --- | --- | --- | --- |
| ASRS download | Azure Functions `/api/asrs/ingest` | Yes | The same Data Lake write access the BTS step uses; an ADF step per month |
| ASRS embedding | Azure Functions `/api/asrs/embed` | Yes | Ollama reachable from the Function App (`OLLAMA_BASE_URL` app setting); an ADF Until loop that repeats the call until `done` |
| Ollama + nomic-embed-text | Azure Container Apps (internal only) | `app/docker/ollama.Dockerfile` (model built into the image) | Register `Microsoft.App`, a container registry, a Container App |
| Streamlit + agent | Azure Container Apps (public URL) | `app/docker/app.Dockerfile`; `app/docker/compose.yaml` runs both on a laptop | A Container App with a managed identity, Cosmos data role, Key Vault access for `GOOGLE_API_KEY`, sign-in limited to university accounts |

The images are written but not yet built and tested locally.

## How to run

From the repository root. `.env` needs `COSMOS_NOSQL_ENDPOINT`, `GOOGLE_API_KEY` and
`GEMINI_MODEL` (see `.env.example`).

```bash
pip install -r requirements-dev.txt -r functions/requirements.txt -r requirements-app.txt
ollama pull nomic-embed-text
ollama pull qwen2.5:7b
az login
streamlit run app/ui/streamlit_app.py
```

Other commands:

- Download ASRS reports: `python scripts/download_asrs.py --start 2024-01 --end 2024-03 --out data/asrs_2024Q1.csv`
- Run the tests: `pytest -q`
- Compare the models again: `python scripts/compare_llms.py`
- Load a new ASRS export: `python scripts/embed_asrs.py <export.csv> --skip-existing`

## AI assistant: capability status

The assistant now answers route performance, airline and airport delay rankings, and safety
report questions; flight lookup and route network questions wait on data from other modules.
Flight and route questions use the months loaded in Cosmos (now January–February 2024). Each
row is one example question the final demo should handle.

**Status:** Works = answered correctly in tests on real data · Partial = works with limits ·
Not built = no tool yet.

| # | Feature | Example question | Tool | Status | What is missing | Who needs to do what |
| --- | --- | --- | --- | --- | --- | --- |
| 1a | Route performance | "How on time were Seattle to New York flights in January 2024?" | `get_route_delay_stats` | Works | Tested with Gemini: queries EWR, JFK and LGA, reports a combined total and says which airports were included. | — |
| 1b | Route performance | "What departure time is most on time from Seattle to New York?" | `get_route_delay_stats` | Not built | `best_departure_hours` is in the schema but empty in all 828 route documents. | Jing Yang Wang or Chi Zhang (owner not confirmed): compute `best_departure_hours` in the SQL route view and fill it in `route_summaries` |
| 2a | Delay statistics | "Which airline had the most delays in January?" | `get_delay_breakdown` | Works | Tested with Gemini: American Airlines, 10.4 min average delay over January–February, matching a direct query. | — |
| 2b | Delay statistics | "How much longer are delays on snowy days?" | `get_delay_breakdown` | Not built | Needs flights matched to weather (`fact_flight_weather` in Azure SQL) and a query function. | Jinkun Zhao: finish flight-weather matching into `fact_flight_weather`. Chi Zhang: provide a SQL query function for delays by weather condition |
| 2c | Delay statistics | "Which airport is the worst for delays?" | `get_delay_breakdown` | Partial | Ranking departure or arrival airports works. `delay_causes_min` is empty, so delay causes cannot be shown. | Jing Yang Wang or Chi Zhang (owner not confirmed): fill `delay_causes_min` in `route_summaries` |
| 3 | Flight lookup | "Was AS 12 late on January 15?" | `lookup_flight` | Not built | Needs flight-level data (`fact_flights` in Azure SQL) and a query function. Both SQL databases are paused; whether they hold data and how the app connects is not confirmed. | Chi Zhang: confirm `fact_flights` has January 2024 data, provide a lookup function by airline, flight number and date, and say how the app connects to Azure SQL |
| 4a | Route network | "Where can I fly nonstop from Denver?" | `query_route_network` | Partial | Tool built and tested on sample data; the Gremlin graph has no data yet, so the agent says the feature is not available. | Jing Yang Wang: fix and merge PR #30, run the graph sync |
| 4b | Route network | "Which airports are the biggest hubs?" | `query_route_network` | Partial | Same as 4a. Hubs are ranked by number of nonstop destinations, then departures. | Jing Yang Wang: same as 4a |
| 4c | Route network | "How do I connect from Seattle to Miami?" | `query_route_network` | Partial | Same as 4a. One-stop paths are ranked by the chance both legs are on time. | Jing Yang Wang: same as 4a |
| 5 | Safety reports | "What risks do crews report when flights are delayed?" | `search_safety_reports` | Works | 1,291 ASRS reports (January–March 2024) with vectors. Airport filters match few reports because ASRS removes most airport names. | — |
| 6 | Combined question | "Was Seattle to New York on time in January, and is there a better connection?" | several tools in one answer | Partial | The agent chains tools (tested: route stats + safety reports in one answer); the connection part waits on the graph data (4c). | Jing Yang Wang: same as 4a |
| 7 | City name → airport code | "Seattle" → `SEA`, "New York" → EWR, JFK, LGA | `app/names.py` + prompt | Works | The 30 airports and their cities are in the prompt; the route tool accepts city names. | — |
| 8 | Time expressions | "January", "winter", "January to March" → `month_key` range | LLM + prompt | Works | "January to March" became 202401–202403 in tests. | — |
| 9 | Answers only from data | Every number comes from a tool result | Prompt rules | Works | Gemini: 6/6 answers with correct numbers. Local qwen2.5:7b: 5/6. | — |
| 10 | Explain out-of-scope questions | "On-time rate in July 2024?", "Tomorrow's flights?", "Ticket prices?" | Prompt rules + live coverage | Works | The loaded months are read from Cosmos at start-up, so the answer names what is actually available. | — |
| 11 | Show evidence | Tool calls and cited reports shown in the UI | Streamlit UI | Works | Cited reports appear as cards (ACN, month, aircraft, synopsis); tool calls and raw results are one click away. | — |
| 12 | Follow-up questions | "What about February?" after a route question | Agent history | Works | Tested with Gemini: the follow-up kept the same route and switched the month. | — |

### Summary

| Status | Rows |
| --- | --- |
| Works | 1a, 2a, 5, 7, 8, 9, 10, 11, 12 |
| Partial | 2c, 4a, 4b, 4c, 6 |
| Not built | 1b, 2b, 3 |

Every row left now waits on data or query functions from other modules. The route network
rows (4a–4c, 6) switch on by themselves once the Gremlin graph has data.
