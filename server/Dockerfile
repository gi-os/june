# June's home server, for the always-on machine.
#
# Build from this folder:   docker build -t june-server .
# Run it with the compose file in deploy/, which mounts the config and the data.

# Pinned by digest, so a rebuild gets the same base image and a changed tag can't slip in. To update it:
# pull python:3.12-slim, read its digest (docker buildx imagetools inspect python:3.12-slim), and replace it here.
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

# git: the wiki is a git repository, and the server runs the git command. libatomic1: Playwright's driver.
RUN apt-get update \
    && apt-get install -y --no-install-recommends git libatomic1 \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir uv

# The code and its locked dependencies.
WORKDIR /opt/june/server
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
# The wheel packages these three files (see force-include in pyproject.toml), so they must be here before uv sync.
COPY docs/models.json ./docs/models.json
COPY evals/bakeoff.py evals/bakeoff_tasks.json ./evals/
RUN uv sync --frozen --no-dev --no-cache
ENV PATH="/opt/june/server/.venv/bin:$PATH"

# June's browser: a headless Chromium and the system libraries it needs, where the june user can read it.
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/playwright
RUN playwright install --with-deps --only-shell chromium \
    && chmod -R a+rX "$PLAYWRIGHT_BROWSERS_PATH" \
    && rm -rf /var/lib/apt/lists/*

# The server runs here as an ordinary user. It finds config/june.local.toml in
# this folder, and keeps its data in data/. Both are mounted from the host.
RUN useradd --create-home --uid 1000 june \
    && mkdir -p /srv/june/config /srv/june/data \
    && chown -R june /srv/june
USER june
WORKDIR /srv/june
VOLUME /srv/june/data

EXPOSE 8787
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8787/healthz', timeout=3)"

# Inside the container the server listens on every interface, so Docker can reach it. What can reach it from
# outside is set by `ports:` in the compose file, which publishes it on this machine only.
CMD ["june-server", "--host", "0.0.0.0"]
