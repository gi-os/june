"""One module per section of docs/api.md."""

from fastapi import APIRouter, Depends

from ..deps import require_device
from . import activity, app_packages, apps, autonomy, boards, browser, call, chat, connector_accounts, days, desk, devices, drafts_folder, gate, grants, jobs, learned, meetings, notifications, pairing, phone, pinned, privacy, proposals, setup, stream, today, uploads, web, wiki

# Pairing is how a device gets its token, so it is the one open route. The web client's routes check its session
# themselves (contract 0.11): a browser signing in again has none yet.
open_router = APIRouter(prefix="/v1")
open_router.include_router(pairing.open_router)
open_router.include_router(web.router)
# The pinned texts check the device token themselves and decide by its scope (see routes/pinned.py): an ``mcp`` or
# ``read`` device may ask to change them, and ``require_device`` would turn those tokens away.
open_router.include_router(pinned.router)

# Everything else needs `Authorization: Bearer <device token>`.
router = APIRouter(prefix="/v1", dependencies=[Depends(require_device)])
# app_packages before the 0.9 apps router: its /apps/catalog and /apps/install must not be taken for an app id.
for module in (pairing, devices, uploads, setup, connector_accounts, today, proposals, drafts_folder, grants, autonomy, gate, app_packages, jobs, days, chat, wiki, boards, learned, desk, privacy, meetings, browser, notifications, activity, phone, stream, apps):
    router.include_router(module.router)

# WebSockets check the token themselves, during the handshake.
socket_router = APIRouter(prefix="/v1")
socket_router.include_router(call.router)
socket_router.include_router(browser.socket_router)
