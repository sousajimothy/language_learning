# Practice API + phone app (issue #68).  Built on the Raspberry Pi (arm64)
# by `docker compose up -d --build`; see docs/PI_HOSTING.md.
#
# Only the engine (german_pipeline/), the phone app (phone_app/) and the
# word-trees app files go in the image (.dockerignore keeps out .env,
# output/, data/ and the rest).
# The database is not in the image: it is mounted at /data.
FROM python:3.11-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# tzdata: "today" is the learner's local day (daily plan, due dates); TZ is
# set in compose.yaml.
RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /srv/app
COPY requirements-api.txt .
RUN pip install -r requirements-api.txt

COPY german_pipeline/ german_pipeline/
COPY phone_app/ phone_app/
# The Wortbäume app, served inside the phone app at /app/trees/ (issue #36).
COPY word_trees/index.html word_trees/app.js word_trees/styles.css word_trees/data.js word_trees/
COPY word_trees/audio/ word_trees/audio/

ARG GIT_COMMIT=unknown
ENV GERMAN_PIPELINE_DB=/data/german.db \
    APP_COMMIT=${GIT_COMMIT}

# Overridden by compose.yaml (`user:`) so files in /data belong to the Pi user.
USER 1000:1000
EXPOSE 8000

# /health returns 503 when the DB is missing or unreadable; urlopen raises
# on any non-2xx reply, so the container turns unhealthy.
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --start-interval=2s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)"]

# --proxy-headers: Tailscale Serve terminates HTTPS in front of the port.
CMD ["uvicorn", "german_pipeline.api:app", "--host", "0.0.0.0", "--port", "8000", \
     "--proxy-headers", "--forwarded-allow-ips", "*"]
