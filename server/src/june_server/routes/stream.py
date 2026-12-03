"""What Keep and Not now taught June, as words the owner can read and take back (contract 0.11, "The stream").

Not in docs/api.md yet (the stream's contract adds no routes: the cards are on Today). The app has no screen for
this, so the routes are left out of the schema until the contract names them; then drop ``include_in_schema``.
"""

from fastapi import APIRouter, Depends, Response

from ..deps import OUT, get_state
from ..state import State

router = APIRouter(tags=["Today"], include_in_schema=False)


@router.get("/stream/learned", **OUT)
def learned(state: State = Depends(get_state)) -> dict:
    return {"rules": state.stream.rules()}


@router.delete("/stream/learned/{rule_id:path}", status_code=204, response_class=Response)
def forget(rule_id: str, state: State = Depends(get_state)) -> None:
    state.stream.forget(rule_id)
