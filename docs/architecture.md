# Architecture

## Data flow

```mermaid
flowchart TB
  subgraph Sources
    BTS[BTS On-Time CSV]
    NOAA[NOAA LCD hourly + daily]
    REF[OurAirports + Census]
    ASRS[NASA ASRS export]
  end

  subgraph rg["rg-flightinsight-core (one subscription)"]
    ADF[Data Factory<br/>orchestration]
    FN[Azure Functions<br/>Python ETL]
    OLLAMA[Container App<br/>Ollama embeddings]
    LAKE[(Data Lake<br/>raw / clean)]
    SQL[(Azure SQL · Canada Central<br/>staging → star schema → views)]
    KV[Key Vault]
    DOCS[(Cosmos NoSQL · free tier<br/>route_summaries · asrs_reports + vectors)]
    G[(Cosmos Gremlin · serverless<br/>route_network)]
  end

  BI[Power BI]
  BOT[LangChain + Streamlit<br/>later]

  BTS & NOAA & REF & ASRS --> FN
  ADF -- calls --> FN
  FN --> LAKE --> FN --> SQL
  ADF -- stored procedures --> SQL
  ADF -- copy vw_route_summary --> DOCS
  FN -- graph/load --> G
  FN -- asrs/embed --> OLLAMA
  FN -- asrs/embed --> DOCS
  SQL --> BI
  DOCS & G --> BOT
  KV -. secrets .- FN & ADF
```

## Monthly pipeline (one ADF run per month_key)

1. `bts/ingest`, `noaa/ingest`, `asrs/ingest` (Functions, parallel) — download to `raw/`;
   BTS/NOAA also clean + UTC + validate to `clean/`
2. Copy activities (ADF, not Functions) — delete-and-reload the month in SQL staging
3. Stored Procedure activities — staging → dimensions → facts → `agg_route_monthly`
4. Copy activity — `vw_route_summary` → Cosmos `route_summaries`
5. `graph/load` (Function) — yearly route edges → Gremlin
6. `asrs/embed` (Function, in a loop) — embed the month's ASRS reports with Ollama and upsert
   into Cosmos `asrs_reports`, repeated until its response says `"done": true`
   (`PL_ASRS_Month`'s `Until` activity), since one call only embeds one batch
7. Every step writes to `etl_load_log`; bad rows go to `stg_rejected`

## Decisions (changes from the P2 design)

| Decision | Why |
|---|---|
| ADF + Azure Functions instead of local Airflow | Fully cloud-hosted and deployable by CI/CD; no always-on Airflow server to pay for; the data is a 2024 backfill so orchestration needs are light |
| Data Lake landing zone (`raw` / `clean`) | Re-runs don't re-download; raw files are kept for audit |
| Each `ingest` / `load` is a separate Function call | The ADF Azure Function activity times out at about 230 s |
| All resources in one subscription and resource group | One GitHub environment and one OIDC identity; services authorize each other with managed identities, no cross-subscription keys |
| Cosmos NoSQL on the free tier, Gremlin serverless | Only one free-tier Cosmos account is allowed per subscription; NoSQL is used most, the graph is loaded once a year and queried lightly |
| Azure SQL in Canada Central, everything else in West US 2 | The subscription may only use five regions, and SQL provisioning is restricted in West US 2; cross-region latency is irrelevant for batch ETL |
| Two SQL databases: `flightinsight` (prod) and `flightinsight-dev` | Free; experiments in dev can't break the pipeline; prod changes only via `main` |
| No local databases or Docker | Everyone works against the same cloud state; the SQL project is validated in CI without a database |
| SQL Database Project (declarative) instead of migration scripts | The repo always shows each table's current shape; CI catches broken references; data-loss changes are blocked |
| Cosmos NoSQL throughput hard-capped at 1000 RU/s | Stays inside the free tier |
| ADF published via GitHub Actions (`deploy-adf.yml`), not ADF Studio's manual Publish button | Same ARM template either way; running it through CI/CD means no `adf_publish` branch to babysit and no dependency on one person having ADF Studio open |
| One `PL_Master_Monthly` pipeline chaining ingest → load → `cosmos/sync` (+ `PL_ASRS_Month` in parallel), triggered manually per month | The data is a historical backfill with no fixed monthly cadence yet; a schedule trigger can be added later once runs are no longer ad hoc |
| ASRS embeddings run through ADF + a Container App (Ollama), not a one-off laptop script | Keeps the backfill reproducible and triggerable the same way as every other source, instead of depending on one person's machine |
| Ollama in a Container App with external ingress, admin-credential ACR pull | The Function App isn't in the same Container Apps environment, so a private-only setup needs a custom VNet; Ollama only serves embeddings (no sensitive data), so that's deferred. Admin credentials, not managed identity, because this subscription's default "Express" Container Apps environment currently can't authenticate a registry pull at all (neither works) until the environment is switched to `WorkloadProfiles` mode |
