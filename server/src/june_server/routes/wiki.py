"""Wiki: June's memory, as pages."""

from fastapi import APIRouter, Depends, Query

from ..deps import OUT, get_state
from ..models import Page, PagePatch, PageSummary
from ..state import State

router = APIRouter(tags=["Wiki"])


@router.get("/wiki/pages", response_model=list[PageSummary], **OUT)
def pages(
    query: str = "",
    limit: int = Query(20, ge=1, le=100),
    state: State = Depends(get_state),
) -> list[PageSummary]:
    return state.search_pages(query, limit)


@router.get("/wiki/pages/{page_id}", response_model=Page, **OUT)
def page(page_id: str, state: State = Depends(get_state)) -> Page:
    return state.page(page_id)


@router.patch("/wiki/pages/{page_id}", response_model=Page, **OUT)
def patch_page(page_id: str, patch: PagePatch, state: State = Depends(get_state)) -> Page:
    return state.patch_page(page_id, patch)
