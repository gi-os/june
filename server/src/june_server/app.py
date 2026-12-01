"""The FastAPI app."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI

from . import CONTRACT_VERSION, __version__, errors, routes
from .config import Settings, load_settings
from .devices import Devices
from .state import State
from .uploads import Uploads


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.june.tasks.start()
        yield
        await app.state.june.tasks.stop()

    app = FastAPI(
        title="June",
        summary=f"June's home server. Implements API contract v{CONTRACT_VERSION} with sample data.",
        version=__version__,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.devices = Devices(settings.server.data_dir, settings.pair_code)
    app.state.uploads = Uploads(settings.server.data_dir)
    app.state.june = State(settings, app.state.uploads)

    errors.install(app)
    app.include_router(routes.open_router)
    app.include_router(routes.router)
    app.include_router(routes.socket_router)
    return app
