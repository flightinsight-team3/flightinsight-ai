# Streamlit chat UI + LangChain agent. Build from the repository root:
#   docker build -f app/docker/app.Dockerfile -t flightinsight-app .
# Settings come from environment variables at run time (never baked into the image):
# COSMOS_NOSQL_ENDPOINT, GOOGLE_API_KEY, OLLAMA_BASE_URL, ... (see .env.example).
# In Azure, Cosmos and Azure SQL access use the container's managed identity
# (DefaultAzureCredential); the identity needs a db_datareader user in the database.
# Must be built for linux/amd64 (Container Apps): on an Apple Silicon Mac add
# --platform linux/amd64. az acr build is blocked on this subscription, so build locally and
# docker push to the registry (see infra/containerapps.bicep).
FROM python:3.13-slim

# Microsoft ODBC Driver 18 for SQL Server, for the flight lookup and weather tools (pyodbc).
# ACCEPT_EULA accepts the driver's license, as `brew install msodbcsql18` does on a Mac.
# packages-microsoft-prod.deb adds Microsoft's repository with its current signing key.
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl ca-certificates \
    && . /etc/os-release \
    && curl -fsSL -o /tmp/packages-microsoft-prod.deb \
       "https://packages.microsoft.com/config/debian/${VERSION_ID}/packages-microsoft-prod.deb" \
    && dpkg -i /tmp/packages-microsoft-prod.deb \
    && rm /tmp/packages-microsoft-prod.deb \
    && apt-get update \
    && ACCEPT_EULA=Y apt-get install -y --no-install-recommends msodbcsql18 unixodbc libgssapi-krb5-2 \
    && apt-get purge -y --auto-remove curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /srv
COPY requirements-app.txt .
RUN pip install --no-cache-dir -r requirements-app.txt

COPY app/ app/
# ASRS parsing and embeddings are shared with the Function App (see app/__init__.py).
COPY functions/etl/ functions/etl/
RUN useradd --create-home flightinsight
USER flightinsight

ENV PYTHONUNBUFFERED=1
EXPOSE 8501
CMD ["streamlit", "run", "app/ui/streamlit_app.py", "--server.port=8501", \
     "--server.address=0.0.0.0", "--server.headless=true", "--browser.gatherUsageStats=false"]
