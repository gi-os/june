# June's home server, for the always-on machine.
#
# Build from this folder:   docker build -t june-server .
# Run it with the compose file in deploy/, which mounts the config and the data.

FROM python:3.12-slim

# Git backs the wiki; Playwright's driver uses libatomic.
RUN apt-get update \
    && apt-get install -y --no-install-recommends git libatomic1 \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir uv

# The code and its locked dependencies.
WORKDIR /opt/june/server
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
RUN uv sync --frozen --no-dev --no-cache
ENV PATH="/opt/june/server/.venv/bin:$PATH"
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/june/browsers
RUN playwright install --with-deps --only-shell chromium \
    && chmod -R a+rX "$PLAYWRIGHT_BROWSERS_PATH"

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

CMD ["june-server", "--host", "0.0.0.0"]
