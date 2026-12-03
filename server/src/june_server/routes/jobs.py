"""Jobs (contract 0.11): what June will do on her own, with pause, run now and delete.

In the OpenAPI schema since contract 0.11 lists them (tests/test_contract_doc.py checks the schema against
docs/api.md). ``POST /jobs`` and ``POST /jobs/{id}/stop`` are not in the contract (a job is made in chat there), so they
stay out of the schema.
"""

from fastapi import APIRouter, Depends, Response
from pydantic import Field, StrictBool
from pydantic.json_schema import SkipJsonSchema

from ..deps import OUT, get_state
from ..jobs import Spec
from ..models import Body, dump
from ..state import State

router = APIRouter(tags=["Jobs"])


def _omittable():
    """A field the app may leave out (to keep what's there) but never send as null: the schema says only its type."""
    return Field(None, json_schema_extra=lambda schema: schema.pop("default", None))


class JobPatch(Body):
    """Only what is sent changes. ``paused``, ``at`` and ``prompt`` have no null (one sent as null is ``422``, and
    nothing changes); a null ``repeat`` is once, and a null ``budget`` is the default."""

    paused: StrictBool | SkipJsonSchema[None] = _omittable()
    at: str | SkipJsonSchema[None] = _omittable()
    repeat: str | None = None
    prompt: str | SkipJsonSchema[None] = _omittable()
    budget: dict | None = None


class JobNew(Body):
    kind: str = "reminder"
    title: str
    at: str
    repeat: str | None = None
    prompt: str | None = None
    budget: dict | None = None
    agent: str = ""


def _answer(made) -> dict:
    out: dict = {}
    if made.job is not None:
        out["job"] = made.job
    if made.proposal is not None:
        out["proposal"] = dump(made.proposal)
    return out


@router.get("/jobs", **OUT)
def jobs(state: State = Depends(get_state)) -> list[dict]:
    return state.jobs.list()


@router.post("/jobs", status_code=201, include_in_schema=False, **OUT)
async def make(body: JobNew, response: Response, state: State = Depends(get_state)) -> dict:
    made = await state.jobs.create(Spec(body.kind, body.title, body.at, body.repeat or "", body.prompt or "", body.budget, body.agent))
    if made.proposal is not None:
        response.status_code = 202  # nothing is scheduled until you approve it
    return _answer(made)


@router.get("/jobs/{job_id}", **OUT)
def job(job_id: str, state: State = Depends(get_state)) -> dict:
    return state.jobs.get(job_id)


@router.get("/jobs/{job_id}/runs", **OUT)
def runs(job_id: str, before: str | None = None, limit: int = 20, state: State = Depends(get_state)) -> dict:
    return state.jobs.runs_of(job_id, before, limit)


@router.patch("/jobs/{job_id}", **OUT)
async def change(job_id: str, body: JobPatch, state: State = Depends(get_state)) -> dict:
    made = await state.jobs.change(job_id, body.model_dump(exclude_unset=True))
    return {"job": made.job, **({"proposal": dump(made.proposal)} if made.proposal is not None else {})}


@router.post("/jobs/{job_id}/run", **OUT)
async def run(job_id: str, state: State = Depends(get_state)) -> dict:
    return await state.jobs.run_now(job_id)


@router.post("/jobs/{job_id}/stop", include_in_schema=False, **OUT)
async def stop(job_id: str, state: State = Depends(get_state)) -> dict:
    return await state.jobs.stop(job_id)


@router.delete("/jobs/{job_id}", status_code=204, response_class=Response)
async def delete(job_id: str, state: State = Depends(get_state)) -> Response:
    await state.jobs.remove(job_id)
    return Response(status_code=204)
