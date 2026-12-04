"""The FastAPI app."""

from __future__ import annotations

import dataclasses
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from . import CONTRACT_VERSION, __version__, connector_page, errors, hardening, pair_page, routes, signing, waiting
from .token_first import TokenBeforeBody
from .config import Settings, load_settings
from .connect import Connect
from .autonomy import AutonomyService
from .brain_watch import CARD_ID
from .devices import Devices, RemovalNotSaved
from .gate_service import GateService
from .gate_view import gate_view
from .models import dump
from .probe import Probes
from .push import Note
from .redact import install_access_path_only, install_log_redaction
from .sentinel import Sentinel
from .state import State
from .streams import Holds
from .uploads import Uploads
from .web import client as web_client
from .web.sessions import Sessions as WebSessions

log = logging.getLogger("june.app")


def create_app(settings: Settings | None = None) -> FastAPI:
    install_log_redaction()  # before anything logs: no log line carries a code, a key or a card number
    settings = settings or load_settings()
    if (settings.server.public_url.strip() or settings.server.connect_url.strip()) and settings.server.docs:
        # A server with a public address (the phone's, or the Claude app's tunnel) shows no API docs or schema,
        # whatever [server] docs says.
        settings = dataclasses.replace(settings, server=dataclasses.replace(settings.server, docs=False))
    for finding in hardening.check_settings(settings):
        if finding.level != "ok":
            log.warning("%s%s", finding.what, f" {finding.fix}" if finding.fix else "")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.june.start()
        async with app.state.connect.running():
            yield
        await app.state.june.stop()

    docs = settings.server.docs
    app = FastAPI(
        title="June",
        summary=f"June's home server. Implements API contract v{CONTRACT_VERSION}" + (" with sample data." if settings.source is None else "."),
        version=__version__,
        lifespan=lifespan,
        docs_url="/docs" if docs else None,
        redoc_url="/redoc" if docs else None,
        openapi_url="/openapi.json" if docs else None,
    )
    app.state.settings = settings
    app.state.devices = Devices(settings.server.data_dir, settings.pair_code)
    app.state.web_sessions = WebSessions(settings.server.data_dir)  # browsers' sign-ins (contract 0.11)
    app.state.probes = Probes(settings)
    app.state.uploads = Uploads(settings.server.data_dir)
    # The Sentinel, made once: every action June takes passes it (gate.py). The proposals' own total
    # of today's approved costs counts towards the caps as well as the audit log's.
    app.state.sentinel = Sentinel.from_settings(settings, external_spent=lambda: app.state.june.proposals.spent_today())
    app.state.june = State(settings, app.state.uploads, sentinel=app.state.sentinel)
    app.state.devices.on_revoke = app.state.june.notifier.store.unregister  # unpairing drops the phone's push token
    app.state.streams = Holds()  # what each device holds open (streams.py)

    def told(name: str, count: int, device_id: str) -> None:
        """What June Did says which standing OKs ended, since something that used to run quietly will ask again."""
        if count:
            app.state.june.activity.record(
                "removed", f"Removed {name}", detail=f"{count} standing {'OK' if count == 1 else 'OKs'} it gave {'has' if count == 1 else 'have'} ended.",
                key=f"device-removed:{device_id}",
            )

    def withdraw_requests(device_id: str) -> None:
        """The owner's request to approve a device is over when the device is: removed, approved at the terminal, or its
        wait ended. The request's id carries the device's (``signing.ask_to_let_in``)."""
        for proposal in app.state.june.proposals.all("waiting"):
            if proposal.id.startswith(f"prop_{device_id}_"):
                app.state.june.proposals.expire(proposal.id)

    def device_removed(device_id: str, name: str) -> None:
        """The one place a removed device's holdings end, whichever way it was removed (here, by id, from the terminal,
        or the phone forgetting itself). A new thing a device can hold is ended here."""
        app.state.streams.end_device(device_id)  # event streams and sockets
        app.state.june.meetings.hold_for_device(device_id, name)  # a recording it sent in full waits for the owner (a card)
        told(name, app.state.june.grants.end_device(device_id), device_id)  # what it approved for more than one action
        app.state.web_sessions.end_device(device_id)  # a browser's sign-ins
        withdraw_requests(device_id)  # its request on the owner's phones

    app.state.devices.on_removed = device_removed
    app.state.devices.cookies_of = app.state.web_sessions.digests_of  # a browser is told what happened by its cookie
    app.state.devices.on_event = lambda event, record, by: signing.device_event(app.state.sentinel, event, record, by)

    def expire_waiting(record: dict) -> bool:
        """A device that waits, looked at: when its wait ran out unanswered it is removed (``revoke_id``, the one removal,
        so its streams, grants and sign-ins end as for any other), what happened to it is remembered to say so when it
        comes back, and What June Did says so, with nothing to undo. True if it was removed."""
        why = signing.ran_out(app.state.june.proposals, record)
        if not why:
            return False
        try:
            removed = app.state.devices.revoke_id(record["id"], because="expired")
        except RemovalNotSaved:  # gone from memory, so its token is refused; the removal has said it could not be saved
            removed = record
        if removed is None:
            return False  # someone removed it first
        name = signing.plain_name(record["device_name"])  # a stranger's text: only inside these words, cut and plain
        who = f"A device named '{name}'" if name else "A device"
        within = "an hour" if record["held"] else "a day"
        title = f"{who} wasn't approved within {within} and was removed" if why == "time" else f"{who} was removed because June restarted before it was approved"
        app.state.june.activity.record("removed", title, on_her_own=True, key=f"device-expired:{record['id']}")
        return True

    def sweep_waiting() -> None:
        """Every device that waits, looked at, for the ones that nobody asks about: no stream, no call. Then the requests on
        the owner's phones whose device doesn't wait on them any more (approved or removed at the terminal)."""
        for record in app.state.devices.records():
            if record["held"] or (record["scope"] == "app" and not record["let_in"]):
                expire_waiting(record)
        here = {record["id"]: record for record in app.state.devices.records()}
        for proposal in app.state.june.proposals.all("waiting"):
            if proposal.id.startswith("prop_dev_"):
                owner = here.get("dev_" + proposal.id.removeprefix("prop_dev_").rsplit("_", 1)[0])
                if owner is None or owner.get("waiting_on") != proposal.id:
                    app.state.june.proposals.expire(proposal.id)

    app.state.devices.check_waiting = expire_waiting  # on use of its token
    app.state.june.sweep_devices = sweep_waiting  # and on every look of the schedule (schedule.py)
    sweep_waiting()  # what ran out while the server was off
    # Removed while the server was off (june devices revoke): its grants end now.
    app.state.june.grants.device_here = lambda device_id: app.state.devices.digest_of(device_id) is not None
    app.state.june.meetings.device_here = lambda device_id: app.state.devices.digest_of(device_id) is not None  # a recording from a device removed while it was joined or the server was off is held
    for stale, count in app.state.june.grants.end_unless(lambda device_id: app.state.devices.digest_of(device_id) is not None).items():
        told("a device removed earlier", count, stale)
    # An approval from a removed device that hasn't started doesn't run.
    app.state.june.proposals.device_here = lambda device_id: app.state.devices.digest_of(device_id) is not None
    app.state.devices.note = lambda *what: app.state.june.gate.sentinel.admin(*what)  # a new device, one let in, one removed: the gate's log
    app.state.june.notifier.paired = app.state.devices.paired  # and a phone removed some other way is never pushed to
    app.state.june.notifier.digest_of = app.state.devices.digest_of
    # One way to write a change that matters (saving.py), for each store that writes one: a failed write is a 503 that says so,
    # never a 200 or a 500, and what took power away is tried again until it is saved.
    app.state.saver = app.state.june.saver
    for store in (
        app.state.sentinel, app.state.sentinel.autonomy, app.state.devices, app.state.devices.moving, app.state.june.privacy,
        app.state.june.grants, app.state.june.notifier.store,
    ):
        if store is not None:
            store.saver = app.state.saver
    app.state.june.notifier.signs = app.state.devices.signs_by_digest  # a phone that doesn't sign can't approve a card raised after outside text from its lock screen
    # The one service for changing how much June does on her own. It keeps the request a looser change waits on, so it is made
    # here, once, and never by a request: two first requests at the same moment would each make one.
    if app.state.sentinel.autonomy is not None:
        app.state.autonomy_service = AutonomyService(
            app.state.sentinel.autonomy, app.state.sentinel, app.state.devices, app.state.june.proposals, app.state.june.settings,
        )
    # The gate's two writes, made here once (a request never makes one), and told to the stream: the Sentinel says when a pause or a
    # resume happens, whoever makes it, and every open stream looks at the gate now and then for what another process changed.
    gate_service = app.state.gate_service = GateService(
        app.state.sentinel, app.state.june.proposals,
        lambda: gate_view(app.state.sentinel, app.state.devices, settings.actions.currency), tell=app.state.june.today.gate_changed,
    )
    app.state.sentinel.on_change = gate_service.changed
    app.state.june.today.gate_look = lambda: dump(gate_service.view())
    app.state.june.brain_watch.status = app.state.probes  # one story about the model box: the watch's looks feed /status
    app.state.june.brain_watch.on_news = lambda key, title, body: app.state.june.notifier.notify(  # and a push when it is gone or back
        Note(kind="needs_you", key=f"brain:{key}", title=title, body=body, link="june://chat", card_id=CARD_ID)
    )
    app.state.june.phone.devices = app.state.devices  # who is paired: a task is asked of a device that still is
    # June as an MCP server at /mcp (outside /v1), with its own sign-in under /oauth.
    app.state.connect = Connect(settings, app.state.june, app.state.devices)

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> dict:
        """For the container's health check: the server is up. Says nothing else."""
        return {"ok": True}

    errors.install(app)
    app.add_middleware(TokenBeforeBody)  # the token is judged from the headers, before any of the body is read
    install_access_path_only()  # an access line holds the path, never the query string
    app.include_router(pair_page.router)
    app.include_router(web_client.router)  # the web client's files, at /web/
    app.include_router(connector_page.router)
    app.include_router(app.state.june.inbox.router())  # the page where a mail account is added
    app.include_router(routes.open_router)
    app.include_router(routes.router)
    app.include_router(routes.socket_router)
    app.router.routes.extend(app.state.connect.routes())
    app.add_middleware(waiting.Waiting)  # a device that waits for the owner's OK gets nothing, on any route, stream or socket
    return app
