"""Setup: sources, items from the phone, first-run questions, profile review."""

import logging

from fastapi import APIRouter, Depends, Request, Response
from starlette.concurrency import run_in_threadpool

from ..importer import safe_take
from ..pair_page import base_address
from ..deps import OUT, bearer_token, get_state
from ..errors import ApiError, not_found
from ..models import (
    AnswerBody,
    ConnectBody,
    ConnectResult,
    IngestBody,
    IngestResult,
    ProfileDecision,
    ProfileItem,
    Question,
    Setup,
    Source,
    StyleAnswer,
    StyleCheck,
)
from ..state import State

def _device(request: Request, state: State) -> str | None:
    """The key of the paired device that is asking."""
    return request.app.state.devices.key_of(bearer_token(request.headers.get("authorization")) or "")


log = logging.getLogger("june.setup")

router = APIRouter(tags=["Setup"])


@router.get("/setup", response_model=Setup, **OUT)
def setup(state: State = Depends(get_state)) -> Setup:
    return state.onboarding.setup()


@router.post("/sources/{source_id}/connect", response_model=ConnectResult, **OUT)
async def connect(source_id: str, request: Request, body: ConnectBody | None = None, state: State = Depends(get_state)) -> ConnectResult:
    # Where a sign-in page lives: the address the phone reached the server at.
    base = base_address(state.settings.server.public_url) or str(request.base_url).rstrip("/")
    if source_id in state.outlook:  # a work Microsoft 365 account: only the device that starts the sign-in can finish it
        return await state.outlook.connect(_device(request, state), bool(body and body.allow_changes))
    if source_id in state.connectors:
        return await state.connectors.connect(source_id, base, bool(body and body.allow_changes))
    if source_id in state.services:
        return await state.services.connect(source_id, base)
    return await run_in_threadpool(state.onboarding.connect, source_id, base)  # it may wait on files: off the event loop


@router.delete("/sources/{source_id}", status_code=204, response_class=Response)
async def disconnect(source_id: str, forget: bool = False, state: State = Depends(get_state)) -> None:
    if source_id in state.outlook:
        await state.outlook.disconnect(forget)
        return
    if source_id in state.connectors:
        await state.connectors.disconnect(source_id, forget)
        return
    await run_in_threadpool(_disconnect, state, source_id, forget)  # files and the wiki: off the event loop


def _disconnect(state: State, source_id: str, forget: bool) -> None:
    if source_id in state.services:
        state.services.disconnect(source_id, forget)
        return
    state.onboarding.disconnect(source_id, forget)
    if source_id == "reminders":
        state.phone.forget()  # nothing is asked of Reminders once it is off
    state.disconnect_style(source_id, forget)
    if forget:
        # Take out of your wiki what June learned only from this source.
        state.importer.forget(source_id)
        state.inbox.forget(source_id)


@router.post("/ingest", response_model=IngestResult, **OUT)
def ingest(body: IngestBody, request: Request, state: State = Depends(get_state)) -> IngestResult:
    try:
        accepted, refused, taken = state.onboarding.ingest(body)
        if body.source == "reminders":
            # A batch is the phone saying it was allowed to read Reminders (connecting alone says nothing: it may have said no).
            key = _device(request, state)
            state.phone.note_device(key)
            state.phone.note_items(key, [i.id for i in taken if not i.deleted], [i.id for i in taken if i.deleted])
        # What was kept goes into your wiki: people, places and dated facts.
        safe_take(state.importer, body.source, taken)
        state.onboarding.counted(body.source)  # what is kept now, not only what this run was sent
    except OSError as problem:  # a full disk, or a folder that can't be written: the phone sends the same batch again later
        log.warning("Couldn't save a batch of %s items: %s", body.source, problem.strerror)
        raise ApiError(503, "unavailable", "June couldn't save that. Try again.") from None
    return IngestResult(accepted=accepted, refused=refused or None)


@router.get("/setup/questions", response_model=list[Question], **OUT)
def questions(state: State = Depends(get_state)) -> list[Question]:
    return state.onboarding.open_questions()


@router.post("/setup/questions/{question_id}", status_code=204, response_class=Response)
def answer(question_id: str, body: AnswerBody, state: State = Depends(get_state)) -> None:
    state.onboarding.answer(question_id, body.answer)
    state.signals["edits"] += 1


@router.get("/setup/connectors", response_model=list[Source], **OUT)
def connectors(state: State = Depends(get_state)) -> list[Source]:
    """Every app and service June can sign in to as you, off ones too (the suggested first)."""
    return [*state.connectors.sources(), *state.outlook.sources()]


@router.get("/setup/profile", response_model=list[ProfileItem], **OUT)
def profile(state: State = Depends(get_state)) -> list[ProfileItem]:
    return state.onboarding.profile()


@router.post("/setup/profile/{item_id}", response_model=ProfileItem, **OUT)
def review(item_id: str, body: ProfileDecision, state: State = Depends(get_state)) -> ProfileItem:
    reviewed = state.onboarding.review(item_id, body.decision, body.text)
    state.signals["edits"] += 1
    return reviewed


@router.get("/setup/style-check", response_model=StyleCheck, responses={204: {"description": "No pending check"}}, **OUT)
def style_check(state: State = Depends(get_state)) -> StyleCheck | Response:
    pending = None if state.on_claude else state.style.pending_check()
    return pending or Response(status_code=204)


@router.post("/setup/style-check/{check_id}", status_code=204, response_class=Response)
def answer_style(check_id: str, answer: StyleAnswer, state: State = Depends(get_state)) -> None:
    if state.on_claude:
        raise not_found("Style check")
    state.style.answer_check(check_id, answer.choice_id)
