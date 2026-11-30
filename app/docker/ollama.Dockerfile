# Embedding service for the cloud: Ollama with nomic-embed-text built into the image, so a
# cold start (Container Apps scaled to zero) does not have to download the model.
# Must stay the same model as the one that embedded the ASRS reports in Cosmos.
FROM ollama/ollama:0.40.16

RUN ollama serve & pid=$!; \
    for i in $(seq 1 30); do ollama list >/dev/null 2>&1 && break; sleep 1; done; \
    ollama pull nomic-embed-text && kill $pid

# Keep the model loaded between requests instead of reloading it each time.
ENV OLLAMA_KEEP_ALIVE=30m
EXPOSE 11434
