"""Map: boards of wiki pages."""

from fastapi import APIRouter, Depends

from ..deps import OUT, get_state
from ..models import Board, Map
from ..state import State

router = APIRouter(tags=["Map"])


@router.get("/map", response_model=Map, **OUT)
def boards(state: State = Depends(get_state)) -> Map:
    return Map(boards=list(state.boards.values()))


@router.get("/map/boards/{board_id}", response_model=Board, **OUT)
def board(board_id: str, state: State = Depends(get_state)) -> Board:
    return state.board(board_id)
