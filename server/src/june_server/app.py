"""The FastAPI app."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI

from . import CONTRACT_VERSION, __version__, connector_page, errors, pair_page, routes
from .config import Settings, load_settings
from .connect import Connect
from .devices import Devices
from .probe import Probes
from .state import State
from .uploads import Uploads


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.june.start()
        async with app.state.connect.running():
            yield
        await app.state.june.stop()

    docs = settings.server.docs
    app = FastAPI(
        title="June",
        summary=f"June's home server. Implements API contract v{CONTRACT_VERSION} with sample data.",
        version=__version__,
        lifespan=lifespan,
        docs_url="/docs" if docs else None,
        redoc_url="/redoc" if docs else None,
        openapi_url="/openapi.json" if docs else None,
    )
    app.state.settings = settings
    app.state.devices = Devices(settings.server.data_dir, settings.pair_code)
    app.state.probes = Probes(settings)
    app.state.uploads = Uploads(settings.server.data_dir)
    app.state.june = State(settings, app.state.uploads)
    app.state.devices.on_revoke = app.state.june.notifier.store.unregister  # unpairing drops the phone's push token
    app.state.june.notifier.paired = app.state.devices.paired  # and a phone removed some other way is never pushed to
    app.state.june.notifier.digest_of = app.state.devices.digest_of
    # June as an MCP server at /mcp (outside /v1), with its own sign-in under /oauth.
    app.state.connect = Connect(settings, app.state.june, app.state.devices)

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> dict:
        """For the container's health check: the server is up. Says nothing else."""
        return {"ok": True}

    errors.install(app)
    app.include_router(pair_page.router)
    app.include_router(connector_page.router)
    app.include_router(app.state.june.inbox.router())  # the page where a mail account is added
    app.include_router(routes.open_router)
    app.include_router(routes.router)
    app.include_router(routes.socket_router)
    app.router.routes.extend(app.state.connect.routes())
    return app
