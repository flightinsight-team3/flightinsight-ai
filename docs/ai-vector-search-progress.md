# AI & Vector Search: progress report

As of 2026-12-05 · Owner: Jing Chen (AI & Vector Search, integration lead)

The ASRS safety-report pipeline and the chat agent now work end to end:
1,291 NASA ASRS reports are embedded in Cosmos DB, a LangChain agent answers questions with
up to six tools, and a Streamlit UI runs locally. The statistics tools answer any date range,
from whole months to a few days (January 5–10). In an accuracy check of 23 questions (route
statistics, the route network graph, flight lookup, weather, date ranges and safety reports),
every answer had the right numbers (see [Accuracy check](#accuracy-check)).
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

All 19 modules are done. 249 unit tests pass and `ruff check` passes.

| Module | File | What it does | Verified by |
| --- | --- | --- | --- |
| ASRS download | `scripts/download_asrs.py` → `data/asrs_2024Q1.csv` (CSV not in git) | Downloads January–March 2024 reports from ASRS Database Online | Re-download gives the same 1,291 reports |
| ASRS parsing | `functions/etl/asrs_parse.py` | CSV → Cosmos documents: airport, aircraft family, flight phase, reporter, anomaly, narrative | Unit tests + JSON schema validation |
| Embeddings | `functions/etl/embeddings.py` | Ollama + `nomic-embed-text`, 768 dimensions | Unit tests + real run |
| Embedding loader | `scripts/embed_asrs.py` | Embeds reports in batches and writes them to Cosmos `asrs_reports`; can resume | All 1,291 reports loaded |
| Safety report search | `app/tools/safety_search.py` | `search_safety_reports`: semantic search with month, airport and aircraft filters | Real queries, about 0.1 s each |
| Route delay stats | `app/tools/route_stats.py` | `get_route_delay_stats`: reads Cosmos `route_summaries`; the team's only NoSQL route query (`cosmos/route_queries.py` was removed). Accepts city names; a city with several airports (New York: EWR, JFK, LGA) is queried as a whole with a flight-weighted combined total. Also reads delay causes (as shares of delay minutes) and the best departure hours | Numbers match the Cosmos documents, delay causes and departure hours included |
| Delay rankings | `app/tools/delay_breakdown.py` | `get_delay_breakdown`: ranks airlines, departure airports or arrival airports by average delay, on-time rate or cancellation rate, flight-weighted across all routes; airport rankings include delay causes | Unit tests + real data |
| Azure SQL connection | `app/sql.py` | Signs in with Entra ID (`az login` on a laptop, managed identity in Azure), no password; waits up to 90 s for a paused database | Unit tests; runs against `flightinsight-dev` (about 3 s a query once the database is awake) |
| Flight lookup | `app/tools/flight_lookup.py` | `lookup_flight`: one flight on one date from `dbo.fn_flight_status`: status, times, delays, delay causes, weather at both airports. Accepts AA or American Airlines, "AA 100" or "0100" | Unit tests; Gemini on the real data (`flightinsight-dev`) |
| Weather impact | `app/tools/weather_impact.py` | `get_weather_impact`: delays, on-time rate and cancellations by weather at the departure airport (snow, thunderstorm, fog, rain, high wind) from `dbo.vw_weather_impact`, each compared with clear weather | Unit tests; Gemini on sample data |
| Airports and data coverage | `app/names.py`, `app/agent/coverage.py` | The 30 airports with their cities and airline names; the loaded months are read from Cosmos when the agent starts, so the prompt never goes stale | Unit tests + real data |
| LLM selection | `app/agent/llm.py` | Switches between Gemini and a local Ollama model; default `gemini-3.5-flash-lite`, falling back to `gemini-3.1-flash-lite`, then `gemini-3.5-flash`, when it is overloaded or rate-limited (20 s timeout; each model has its own quota). If all three are busy, the question is asked again after 10 s and then 30 s (per-minute limits), and the page says it is retrying; a used-up daily free quota is not retried, and the page says it resets at midnight Pacific time; Gemini thinking set to "low" (`GEMINI_THINKING`) | Unit tests + real run |
| ASRS cloud steps | `functions/etl/asrs.py`, `/api/asrs/ingest`, `/api/asrs/embed` | Download one month into `raw/asrs/<yyyymm>/` in the Data Lake; embed that month's new reports into Cosmos, one batch per call, ADF repeats until `done` | Unit tests; real download of January 2024 (412 reports) and a real embed run against Cosmos |
| Route network | `app/tools/route_network.py` | `query_route_network`: nonstop destinations, hubs and one-stop connections (best chance of both legs on time first) from the Gremlin graph; legs flown less than once a day on average (at least 5 flights) are left out of the one-stop ranking, and each path lists both legs' on-time rates. The agent includes it only when the graph is reachable and has route edges. Every answer names the period the edges cover (now January–February 2024) | Unit tests; Gemini on the real graph, numbers match the Cosmos documents. With no graph the agent says the feature is not available instead of guessing |
| Health check | `app/agent/health.py` | The UI warns when the embedding service (local Ollama or the Azure container) is not running, is starting up, or lacks the embedding model | Unit tests + real run |
| Agent | `app/agent/agent.py` | LangGraph agent with up to six tools (the route network, flight and weather tools are added only when their data is reachable); cites report ACNs, uses only tool data, answers in the user's language, handles follow-up questions | Unit tests + real questions in English and Chinese, follow-ups with Gemini |
| Streamlit UI | `app/ui/streamlit_app.py` | Chat UI; cited safety reports appear as cards (ACN, month, aircraft, synopsis); each answer also shows its tool calls, arguments, results and time | Run locally |
| LLM comparison | `scripts/compare_llms.py` | Asks each model the same questions and writes a comparison table | One full run |
| Date ranges | `app/tools/period.py`, `app/tools/flight_stats.py` | Route statistics, delay rankings, weather impact and the route network for any dates: whole months from the Cosmos route documents, other ranges (January 5–10) added up from the flight rows in Azure SQL (`dbo.vw_flights`) | Works; 1.6–4 s per question for a date range (about a minute more if the database is paused) |
| Accuracy check | `scripts/check_accuracy.py` | Asks 23 questions and compares the answers with values computed straight from the Cosmos documents and Azure SQL tables | 23 of 23 passed with `gemini-3.5-flash-lite` |

Cosmos access uses each person's Entra ID login (`az login`) with the Cosmos DB Built-in Data
Contributor role, so no account key is needed. App dependencies are in `requirements-app.txt`;
see also `app/README.md`, `scripts/README.md` and `.env.example`.

## Data status

ASRS data covers January–March 2024; route delay data covers January–February 2024.

| Data | Location | Count | Coverage | Limitations |
| --- | --- | --- | --- | --- |
| ASRS safety reports | Cosmos `asrs_reports` | 1,291 (202401: 412, 202402: 377, 202403: 498, other: 4) | January–March 2024 | Only 203 reports name an airport; ASRS replaces the rest with "ZZZ" to protect reporters. 550 have a known aircraft family. |
| Route delay statistics | Cosmos `route_summaries` | 1,650 documents (one per route and month; 828 routes in January) | January–February 2024 (202401–202402), between the 30 busiest US airports | Synced from `vw_route_summary` since 2026-12-03: every document has delay causes and p90 delay; 8 have no best departure hours (too few flights per hour) |
| Flights and weather (Azure SQL) | `flightinsight-dev`: `fact_flights`, `vw_weather_impact` | 392,397 flights | January–February 2024, between the 30 busiest US airports | The prod database `flightinsight` has only the lookup tables so far, so the app reads `flightinsight-dev` (`SQL_DATABASE`), the same database the Cosmos sync reads |
| Route network (graph) | Cosmos Gremlin `route_network` | 30 airports, 14 airlines, 828 route edges, 307 airline-airport edges | January–February 2024 (one edge per route for the year so far) | Reloaded from `flightinsight-dev` on 2026-12-05 with `graph/load` |
| ASRS raw files | Data Lake `raw/asrs/<yyyymm>/asrs_<yyyymm>.csv` | 3 files (412, 379 and 500 reports) | January–March 2024 | Uploaded with the `asrs/ingest` code; ready for the ADF pipeline |

Missing airports are part of ASRS's de-identification and cannot be recovered. The agent is
told to search again without the airport filter when a filtered search returns fewer than
3 reports, and to say so in its answer.

## LLM comparison

We recommend Gemini as the main model. The local Ollama model is not a practical fallback for answers: it took about 3 minutes per question on a laptop, and the cloud Ollama app (1 CPU, 2 GiB) cannot load `qwen2.5:7b`; it keeps serving embeddings only. On the same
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

## Accuracy check

`scripts/check_accuracy.py` asks the agent 23 questions in one run and checks each answer for
the values the question asks about. The expected values are computed with separate, simple
arithmetic, not with the agent's tools: route statistics and route network answers from the
Cosmos route documents (the graph is built from the same data), flight lookup and the date-range
questions from the Azure SQL fact and dimension tables, and weather from `dbo.vw_flights` row
by row. Graph or SQL questions are left out when that source is not configured.

Result with `gemini-3.5-flash-lite` on 2026-12-05, latest run: **23 of 23** answers had
every expected value, 1.6 to 6.4 s per question. Question 13 was added after a manual test:
the best connection from Seattle to New York in February went through a leg flown once that
month (LAX→LGA), and one answer moved a leg's on-time rate to the other leg. One-stop legs now
need at least one flight a day on average (at least 5), the answer says how many paths were
left out, and each path carries a summary with each leg's rate. The question checks both leg
rates.

Previous run the same day: **22 of 22**, 3.4 to 9.6 s per question (the safety question took
about 60 s while the cloud Ollama started). Question 15 was added after an answer gave a UTC time as local time (see local times
under flight lookup below); it now passes. The five date-range questions (18–22) show why monthly numbers are not
enough: from January 5 to 10, Seattle to Miami nonstop was 33% on time (60% for all of
January), and the best one-stop route went via San Diego instead of Minneapolis.

Result earlier the same day, before the date-range questions were added: **16 of 16**, 2.4 to
5.6 s per question. Every expected value also matches the demo answers. The first runs with
the graph and SQL questions (10–15) scored 13 and 15 of 16, and again no miss was a wrong
number: the answers rounded (71% for 71.19%, about 61 for 60.6 minutes), listed all 29 Denver
destinations without saying "29", or left out a value the question did not ask for (the
departure delay of a flight asked "was it late"). The script now checks only what each
question asks, and a full list of destinations counts as the number.

Earlier result for the first 10 questions, with `gemini-3.5-flash-lite` on 2026-12-02: **10 of 10** answers had every expected
value, 1.3 to 11.6 s per question. The first run scored 8 of 10, and neither miss was a wrong
number: the script did not accept "Dallas/Fort Worth" for "Dallas-Fort Worth", and one answer
to "how on time" gave the on-time rate but not the average delay, which the question did not
ask for. The script now accepts airport codes, cities or names and checks only what each
question asks. Gemini returned 503 (high demand) once during the run; the script waits and
retries.

| # | Question | Checks |
| --- | --- | --- |
| 1 | How on time were Seattle to New York flights in January 2024? | Combined on-time rate of EWR, JFK and LGA |
| 2 | What about February? (follow-up) | February on-time rate, same route |
| 3 | How on time was ATL to ORD in January 2024? | On-time rate |
| 4 | Which airline had the best on-time rate from ATL to ORD in January 2024? | Airline and rate |
| 5 | Which airline had the longest average arrival delays in January 2024? | Airline and minutes |
| 6 | Which airline cancelled the largest share of its flights in January 2024? | Airline and rate |
| 7 | Which departure airport was the worst for delays in February 2024? | Airport and minutes |
| 8 | Which departure airport had the best on-time rate in February 2024? | Airport and rate |
| 9 | Which arrival airport had the longest average arrival delays in January 2024? | Airport and minutes |
| 10 | Where can I fly nonstop from Denver? | Graph: number of destinations (or every one listed) and the busiest |
| 11 | Which airports are the biggest hubs? | Graph: top hub |
| 12 | How do I connect from Seattle to Miami? | Graph: says there is a nonstop, and the best one-stop airport |
| 13 | Was Seattle to New York on time in February 2024, and is there a better connection? | Graph: February on-time rate, the best one-stop airport (legs flown less than once a day left out) and each leg's on-time rate |
| 14 | Was AA 172 late on January 15, 2024? Why? | SQL: origin, destination and arrival delay |
| 15 | What time did AA 172 actually leave Salt Lake City on January 15, 2024, local time? | SQL: departure in Salt Lake City local time (9:45 AM), never UTC; expected value from BTS's local schedule plus the delay |
| 16 | Was AA 100 late on January 15, 2024? | SQL: the flight is not in the data, and the answer says so |
| 17 | How much longer are delays on snowy days in January 2024? | SQL: extra arrival delay compared with clear weather |
| 18 | How on time were Seattle to New York flights from January 5 to 10, 2024? | Days: combined on-time rate |
| 19 | Which airline had the longest average arrival delays from January 15 to 21, 2024? | Days: airline and minutes |
| 20 | How much longer were delays on snowy days from January 8 to 14, 2024? | Days: extra arrival delay compared with clear weather |
| 21 | How do I connect from Seattle to Miami between January 5 and 10, 2024? | Days + graph: says there is a nonstop, and the best one-stop airport for those days |
| 22 | Where could I fly nonstop from Denver between February 1 and 7, 2024? | Days + graph: number of destinations (or every one listed) and the busiest |
| 23 | What risks do pilots report when flights are delayed? | Cites at least one ASRS report from the search |

### Exploratory test

On 2026-12-05, three test agents asked 37 free-form questions on real data. The questions
covered route statistics, rankings, any dates, single flights, weather, the route network,
safety reports, follow-ups, Chinese questions, out-of-scope requests and attempts to get
invented numbers. There were no crashes, no invented numbers and no invented report numbers
(all 13 cited ACNs were in the search results). Every number the agents checked against
their own SQL matched, except the issues below, which are now fixed:

| Problem | Cause | Fix |
| --- | --- | --- |
| "Nonstop from New York" said 72 destinations; there are 27 | The tool counted each airport's route to the same city separately | `nonstop` returns one row per destination, with each New York airport's route under `from` |
| January–February totals per airline slightly off (85.0% for 87.5%) | Only per-month results came back, so the model added months itself | `get_city_route_stats` adds `whole_period`: all months together, per route and per airline |
| "16:37 EST" quoted as "4:37 EST" | 24-hour times | Local times are on a 12-hour clock: "4:37 PM EST" |
| No ORD safety reports found | The search did not use the airport filter | Prompt: search with `airport_code` when the question names an airport |
| "Best time to leave Denver" answered from one route | Best hours exist only per route | Prompt: say so and ask for the destination |
| A nonstop better than every connection was left out | — | Prompt: mention the direct route first |
| General claims, "frequently" from one report, safety and flight periods merged, vague questions answered from general knowledge | — | Prompt rules for each |

After the fixes, the accuracy check passed 23 of 23 again (1.8 to 11.9 s per question). The
first run after the fixes missed question 13: the model took the New York on-time rates from
the network tool's direct routes and skipped the combined total. The prompt now says to use
the route statistics tool for on-time questions, and to call both tools when a question asks
about on-time performance and connections.

Known limits: weather impact has no per-airport split, because `vw_weather_impact` has none.
When two Gemini models both return 429 at the same moment, the question fails, and asking
again works.

### Second exploratory test

Five test agents then asked 69 more questions. Again no crashes, no invented report numbers,
and about 40 answers matched independent SQL. They and a review of the answers found these
issues, now fixed:

| Problem | Cause | Fix |
| --- | --- | --- |
| "Nonstop from Boston, January 15–21" counted only January 15 | The model passed start without end, and a date alone means one day | Prompt and tool arguments: always pass both dates for a range, and check the result's period against the question; use the same dates for every tool in one question |
| Answers led with on-time rates when nobody asked (nonstop destinations listed with delays) | The tools returned only on-time figures | Prompt: answer what was asked. Nonstop and connection rows now have airlines and flights per day |
| No way to answer "which flights go from Boston to Washington, and when" | No tool read the schedule | New `get_flight_schedule`: airline, flight number, local departure and arrival, flight time, days flown; the answer gives a summary first and offers the full list |
| "Rank all airlines" showed 10 of 13 without saying so | Default `top_n` of 10 | Prompt: `top_n=30` for "all"; the tool returns `shown`, and the answer says "N of M" |
| A flight in 26 mph wind described as "clear" | The model judged raw readings | `lookup_flight` adds each airport's weather `category` with the rule of `vw_weather_impact` |
| Per-airline totals for New York → Miami added by the model | `whole_period` only covered several months | `whole_period` (and `combined` for days) now also covers several airports in one month, per airline |
| Midway → San Francisco nonstop "100% on time" from 3 flights | No warning for rare routes | Routes flown less than once a day are marked `few_flights`, and the answer says so |
| "5 reports about maintenance errors" | 5 is the search's `top_k`, not a count | Prompt: say the search returns the most relevant reports and cannot count all of them |
| "非常突出", added causes, judging how serious reports are | — | Prompt: no themes or trends from a few reports, in any language; only what reports say; ASRS does not grade severity |
| "-0.6 min delay" | — | Prompt: say "arrived X minutes early on average" |
| Questions the data cannot answer ended at "not available" | — | Prompt: say what is missing, then offer the closest answer (loaded months, nearest of the 30 airports, schedule instead of fares) |

Re-asked on real data, all of these now answer as intended (17 questions plus follow-ups;
schedules, cancellations and first flights checked with SQL). The accuracy check passed 23 of
23 (1.6 to 8.9 s per question). One run before the "same dates for every tool" rule missed
question 13 (the connection used January–February instead of February); after the rule it
passed 4 of 4 re-asks and the full run.

Known limits: weather impact has no per-airport split; Washington means DCA and IAD (BWI is
Baltimore); multi-month best departure hours are per month; schedules are the historical
schedules of the loaded months, not current flights.

## Remaining work

Three items remain on this module; two wait on other modules.

**This module**

- [x] Merge the first version (#24)
- [x] Keep one implementation of `get_route_delay_stats`: `app/tools/route_stats.py` (`cosmos/route_queries.py` removed)
- [x] Route network tool (`query_route_network`), switched on automatically when the graph has data
- [x] Test the route network tool on the real graph. It connects with the Gremlin read-only key (`COSMOS_GREMLIN_KEY`), because Gremlin on Cosmos DB has no Entra ID sign-in
- [x] Make answers faster: about 39 s to about 3 s per question (3 test questions, same answers), mostly by lowering Gemini's thinking level
- [x] Embed questions with the Ollama container in Azure (`EMBEDDING_BASE_URL`): same vectors as local Ollama (cosine 1.0), about 3 s per search once it is warm
- [x] Deploy Streamlit to Azure (see "Moving to the cloud")
- [x] Choose the default LLM: `gemini-3.5-flash-lite`
- [x] Flight lookup (`lookup_flight`) and weather impact (`get_weather_impact`) tools, switched on when `SQL_SERVER` is set
- [x] Read delay causes and best departure hours in the route tools (checked on real data)
- [x] Test the flight and weather tools on the real database (`flightinsight-dev`)
- [ ] Prepare the demo: questions chosen and checked; record a backup video
- [ ] Write up the LLM comparison and the accuracy check in the P4 report

**Depends on other modules**

| Item | Effect on this module | Who |
| --- | --- | --- |
| ~~Add the SQL server's Microsoft Entra admin to the Bicep templates.~~ Done: it's now the `sqlAadAdmin` resource in `infra/core.bicep`, so a redeploy no longer removes it | Resolved | Jinkun Zhao |
| Restrict the Ollama container's ingress (it is public, with no sign-in or IP rules), and keep one replica running on demo day | Deliberately skipped, not done: the Function App (Flex Consumption) and the Streamlit app have no fixed outbound IP to allow, so a real restriction needs a custom VNet. Mitigated instead by the image having no volume -- the model is baked in, so tampering self-heals on the next scale-to-zero (see `docs/architecture.md`'s decisions table). Still true: a cold start adds about a minute to the first question, and `ollamaMinReplicas` should be bumped to 1 before a demo | Jinkun Zhao |
| ~~Install `requirements-app.txt` in CI~~ Done since 2026-12-01 (`.github/workflows/ci.yml`) | Resolved | Jinkun Zhao |

**Open questions for the team**

- Will the prod SQL database `flightinsight` be loaded, or do the app and the Cosmos sync keep
  reading `flightinsight-dev` for the demo?
- Who owns the Power BI dashboards?
- The P2/P3 plans name Airflow, which the ADF master pipeline (`PL_Master_Monthly`) replaced.
  The report should explain the change.
- There is no source for holiday data yet.

## Moving to the cloud

The AI module is being prepared to run fully in Azure. Code that does not need new Azure
resources is written; deploying it waits on infrastructure.

| Part | Runs in | Ready in the repo | Needs in Azure (Jinkun Zhao) |
| --- | --- | --- | --- |
| ASRS download | Azure Functions `/api/asrs/ingest` | Yes; in ADF `PL_ASRS_Month`, which runs inside `PL_Master_Monthly` next to BTS and NOAA (Jinkun Zhao) | Done: pipelines published 2026-12-05; a test run for 202401 succeeded in 47 s (412 reports downloaded to `raw/asrs/202401/`) |
| ASRS embedding | Azure Functions `/api/asrs/embed` | Yes; `PL_ASRS_Month` repeats the call in an Until loop until `done` | Done: in the same test run all 412 reports were already in Cosmos, so 0 were embedded and the loop ended after one call. A month with new reports has not been run in Azure yet |
| Ollama + nomic-embed-text | Azure Container Apps (`ca-fi-ollama`) | **Running**; `app/docker/ollama.Dockerfile` (model built into the image). The Function App and the laptop app (`EMBEDDING_BASE_URL`) use it | Done (Jinkun Zhao). Open: ingress is still public without IP rules (deliberately skipped, see risks table above); it scales to zero (about 1 min cold start) |
| Streamlit + agent | Azure Container Apps (`ca-fi-app`, public URL) | **Done** (Jinkun Zhao, 2026-12-05): deployed with a managed identity, Cosmos NoSQL Data Reader role, Gremlin read-only key and `GOOGLE_API_KEY` from Key Vault, a `db_datareader` user in `flightinsight-dev`, `EMBEDDING_BASE_URL` set to the Ollama container, and sign-in limited to Northeastern accounts (Container Apps built-in Entra ID auth, single-tenant app registration) | — |

The app image was tested on a laptop on 2026-12-05, with short-lived tokens from `az login`
standing in for the managed identity: the ODBC driver loads, the Streamlit server answers, and
the agent answered a flight lookup (Azure SQL), a safety-report question (Cosmos + the Ollama
container) and a connection question (Gremlin) correctly. `az acr build` is blocked on this
subscription, so images are built locally and pushed with `docker push`.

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
- Load a new ASRS export from a laptop: `python scripts/embed_asrs.py <export.csv> --skip-existing` (in Azure, ADF `PL_ASRS_Month` does the same)

## AI assistant: capability status

The assistant now answers route performance (including the best departure hours), airline and
airport delay rankings with delay causes, and safety report questions. The tools for every
other row are built and tested on sample data; they
switch on when the data or database access arrives from other modules.
Flight and route questions use the months loaded in Cosmos (now January–February 2024). Each
row is one example question the final demo should handle.

**Status:** Works = answered correctly in tests on real data · Ready = tool built and tested on
sample data, waiting on data or access · Partial = works with limits.

| # | Feature | Example question | Tool | Status | What is missing | Who needs to do what |
| --- | --- | --- | --- | --- | --- | --- |
| 1a | Route performance | "How on time were Seattle to New York flights in January 2024?" | `get_route_delay_stats` | Works | Tested with Gemini: queries EWR, JFK and LGA, reports a combined total and says which airports were included. | — |
| 1b | Route performance | "What departure time is most on time from Seattle to New York?" | `get_route_delay_stats` | Works | Tested with Gemini on real data: Newark 5, 6 and 12 o'clock, JFK 7, 21 and 23 o'clock, matching `route_summaries` (synced from `vw_route_summary` by Jinkun Zhao). | — |
| 2a | Delay statistics | "Which airline had the most delays in January?" | `get_delay_breakdown` | Works | Accuracy check: Envoy Air, 17.6 min average arrival delay in January 2024, matching the Cosmos documents. | — |
| 2b | Delay statistics | "How much longer are delays on snowy days?" | `get_weather_impact` | Works | Reads `dbo.vw_weather_impact` (Chi Zhang's view) and compares each weather condition with clear weather; tested with Gemini on real data: in January 2024 flights leaving in snow arrived 60.6 min late on average, 53.3 min more than in clear weather; on time 37.08% vs 77.48%; cancelled 10.98%. All 30 airports together (the view has no per-airport split). | — |
| 2c | Delay statistics | "Which airport is the worst for delays, and why?" | `get_delay_breakdown` | Works | Tested with Gemini on real data: Miami in February 2024, 12.6 min, late-arriving aircraft 40.2% and airline 35.0% of delay minutes, matching the documents. | — |
| 3 | Flight lookup | "Was AA 172 late on January 15, 2024? Why?" | `lookup_flight` | Works | Calls `dbo.fn_flight_status` (Chi Zhang, #34). Tested with Gemini on real data: Salt Lake City to Miami, left 106 min and arrived 86 min late, all 86 min caused by the airline, clear weather at both ends. A flight not in the data (AA 100) is reported as not found. Times are shown in each airport's local time with the zone (left Salt Lake City 9:45 AM MST, arrived Miami 4:08 PM EST); the tool converts them from the stored UTC with `zoneinfo` (daylight saving included), so the LLM never converts zones. Checked on all 392,397 flights: the converted scheduled departure equals BTS's local time every time. | — |
| 4a | Route network | "Where can I fly nonstop from Denver?" | `query_route_network` | Works | Tested with Gemini on the real graph: 29 nonstop destinations from Denver in January–February 2024 (Phoenix, Las Vegas and Salt Lake City busiest), matching the Cosmos documents. | — |
| 4b | Route network | "Which airports are the biggest hubs?" | `query_route_network` | Works | Tested with Gemini: Atlanta (22,450 departures in January–February) and Denver (20,408) lead, matching the documents. Hubs are ranked by number of nonstop destinations, then departures. | — |
| 4c | Route network | "How do I connect from Seattle to Miami?" | `query_route_network` | Works | Tested with Gemini: nonstop 71.19% on time, 1.31 min average delay in January–February (matches the documents); best one-stop via Phoenix, 70.61% chance both legs are on time. | — |
| 5 | Safety reports | "What risks do crews report when flights are delayed?" | `search_safety_reports` | Works | 1,291 ASRS reports (January–March 2024) with vectors. Airport filters match few reports because ASRS removes most airport names. | — |
| 6 | Combined question | "Was Seattle to New York on time in January, and is there a better connection?" | several tools in one answer | Works | Tested with Gemini: route stats (79.56%, 6.3 min) and one-stop connections in one answer, ending with a fair comparison with nonstop. | — |
| 7 | City name → airport code | "Seattle" → `SEA`, "New York" → EWR, JFK, LGA | `app/names.py` + prompt | Works | The 30 airports and their cities are in the prompt; the route tool accepts city names. | — |
| 8 | Time expressions | "January", "winter", "January to March", "January 5 to 10" → a date range | LLM + prompt + `app/tools/period.py` | Works | "January to March" became 202401–202403 in tests. Days are passed as dates, never widened to whole months: route statistics, delay rankings, weather impact and the route network are recounted for exactly those days from Azure SQL (accuracy check questions 17–21). A range that runs past the loaded data says which dates were counted. Safety reports stay monthly: ASRS records only the month. | — |
| 9 | Answers only from data | Every number comes from a tool result | Prompt rules | Works | Accuracy check: 23/23 with `gemini-3.5-flash-lite`. LLM comparison: Gemini 6/6, local qwen2.5:7b 5/6. | — |
| 10 | Explain out-of-scope questions | "On-time rate in July 2024?", "Tomorrow's flights?", "Ticket prices?" | Prompt rules + live coverage | Works | The loaded months are read from Cosmos at start-up, so the answer names what is actually available. | — |
| 11 | Show evidence | Tool calls and cited reports shown in the UI | Streamlit UI | Works | Cited reports appear as cards (ACN, month, aircraft, synopsis); tool calls and raw results are one click away. | — |
| 12 | Follow-up questions | "What about February?" after a route question | Agent history | Works | Tested with Gemini: the follow-up kept the same route and switched the month. | — |
| 13 | Flight schedule | "What flights go from Boston to Washington Reagan between January 15 and 21?" | `get_flight_schedule` | Works | Checked with SQL: 181 flights (about 26 a day) by JetBlue, Republic and American, first 5:40 AM EST, last 9:09 PM EST; the full list of 31 flights on request. Historical schedules only. | — |

### Summary

| Status | Rows |
| --- | --- |
| Works | all rows: 1a–1b, 2a–2c, 3, 4a–4c, 5–13 |

Every row now works on real data. Limits to mention in the demo: route and flight data cover
January–February 2024, all between the 30 busiest US airports; the route network adds the two
months together; weather impact is for all 30 airports together.
