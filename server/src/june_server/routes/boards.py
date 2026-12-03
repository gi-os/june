"""Map: boards of wiki pages."""

from fastapi import APIRouter, Depends

from ..deps import OUT, get_state, require_app_scope
from ..models import Board, Map, Places
from ..state import State

router = APIRouter(tags=["Map"])


@router.get("/map", response_model=Map, **OUT)
def boards(state: State = Depends(get_state)) -> Map:
    return Map(boards=state.all_boards())


@router.get("/map/boards/{board_id}", response_model=Board, **OUT)
def board(board_id: str, state: State = Depends(get_state)) -> Board:
    return state.board(board_id)


@router.get("/map/places", response_model=Places, dependencies=[Depends(require_app_scope)], **OUT)
def places(state: State = Depends(get_state)) -> Places:
    """Places with a page and a spot on the map (0.12). Coordinates go to a device with scope ``app`` only."""
    return Places(places=state.places())
