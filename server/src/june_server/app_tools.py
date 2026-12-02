"""June's tools for apps: ``make_app``, ``change_app``, ``list_apps`` and ``remove_app`` (the definitions are in ``brain.py``).

Making, changing or removing an app waits for the owner's approval, the way ``run_command`` does: an
approval card in chat (a proposal that does it when approved), or an approval that pauses a Desk task.
The card shows what the app reads and a short description, and its size, not the whole program: the
program runs in the sandbox, with no network and no files of its own, and sees only the data the card
says it reads. Running an app never asks.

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

import asyncio
import secrets

from .apps import DATA_KINDS, AppError, Apps, Meta, clean, revision
from .errors import ApiError, not_found
from .models import Proposal, ProposalDetail, ToolLine

MOST_DESCRIPTION = 200
SANDBOX_LINE = "Runs in June's sandbox on the home server: no network, no files outside the app. It sees only the data it reads."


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
    cloud = getattr((turn or {}).get("brain"), "where", "local") == "cloud"
    try:
        if name == "list_apps":
            return _list(apps, str(args.get("id", "")).strip(), cloud)
        if name == "make_app":
            return await _make(state, apps, args, approver, cloud)
        if name == "change_app":
            return await _change(state, apps, args, approver, cloud)
        return await _remove(state, apps, args, approver, cloud)
    except AppError as problem:
        return f"Not done: {problem}", None, None, None
    except ApiError:
        return "There's no app with that id. list_apps shows the ones they have.", None, None, None


def _list(apps: Apps, app_id: str, cloud: bool) -> tuple[str, ToolLine | None, None, None]:
    if app_id:
        meta = _known(apps, app_id, cloud)
        return (
            f"{meta.title} ({meta.id}) reads: {', '.join(meta.reads) or 'nothing'}. Its code:\n\n{apps.code(app_id)}",
            ToolLine(summary=f"read the code of {meta.title[:40]}"),
            None,
            None,
        )
    found = [meta for meta in apps.all() if not cloud or meta.origin in ("cloud", "shipped")]
    text = "\n".join(f"{m.id}: {m.title} (reads: {', '.join(m.reads) or 'nothing'})" for m in found) or "They have no apps yet."
    return text, ToolLine(summary="looked at their apps"), None, None


async def _ask(state, approver, *, title: str, why: str, details: list[ProposalDetail], command: str, explain: str, do, cloud: bool = False):
    """Ask for the OK, then ``do`` it (a function that takes whether the model hearing the result is a cloud one, and
    returns ``(ok, what happened)``). Returns the tool result."""
    if approver is not None:
        # A Desk task: the approval pauses the task, and what's approved is done right here.
        decision = await approver(command, why, "", explain)
        if decision != "approve":
            return "They said no. Don't do it; tell them what you'd do instead, or stop.", ToolLine(summary=f"skipped: {title[:50]}"), None, None
        ok, said = await asyncio.to_thread(do, cloud)  # this is the model's to hear
        return said, ToolLine(summary=title[:60]), None, None

    async def run() -> tuple[bool, str]:
        return await asyncio.to_thread(do, False)  # this is the card's: only the owner reads it

    proposal = Proposal(
        id=f"prop_app_{secrets.token_hex(5)}",
        kind="other",
        title=title,
        summary=why[:MOST_DESCRIPTION] or title,
        details=details,
        revision=1,
        can_undo=False,
        status="waiting",
    )
    state.proposals.add(proposal, action=run)
    return (
        "Waiting for their OK: the card is in this chat, and it happens when they approve. Tell them in a few words what it does.",
        ToolLine(summary=f"asked to {title[:1].lower() + title[1:]}"[:70]),
        None,
        proposal,
    )


def _reads_arg(args: dict) -> list[str]:
    reads = args.get("reads") or []
    return [str(kind) for kind in reads] if isinstance(reads, list) else [str(reads)]


async def _make(state, apps: Apps, args: dict, approver, cloud: bool):
    title, pebble, code, reads = Apps.check(
        str(args.get("title", "")), str(args.get("pebble", "")), str(args.get("code", "")), _reads_arg(args)
    )
    why = " ".join(clean(args.get("description", "")).split())[:MOST_DESCRIPTION]
    if not why:
        return "Say in one line what the app does: it goes on the approval card.", None, None, None
    apps.ensure_room(title)

    def do(coarse: bool) -> tuple[bool, str]:
        try:
            meta, ran = apps.create(title, pebble, code, reads, origin="cloud" if cloud else "home")
        except AppError as problem:
            return False, f"Not made: {problem}"
        if not ran.ok:
            return False, "Not kept: it didn't run. Nothing was made." if coarse else f"Not kept: it didn't run ({ran.problem}). Nothing was made."
        return True, f"Made {meta.title} ({meta.id}). It's in Apps on their phone."

    return await _ask(
        state,
        approver,
        title=f"Make the app {title}",
        why=why,
        details=[
            ProposalDetail(id="reads", label="Reads", value=reads_text(reads), editable=False),
            ProposalDetail(id="code", label="Code", value=f"{lines_of(code)} lines of Python, run in the sandbox", editable=False),
        ],
        command=f"Make the app {title}. Reads: {reads_text(reads)}. {lines_of(code)} lines of Python.",
        explain=SANDBOX_LINE,
        do=do,
        cloud=cloud,
    )


async def _change(state, apps: Apps, args: dict, approver, cloud: bool):
    meta: Meta = _known(apps, str(args.get("id", "")).strip(), cloud)
    code = Apps.check_code(str(args.get("code", "")))
    if code == apps.code(meta.id):
        return "That's the code it already has.", None, None, None
    why = " ".join(clean(args.get("description", "")).split())[:MOST_DESCRIPTION]
    if not why:
        return "Say in one line what changes: it goes on the approval card.", None, None, None
    now = apps.code(meta.id)
    before, base = lines_of(now), revision(now)  # the change is for this source: if the app is edited first, it isn't applied

    def do(coarse: bool) -> tuple[bool, str]:
        try:
            ran = apps.change(meta.id, code, base=base, origin="cloud" if cloud else "home")
        except (AppError, ApiError) as problem:
            return False, f"Not changed: {problem}"
        if not ran.ok:
            return False, "Kept the old version: the new one didn't run." if coarse else f"Kept the old version: the new one didn't run ({ran.problem})."
        return True, f"Changed {meta.title}."

    return await _ask(
        state,
        approver,
        title=f"Change the app {meta.title}",
        why=why,
        details=[
            ProposalDetail(id="reads", label="Reads", value=reads_text(meta.reads), editable=False),
            ProposalDetail(id="code", label="Code", value=f"{before} lines become {lines_of(code)} lines of Python", editable=False),
        ],
        command=f"Change the app {meta.title}. Reads: {reads_text(meta.reads)}. {before} lines become {lines_of(code)}.",
        explain=SANDBOX_LINE,
        do=do,
        cloud=cloud,
    )


async def _remove(state, apps: Apps, args: dict, approver, cloud: bool):
    meta: Meta = _known(apps, str(args.get("id", "")).strip(), cloud)

    def do(coarse: bool) -> tuple[bool, str]:
        try:
            apps.remove(meta.id)
        except ApiError:
            return False, f"{meta.title} was already gone."
        return True, f"Removed {meta.title}."

    return await _ask(
        state,
        approver,
        title=f"Remove the app {meta.title}",
        why=f"Remove {meta.title} and everything it saved",
        details=[ProposalDetail(id="removes", label="Removes", value="The app, its code and what it saved (its limits, say)", editable=False)],
        command=f"Remove the app {meta.title} and everything it saved.",
        explain="The app and what it saved are deleted from the home server. This can't be undone.",
        do=do,
        cloud=cloud,
    )
