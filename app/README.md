# app/

LangChain agent (`agent/`) and Streamlit chat UI (`ui/`), plus the chatbot tools.

Status, data coverage and the LLM comparison: [docs/ai-vector-search-progress.md](../docs/ai-vector-search-progress.md).

## Run the chat

```bash
pip install -r requirements-dev.txt -r functions/requirements.txt -r requirements-app.txt
ollama pull nomic-embed-text      # embeddings, unless EMBEDDING_BASE_URL is set (below)
ollama pull qwen2.5:7b            # only for the local chat model
az login                          # Cosmos access (or set COSMOS_NOSQL_KEY)
streamlit run app/ui/streamlit_app.py
```

`.env` needs `COSMOS_NOSQL_ENDPOINT`, and for Gemini `GOOGLE_API_KEY` and `GEMINI_MODEL`
(see `.env.example`). The sidebar switches between Gemini and the local Ollama model; each answer
shows the tool calls, their arguments and results, and the time taken.

**Embeddings in Azure:** set `EMBEDDING_BASE_URL=https://<fqdn>` in `.env` to embed questions with
the Ollama container in Azure (`ca-fi-ollama`, same `nomic-embed-text` model, identical vectors),
so local Ollama is needed only for the local chat model. Get the address with
`az containerapp show -g rg-flightinsight-core -n ca-fi-ollama --query properties.configuration.ingress.fqdn -o tsv`. The container scales to zero: the first question after it has been idle waits
about a minute while it starts.

From Python:

```python
from app.agent.agent import ask, build_agent

answer = ask(build_agent("gemini"), "How on time was ATL to ORD in January 2024?")
answer.text, answer.tool_calls, answer.seconds
```

`scripts/compare_llms.py` asks both models the same questions and writes a markdown table
(time, whether the right tools were called, answers) to `data/llm_comparison.md`.

| Tool | File | Data source | Status |
|---|---|---|---|
| `search_safety_reports(query, filters, top_k)` | `tools/safety_search.py` | Cosmos `asrs_reports` vector search | Done |
| `get_route_delay_stats(origin, dest, start_month, end_month)` | `tools/route_stats.py` | Cosmos `route_summaries` | Done. The team's NoSQL route query (replaces `cosmos/route_queries.py`); the agent's version (`get_city_route_stats(origin, dest, start, end)`) also takes city names, combines a city's airports and answers any dates |
| `get_delay_breakdown(by, start, end, metric, order, top_n)` | `tools/delay_breakdown.py` | Cosmos `route_summaries`; Azure SQL `dbo.vw_flights` for other dates | Done. Ranks airlines or airports, flight-weighted |
| `query_route_network(kind, origin, dest, top_n, start, end)` | `tools/route_network.py` | Cosmos Gremlin `route_network`; route numbers recounted for the dates asked; airlines from Azure SQL `dbo.vw_flights` | Done: nonstop destinations, hubs, one-stop connections. Each route row also has its airlines and flights per day (left out, with a note, when SQL cannot be read), and `few_flights` when it was flown less than once a day. Included in the agent only when the graph is reachable and has data (needs `COSMOS_GREMLIN_ENDPOINT` and `COSMOS_GREMLIN_KEY`; the read-only key is enough). Answers name the period the graph covers |
| `lookup_flight(airline, flight_number, flight_date)` | `tools/flight_lookup.py` | Azure SQL `dbo.fn_flight_status` | Done, tested with a fake database. Times come back in each airport's local time with the zone on a 12-hour clock, e.g. `9:45 AM MST` (`names.local_time`), never UTC. Each airport's weather has a `category` by the rule of `vw_weather_impact` (26 mph wind is "High wind"). Included in the agent only when `SQL_SERVER` is set (see below) |
| `get_weather_impact(start, end)` | `tools/weather_impact.py` | Azure SQL `dbo.vw_weather_impact`; `dbo.vw_flights` for other dates | Done, tested with a fake database. Same switch as `lookup_flight` |
| `get_flight_schedule(origin, dest, start, end, airline)` | `tools/schedule.py` | Azure SQL `dbo.vw_flights` | Done. Which flights flew a route: airline, flight number, scheduled local departure and arrival (`+1 day` for overnight), flight time and days flown, plus a summary (flights per day, airlines, first and last departure). Historical schedules of the loaded dates, not current flights. Same switch as `lookup_flight` |

**Dates.** `start` and `end` take a date (`2024-01-05`) or a month (`202401`); see
`tools/period.py`. Whole months are read from the monthly Cosmos documents (fast, and SQL can
stay paused). Any other range is added up from the flight rows in Azure SQL
(`tools/flight_stats.py`) with the same definitions (on time = under 15 minutes late, rates
weighted by completed flights), so "January 5 to 10" never gets January's numbers. Without
`SQL_SERVER` only whole months can be answered.

`names.py` lists the 30 airports (with cities) and airline names. `agent/coverage.py` reads the
loaded months from Cosmos when the agent starts, so the prompt always names the right months.

`asrs/` holds the ASRS pieces shared by the search tool and `scripts/embed_asrs.py`:
CSV parsing (`parse.py`), Ollama embeddings (`embeddings.py`) and the Cosmos container (`store.py`).

## Flight lookup (Azure SQL)

`lookup_flight` calls `dbo.fn_flight_status` and `get_weather_impact` reads
`dbo.vw_weather_impact`. Both connect through `app/sql.py`, which signs in with your `az login`
account (in Azure: the app's managed identity), so no password is stored. Setup on a Mac:

```bash
brew tap microsoft/mssql-release https://github.com/Microsoft/homebrew-mssql-release
brew install unixodbc msodbcsql18
```

Then set `SQL_SERVER` and `SQL_DATABASE` in `.env`. The flight data is in `flightinsight-dev` for
now (the prod database `flightinsight` has no flights yet), so use `SQL_DATABASE=flightinsight-dev`.

- **Database access:** your account needs a `db_datareader` user in the database, or must be the
  server's Microsoft Entra admin (Jinkun Zhao, set in `infra/core.bicep`). Ask the admin to run
  `CREATE USER [you@northeastern.edu] FROM EXTERNAL PROVIDER; ALTER ROLE db_datareader ADD MEMBER [you@northeastern.edu];`
  against the database.
- **Firewall:** your IP needs a rule on the SQL server: Azure portal → SQL server → Networking →
  Add your client IPv4 address → Save. Your IP changes when you change networks (home, campus),
  so add a new rule then. A "Client with IP address ... is not allowed" error means this.
- **Paused database:** the database pauses when idle; the first lookup after a pause takes about
  a minute.

## search_safety_reports

```python
from app.tools.safety_search import search_safety_reports

search_safety_reports(
    "What risks do crews report when rushed by delays?",
    filters={"start_month": 202401, "end_month": 202403, "airport_code": "ORD"},
    top_k=5,
)
```

Filters (all optional): `month_key`, `start_month`, `end_month`, `airport_code`, `aircraft_family`
(`B737`, `A320`, `CRJ`, `ERJ`, `DHC8`, `MD80`). Unknown filter names raise `ValueError`.
Each result has the report fields plus `similarity` (cosine; higher is more similar).
The question is embedded with the same Ollama model as the reports, at `EMBEDDING_BASE_URL` (the
Azure container) or local Ollama.
