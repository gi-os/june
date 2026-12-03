"""June's tools for apps: ``make_app``, ``change_app``, ``list_apps`` and ``remove_app`` (the definitions are in ``brain.py``).

Every tool passes the gate (``gate.py``): ``app.write`` (making or changing one of her own apps) and ``app.remove`` always ask, so
making, changing or removing an app waits for the owner's approval like a command does: an approval card
in chat, or an approval that pauses a Desk task (``State._keep_after_ok``). The card shows what the app
reads, a line about what it does and its size, not the whole program: the program runs in the sandbox,
with no network and no files of its own, and sees only the data the card says it reads. ``list_apps``
only reads. Running an app never asks.

**What a model is told.** Only "made", "changed", "removed" or a short reason a change didn't run,
built from fixed words (see ``apps.where_it_failed``). The app's data and what it shows never come back
through a tool, whichever model is answering: a cloud model can write an app's code, but never sees
what the app shows. ``list_apps`` gives ids, titles and what each reads; the code only for one id.

**What a cloud model can see of the apps.** Only apps whose code a cloud model wrote, and the programs
that ship with the server (``Meta.origin``). Code written at home may hold what you told the model
there, so it stays home: a cloud model doesn't see those apps, their code or their titles, and can't
change or remove them. And what it hears of a run that failed is only that it didn't run: the kind of
error, the line or the exit code are things the program picks, which would carry data out a bit at a time.
"""

from __future__ import annotations

from . import gate as hands
from .apps import DATA_KINDS, AppError, Apps, Meta, clean, revision
from .errors import ApiError, not_found
from .models import Proposal, ProposalDetail, ToolLine

MOST_DESCRIPTION = 200
RUNS = "In June's sandbox on the home server: no network, no files outside the app. It sees only the data it reads."


def reads_text(reads: list[str]) -> str:
    return ", ".join(DATA_KINDS.get(kind, kind) for kind in reads) or "Nothing from your data"


def lines_of(code: str) -> int:
    return code.count("\n") + (0 if code.endswith("\n") or not code else 1)


def _known(apps: Apps, app_id: str, cloud: bool) -> Meta:
    """An app by its id, as the model asking may see it: a cloud model sees only code it wrote, or that ships with the server."""
    meta = apps.meta(app_id)
    if cloud and meta.origin not in ("cloud", "shipped"):
        raise not_found("App")
    return meta


async def use_app_tool(state, name: str, args: dict, approver=None, turn: dict | None = None) -> tuple[str, ToolLine | None, None, Proposal | None]:
    """Run one of the app tools. Returns what to tell the model, and what to show. ``turn`` says which model is asking."""
    apps: Apps = state.apps
    turn = turn if turn is not None else {}
    cloud = getattr(turn.get("brain"), "where", "local") == "cloud"
    try:
        if name == "list_apps":
            return await _list(state, apps, str(args.get("id", "")).strip(), cloud, turn)
        if name == "make_app":
            return await _make(state, apps, args, approver, cloud, turn)
        if name == "change_app":
            return await _change(state, apps, args, approver, cloud, turn)
        return await _remove(state, apps, args, approver, cloud, turn)
    except AppError as problem:
        return f"Not done: {problem}", None, None, None
    except ApiError:
        return "There's no app with that id. list_apps shows the ones they have.", None, None, None


async def _list(state, apps: Apps, app_id: str, cloud: bool, turn: dict) -> tuple[str, ToolLine | None, None, None]:
    decision = await state.gate.check("app.read", app_id or "list", turn=turn)
    if not decision.allowed:
        return state._not_done(decision.reason)
    if app_id:
        meta = _known(apps, app_id, cloud)
        code = apps.code(app_id)
        _known(apps, app_id, cloud)  # who wrote it, read again after the code: a change in between must not show the new code under the old author
        state.gate.taint(turn, "tool")  # its code was written by a model, perhaps one that had read outside text: not the owner's words
        return (
            f"{meta.title} ({meta.id}) reads: {', '.join(meta.reads) or 'nothing'}. Its code:\n\n{code}",
            ToolLine(summary=f"read the code of {meta.title[:40]}"),
            None,
            None,
        )
    found = [meta for meta in apps.all() if not cloud or meta.origin in ("cloud", "shipped")]
    text = "\n".join(f"{m.id}: {m.title} (reads: {', '.join(m.reads) or 'nothing'})" for m in found) or "They have no apps yet."
    return text, ToolLine(summary="looked at their apps"), None, None


async def _acted(state, kind: str, target: str, why: str, turn: dict, hand, says, title: str, details: list[ProposalDetail], approver, done):
    """Pass the gate. If it ran at once (a grant covered it) say how it went; otherwise ask: a card in chat, or a Desk approval.
    ``done(value)`` says how it went once done: ``(ok, what to tell)``."""
    acted = await state.gate.act(kind, target, why, turn, hand, says=says)
    if acted.ran:
        ok, said = done(acted.value)
        return said, ToolLine(summary=title[:60]) if ok else None, None, None
    return await state._keep_after_ok(acted, hand, target, title, details, approver, turn, done)


def _reads_arg(args: dict) -> list[str]:
    reads = args.get("reads") or []
    return [str(kind) for kind in reads] if isinstance(reads, list) else [str(reads)]


async def _make(state, apps: Apps, args: dict, approver, cloud: bool, turn: dict):
    title, pebble, code, reads = Apps.check(
        str(args.get("title", "")), str(args.get("pebble", "")), str(args.get("code", "")), _reads_arg(args)
    )
    why = " ".join(clean(args.get("description", "")).split())[:MOST_DESCRIPTION]
    if not why:
        return "Say in one line what the app does: it goes on the approval card.", None, None, None
    apps.ensure_room(title, cloud=cloud)
    coarse = approver is not None and cloud  # a cloud model hears only that a run didn't run

    def work():
        try:
            return apps.create(title, pebble, code, reads, origin="cloud" if cloud else "home"), ""
        except AppError as problem:
            return None, str(problem)

    def done(value) -> tuple[bool, str]:
        made, error = value
        if made is None:
            return False, f"Not made: {error}"
        meta, ran = made
        if not ran.ok:
            return False, "Not kept: it didn't run. Nothing was made." if coarse else f"Not kept: it didn't run ({ran.problem}). Nothing was made."
        state.suggestions.made(meta, detail=why)
        return True, f"Made {meta.title} ({meta.id}). It's in Apps on their phone."

    hand = hands.app("make an app", work, lambda value: "ok" if value[0] is not None and value[0][1].ok else "not made")
    details = [
        ProposalDetail(id="what", label="What it does", value=why, editable=False),
        ProposalDetail(id="reads", label="Reads", value=reads_text(reads), editable=False),
        ProposalDetail(id="code", label="Code", value=f"{lines_of(code)} lines of Python", editable=False),
        ProposalDetail(id="runs", label="Runs", value=RUNS, editable=False),
    ]
    return await _acted(state, "app.write", title, why, turn, hand, [title, why, code], f"Make the app {title}", details, approver, done)


async def _change(state, apps: Apps, args: dict, approver, cloud: bool, turn: dict):
    meta: Meta = _known(apps, str(args.get("id", "")).strip(), cloud)
    code = Apps.check_code(str(args.get("code", "")))
    if code == apps.code(meta.id):
        return "That's the code it already has.", None, None, None
    why = " ".join(clean(args.get("description", "")).split())[:MOST_DESCRIPTION]
    if not why:
        return "Say in one line what changes: it goes on the approval card.", None, None, None
    now = apps.code(meta.id)
    before, base = lines_of(now), revision(now)  # the change is for this source: if the app is edited first, it isn't applied
    coarse = approver is not None and cloud

    def work():
        try:
            return apps.change(meta.id, code, base=base, origin="cloud" if cloud else "home"), ""
        except (AppError, ApiError) as problem:
            return None, str(problem)

    def done(value) -> tuple[bool, str]:
        ran, error = value
        if ran is None:
            return False, f"Not changed: {error}"
        if not ran.ok:
            return False, "Kept the old version: the new one didn't run." if coarse else f"Kept the old version: the new one didn't run ({ran.problem})."
        state.suggestions.changed(meta, why, now, revision(code), meta.origin)  # put back as it was written: by whom, too
        return True, f"Changed {meta.title}."

    hand = hands.app("change an app", work, lambda value: "ok" if value[0] is not None and value[0].ok else "not changed")
    details = [
        ProposalDetail(id="what", label="What changes", value=why, editable=False),
        ProposalDetail(id="reads", label="Reads", value=reads_text(meta.reads), editable=False),
        ProposalDetail(id="code", label="Code", value=f"{before} lines become {lines_of(code)} lines of Python", editable=False),
        ProposalDetail(id="runs", label="Runs", value=RUNS, editable=False),
    ]
    return await _acted(state, "app.write", meta.id, why, turn, hand, [meta.id, why, code], f"Change the app {meta.title}", details, approver, done)


async def _remove(state, apps: Apps, args: dict, approver, cloud: bool, turn: dict):
    meta: Meta = _known(apps, str(args.get("id", "")).strip(), cloud)

    def work():
        try:
            apps.remove(meta.id)
        except ApiError:
            return False
        return True

    def done(removed) -> tuple[bool, str]:
        if removed:
            state.suggestions.removed(meta)
        return (True, f"Removed {meta.title}.") if removed else (False, f"{meta.title} was already gone.")

    hand = hands.app("remove an app", work, lambda removed: "ok" if removed else "not removed")
    details = [ProposalDetail(id="removes", label="Removes", value=f"The app {meta.title}, its code and what it saved (its limits, say). This can't be undone.", editable=False)]
    return await _acted(state, "app.remove", meta.id, f"Remove {meta.title}", turn, hand, [meta.id], f"Remove the app {meta.title}", details, approver, done)
