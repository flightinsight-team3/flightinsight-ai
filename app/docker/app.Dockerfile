# Streamlit chat UI + LangChain agent. Build from the repository root:
#   docker build -f app/docker/app.Dockerfile -t flightinsight-app .
# Settings come from environment variables at run time (never baked into the image):
# COSMOS_NOSQL_ENDPOINT, GOOGLE_API_KEY, OLLAMA_BASE_URL, ... (see .env.example).
# In Azure, Cosmos access uses the container's managed identity (DefaultAzureCredential).
FROM python:3.13-slim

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
