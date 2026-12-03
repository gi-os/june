"""Connectors: accounts, read only and sign-in (contract 0.11).

Served now, and left out of the OpenAPI schema until contract 0.11 (PR 139) is on main and lists them
(tests/test_contract_doc.py checks the schema against docs/api.md). Then drop ``include_in_schema``.
"""

from fastapi import APIRouter, Depends, Request, Response
from starlette.concurrency import run_in_threadpool

from ..deps import bearer_token, get_state
from ..errors import ApiError, not_found
from ..models import (
    AccountBody,
    AccountPatch,
    ConnectorAccount,
    ConnectorMode,
    OAuthCallbackBody,
    Model,
    Proposal,
    Source,
    SourcePatch,
)
from ..pair_page import base_address
from ..state import State

router = APIRouter(tags=["Setup"], include_in_schema=False)


class AccountResult(Model):
    account: ConnectorAccount
    next: str | None = None
    url: str | None = None
    proposal: Proposal | None = None


class SourceChange(Model):
    source: Source
    proposal: Proposal | None = None


def _base(state: State, request: Request) -> str:
    return base_address(state.settings.server.public_url) or str(request.base_url).rstrip("/")


def _connector(state: State, source_id: str) -> None:
    if source_id not in state.connectors:
        raise not_found("Source")


def _device(request: Request) -> str | None:
    """The key of the paired device that is asking."""
    return request.app.state.devices.key_of(bearer_token(request.headers.get("authorization")) or "")


# Outlook (``con_outlook``) has one account, ``main``, and it is read only for good.


def _outlook_account(account_id: str) -> None:
    if account_id != "main":
        raise not_found("Account")


@router.post("/sources/{source_id}/accounts", response_model=AccountResult, response_model_exclude_none=True)
async def add_account(source_id: str, body: AccountBody, request: Request, state: State = Depends(get_state)) -> AccountResult:
    """Another sign-in of a connector. A new account is read only unless ``allow_changes``."""
    if source_id in state.outlook:
        raise ApiError(409, "conflict", "Outlook has one account. Disconnect it first to use another")
    _connector(state, source_id)
    account, result = await state.connectors.add_account(source_id, _base(state, request), body.label or "", body.allow_changes)
    return AccountResult(account=account.as_account(state.connectors._modes.get(source_id, "ask")), next=result.next, url=result.url)


@router.patch("/sources/{source_id}/accounts/{account_id}", response_model=AccountResult, response_model_exclude_none=True)
async def change_account(
    source_id: str, account_id: str, body: AccountPatch, request: Request, state: State = Depends(get_state)
) -> AccountResult:
    """Rename an account, or change its mode. Toward read only it applies at once; toward ask it comes back as a
    ``policy.change`` proposal. An account that then needs write scopes turns ``needs_sign_in`` and the answer carries
    the sign-in page."""
    if source_id in state.outlook:
        _outlook_account(account_id)
        if body.mode == "ask":
            raise ApiError(409, "conflict", "Outlook is read only: June can't change anything there")
        if body.label is not None:
            state.outlook.set_label(body.label)
        return AccountResult(account=state.outlook.as_account())
    _connector(state, source_id)
    connectors = state.connectors
    account = connectors.account(source_id, account_id)
    if body.label is not None:
        connectors.relabel(source_id, account_id, body.label)
    proposal, nxt, url = None, None, None
    if body.mode is not None:
        proposal = await state.change_connector_mode(source_id, account_id, body.mode)
        if body.mode == "ask" and account.status == "on" and not account.allow_changes and account.settings.write_scopes.strip():
            # It signed in with read scopes alone: the rest has to be asked for (the mode follows once they approve).
            result = await connectors.reauthorize(source_id, account_id, _base(state, request))
            nxt, url = result.next, result.url
    return AccountResult(account=account.as_account(connectors._modes.get(source_id, "ask")), next=nxt, url=url, proposal=proposal)


@router.delete("/sources/{source_id}/accounts/{account_id}", status_code=204, response_class=Response)
async def remove_account(source_id: str, account_id: str, state: State = Depends(get_state)) -> None:
    if source_id in state.outlook:
        _outlook_account(account_id)
        await state.outlook.disconnect(False)
        return
    _connector(state, source_id)
    await state.connectors.remove_account(source_id, account_id)


@router.patch("/sources/{source_id}", response_model=SourceChange, response_model_exclude_none=True)
async def change_source(source_id: str, body: SourcePatch, state: State = Depends(get_state)) -> SourceChange:
    """A connector's own mode. The stricter of it and an account's counts."""
    if source_id in state.outlook:
        if body.mode == "ask":
            raise ApiError(409, "conflict", "Outlook is read only: June can't change anything there")
        return SourceChange(source=state.outlook.source())
    _connector(state, source_id)
    proposal = await state.change_connector_mode(source_id, None, body.mode)
    shown = next(source for source in state.connectors.sources() if source.id == source_id)
    return SourceChange(source=shown, proposal=proposal)


@router.post("/oauth/callback", status_code=204, response_class=Response)
async def oauth_callback(body: OAuthCallbackBody, request: Request, state: State = Depends(get_state)) -> None:
    """A sign-in that came back to the app link june://oauth/callback: the app hands the state and the code (or the
    service's error) here. The server holds the PKCE verifier, so only it can trade the code for tokens."""
    if await state.outlook.take_code(body.state, body.code, body.error, _device(request)):
        return  # Outlook's sign-in: only the device that started it may finish it
    if state.connectors.take_code(body.state, body.code, body.error):
        return
    if body.error or not body.code:
        raise not_found("Sign-in")
    if await run_in_threadpool(state.services.finish_sign_in, body.code, body.state):
        return
    raise not_found("Sign-in")
