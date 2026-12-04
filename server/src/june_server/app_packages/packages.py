"""Installed apps as the rest of June sees them: install, update and remove as approvals, modes and pauses,
accounts, the view and the background part, and tools through the gate.

Every way an app's code reaches the outside goes through the gate:

- **Install** is a proposal: ``app.install``, tier ``auth``, once only (the ``trust`` group). Its content is the install
  card's text with the package's digest, and the package is copied aside when the card is made, so what is installed
  is exactly what the owner signed. Removing is ``app.remove``; the owner's own delete is already the approval.
- **Updates.** A catalog app whose new version reaches no further updates on its own (What June Did ``updated``, with
  Undo). Anything that reaches further, and any update of an outside app, is an ``app.install`` proposal that shows
  only what is new.
- **Tools** are ``app.read``, ``app.change`` or ``app.spend`` (``message.send`` for a tool that sends as the owner),
  target ``<install id>/<tool>@<account id>``. No autonomy group covers them: each app's mode and its grants decide.
  A read runs, except after outside text, when it asks first, showing its arguments (the exit rule); a secret in the
  arguments is refused. What comes back is outside text and taints
  the turn.
- **Accounts** start ``read_only``. Letting June do more (an account or app to ``ask``, resuming an app June paused)
  is a ``policy.change`` the owner signs. Doing less applies at once.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import hashlib
import json
import logging
import re
import secrets
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .. import clock, intents
from ..app_models import clean_blocks
from ..errors import ApiError, not_found
from ..sentinel import AuditError
from ..models import Proposal, ProposalDetail
from ..redact import contains_secret
from ..taint import scalars
from .acting import Acting_, links_of
from .catalog import Catalog, Index
from .notes import Note, NoteBook, NotesError, check as check_notes
from .manifest import Manifest, ManifestError, Package, PackageFile, Tool, card, classify, files_of, install_id, more_reach, reach, read
from .runtime import AppRuntime, Limits, RunFailed, definition, pin
from .store import MODES, AccountRecord, Record, Store, mode_of

log = logging.getLogger("june.apps")

PREFIX = "mcp__"  # an app's tools reach the model as mcp__<install id>__<tool>, as the design says
MOST_APPS = 30
NOTES_A_DAY = 50  # per app
HIGH_PUSHES_A_DAY = 2  # per app
NEEDS_SETTINGS = "Needs its settings"  # an app with a required setting, until the owner sets it
FREE_READS = 20  # after outside text, read calls per app per task that may run without asking (the free pass is off)
_WORD = re.compile(r"[A-Za-z]{3,}|[0-9]{2,}")


def unset(record: Record, manifest: Manifest) -> list[str]:
    """The required settings the owner hasn't set yet: until they do, the app's view and background part don't run."""
    return [setting.id for setting in manifest.settings if setting.required and not str(record.settings.get(setting.id, "")).strip()]


def model_name(install_id: str, tool: str) -> str:
    """The name the model calls a tool by: ``mcp__<install id>__<tool>``, or with a long name, its start and a hash, so
    every name fits the 64 characters model APIs take and still names one tool."""
    full = f"{PREFIX}{install_id}__{tool}"
    if len(full) <= 64:
        return full
    short = hashlib.sha256(tool.encode()).hexdigest()[:8]
    return f"{PREFIX}{install_id}__{tool[: 64 - len(PREFIX) - len(install_id) - 2 - 9]}_{short}"


def selector(schema: dict) -> str:
    """The argument the model picks an account with: ``account``, unless the tool has an argument of its own by that
    name."""
    properties = (schema or {}).get("properties") or {}
    return "account" if "account" not in properties else "june_account"


def why(problem: BaseException) -> str:
    """A short reason for a failure, from the first real error inside any exception group."""
    while isinstance(problem, BaseExceptionGroup) and problem.exceptions:
        problem = problem.exceptions[0]
    return str(problem)[:160] or type(problem).__name__


def _words(text: str) -> set[str]:
    return {word.lower() for word in _WORD.findall(text or "")}


def from_owner_or_app(arguments: Any, schema: dict, owner: str, app: str) -> bool:
    """The exit rule's test: booleans, numbers and the schema's own values pass; every word of 3 letters or more and
    every number of 2 digits or more in the rest must be in the owner's words or this app's earlier answers."""
    properties = (schema or {}).get("properties") or {}
    known = _words(owner) | _words(app)
    for key, value in (arguments or {}).items():
        if isinstance(value, bool) or value is None:
            continue
        enum = (properties.get(key) or {}).get("enum") if isinstance(properties.get(key), dict) else None
        if enum and value in enum:
            continue
        if isinstance(value, (int, float)) and len(str(int(value))) < 2:
            continue
        for text in scalars(value):
            if not _words(str(text)) <= known:
                return False
    return True


def mode_content(record: Record, account: AccountRecord | None, wanted: dict) -> str:
    """A ``policy.change`` intent's content: the change, as JSON."""
    change = {"app": record.install_id, "name": record.name, **({"account": account.id, "label": account.label} if account else {}), **wanted}
    return json.dumps(change, sort_keys=True, ensure_ascii=False) + "\n"


def call_content(prepared: Prepared) -> str:
    """An app tool call's intent content: the arguments as JSON, the account by name, and for a spend the amount and
    the payee the package names."""
    account = prepared.record.account(prepared.account)
    lines = [f"App: {prepared.record.name} ({prepared.record.install_id})", f"Tool: {prepared.tool.name}"]
    if account is not None:
        lines.append(f"Account: {account.label}")
    if prepared.tool.money:
        lines.append(f"Pays: {prepared.tool.money.get('payee', '')}")
        lines.append(f"Amount: {prepared.cost}")
    lines.append("Arguments: " + json.dumps(prepared.arguments, sort_keys=True, ensure_ascii=False, indent=2))
    return "".join(f"{line}\n" for line in lines)


@dataclass
class Prepared:
    """A tool call worked out for the gate, nothing done yet."""

    record: Record
    manifest: Manifest
    tool: Tool
    account: str
    arguments: dict
    kind: str
    target: str
    shown: str
    ask_anyway: bool = False
    cost: str | None = None
    currency: str = ""
    tier: str | None = None


class Hooks:
    """What the notes pipeline needs from the rest of June. State sets them; the defaults do nothing."""

    def brain(self):
        """The model at home for a notes turn, or None (no turn: notes are cards, and nothing acts)."""
        return None

    def quiet(self, now: dt.datetime) -> bool:
        return False

    def card(self, record: Record, text: str, note: Note | None = None) -> None:
        """A card on Today, as the app."""

    def uncard(self, card_id: str) -> None:
        """Take a note's card off Today."""

    def keep_again(self, card_id: str) -> None:
        """A note's card that was kept comes back kept (its app put back), without counting as a new Keep."""

    def push(self, kind: str, text: str, record: Record, note: Note | None) -> None:
        """A notification. Pushes wait until quiet hours end (``Packages.push``)."""



@dataclass(frozen=True)
class Shown:
    """The files an install or update card shows (``GET /proposals/{id}/files``): the staged copy that approving it
    installs, and for an update the installed version's files as they were when the card was made."""

    staged: Path
    files: tuple[PackageFile, ...]
    old: Path | None = None
    old_files: tuple[PackageFile, ...] = ()


class Packages:
    def __init__(
        self, gate, proposals, *, root: Path, backend, grants=None, connect=None, upstream=None, python: str = "python3",
        limits: Limits = Limits(), data_for=None, now=clock.now, catalog: Catalog | None = None,
    ) -> None:
        self.gate = gate
        self.catalog = catalog
        self.proposals = proposals
        self.grants = grants
        self.store = Store(root, now=now)
        for gone in self.store.clear_leftovers():  # a server that stopped mid-way: staged copies, half-made apps
            log.info("app packages: removed %s, left by a server that stopped mid-way", gone)
        self._staged: dict[str, Path] = {}  # proposal id -> the staged copy its card pins, until the card ends
        self.runtime = AppRuntime(
            gate, self.store, backend=backend, ca_folder=root / ".ca", limits=limits, python=python, connect=connect, upstream=upstream,
            pause=self.june_pauses,
        )  # fmt: skip
        self._data_for = data_for or (lambda kinds: {kind: {} for kind in kinds})
        self._now = now
        self._task: asyncio.Task | None = None
        self.hooks = Hooks()
        self.acting = Acting_(self)
        self._shown: dict[str, Shown] = {}  # proposal id -> the files its card shows, while its staged copy is kept

    # --- the catalog, and packages handed in on the command line ---------------------------------------

    def catalog_index(self) -> Index:
        return self.catalog.load() if self.catalog is not None else Index(problem="There is no catalog here")

    def catalog_entries(self) -> list[dict]:
        """The contract's ``CatalogEntry`` for each app the catalog holds now (pulled versions aren't listed). A
        catalog that fails its checks lists nothing."""
        index = self.catalog_index()
        found = []
        ids = sorted({entry.id for entry in index.entries})
        for package_id in ids:
            entry = index.latest(package_id)
            if entry is None:
                continue
            try:
                package = self.catalog.package(entry)
            except ManifestError as problem:
                log.warning("catalog entry %s: %s", package_id, problem)
                continue
            m = package.manifest
            installed = self.store.by_package(m.id)
            item: dict[str, Any] = {
                "package_id": m.id, "name": m.name, "publisher": m.publisher, "version": m.version, "does": m.does, "pebble": m.pebble,
                "reviewed": entry.reviewed, "license": m.license, "source_url": m.source, "parts": m.parts,
                "reads": [{"kind": kind, "why": m.reads_why} for kind in m.reads], "hosts": [{"host": h.host, "why": h.why} for h in m.hosts],
                "account_kinds": [{"kind": a.id, "label": a.label, "sign_in": a.sign_in, **({"many": True} if a.many else {})} for a in m.accounts],
                "tools": [self._tool_api(Record("", "", "", "", "", "", "", ""), tool) for tool in m.tools],
                "size": package.size, "digest": package.digest,
            }  # fmt: skip
            if m.schedule:
                item["schedule"] = m.schedule.words()
                if m.schedule.links:
                    item["links"] = list(m.schedule.links)
            if installed is not None:
                item["installed"] = installed.install_id
            if m.needs_workroom and not self.runtime.on:
                item["needs_workroom"] = True
            found.append(item)
        return found

    async def install_from_catalog(self, package_id: str, version: str | None = None) -> Proposal:
        """``POST /apps/install``: the install card for a catalog app."""
        index = self.catalog_index()
        entry = index.find(str(package_id or ""), version)
        if entry is None:
            raise ApiError(404, "not_found", "The catalog has no such app" + (f" ({index.problem})" if index.problem else ""))
        try:
            package = self.catalog.package(entry)
        except ManifestError as problem:
            raise ApiError(409, "conflict", f"That catalog entry doesn't check: {problem}") from None
        return await self.propose_install(package.folder, origin="catalog", reviewed=entry.reviewed)

    async def sync_catalog(self) -> list[str]:
        """Each installed catalog app: a withdrawn version is paused, and a newer version that reaches no further is
        put in (anything more asks). Returns what happened, in words."""
        index = self.catalog_index()
        if index.problem:
            return []
        said = []
        for record in self.store.all():
            if record.origin != "catalog":
                continue
            if (pulled := index.pulled(record.package_id, record.version)) and not record.paused:
                self.june_pauses(record.install_id, f"The catalog withdrew {record.name} {record.version}: {pulled}")
                said.append(f"paused {record.name}")
            newest = index.latest(record.package_id)
            if newest is None or newest.key() <= tuple(int(n) for n in record.version.split(".")):
                continue
            if record.skipped and newest.key() <= tuple(int(n) for n in record.skipped.split(".")):
                continue  # the owner rolled back from this one (or a later one): only a newer one goes in by itself
            try:
                done = await self.update(record.install_id, self.catalog.package(newest).folder, "catalog", newest.reviewed)
            except Exception as problem:  # one app's broken update (rolled back already) never stops the others
                log.warning("catalog update of %s: %s", record.install_id, why(problem))
                said.append(f"couldn't update {record.name}")
                continue
            said.append(f"{done['done']} {record.name}")
        return said

    def inbox(self) -> Path:
        """Where ``june app install`` leaves a package for the running server: it makes the install card."""
        return self.store.root / ".inbox"

    async def take_inbox(self) -> list[Proposal]:
        """An install card for each package ``june app install`` left. Always an outside app, whatever it says."""
        made = []
        folder = self.inbox()
        for handed in sorted(folder.iterdir()) if folder.is_dir() else []:
            if not handed.is_dir() or handed.name.startswith("."):
                continue
            try:
                installed = self.store.by_package(read(handed / "package").manifest.id) if (handed / "package" / "app.toml").is_file() else None
            except ManifestError:
                installed = None
            try:
                if installed is not None and installed.origin == "catalog":
                    raise ApiError(409, "conflict", f"{installed.name} came from the catalog: an outside package can't replace it")
                if installed is not None:
                    asked = await self.update(installed.install_id, handed / "package", "outside")
                    if asked.get("proposal") is not None:
                        made.append(asked["proposal"])
                else:
                    made.append(await self.propose_install(handed / "package", origin="outside"))
            except ApiError as problem:
                (handed / "refused.txt").write_text(problem.message + "\n")
                log.info("june app install: %s", problem.message)
                aside = folder / ".refused" / handed.name
                aside.parent.mkdir(parents=True, exist_ok=True)
                handed.rename(aside)
                continue
            shutil.rmtree(handed, ignore_errors=True)
        return made

    def start(self) -> None:
        """The catalog's updates once at start and every 6 hours, and the command line's packages every few seconds."""
        if self._task is None:
            self._task = asyncio.create_task(self._watch(), name="june-app-packages")

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        await self.runtime.stop()

    async def _watch(self) -> None:
        last_sync = -1e9
        loop = asyncio.get_running_loop()
        while True:
            try:
                if loop.time() - last_sync > 6 * 3600:
                    last_sync = loop.time()
                    await self.sync_catalog()
                await self.take_inbox()
                self.tidy_staged()
                for record in self.store.all():
                    self.review_held(record)  # a held tool's card, back after a restart or an expiry
                await self.run_due()
                for install_id in self.store.ids():
                    self.expire_cards(install_id)
            except asyncio.CancelledError:
                raise
            except Exception:  # the next round tries again
                log.exception("app packages: a round failed")
            await asyncio.sleep(5)

    # --- what the phone shows -----------------------------------------------------------------------

    def get(self, install_id: str) -> Record:
        try:
            return self.store.get(install_id)
        except KeyError:
            raise ApiError(404, "not_found", "No app by that id") from None

    def status(self, record: Record, manifest: Manifest | None = None) -> str:
        if record.paused:
            return "paused"
        if manifest is not None and manifest.needs_workroom and not self.runtime.on:
            return "needs_workroom"
        if any(account.status == "needs_sign_in" for account in record.accounts):
            return "needs_sign_in"
        return "ready"

    def about(self, install_id: str) -> dict:
        """The contract's ``AppAbout``."""
        record = self.get(install_id)
        manifest = self.store.manifest(record)
        out: dict[str, Any] = {
            "package_id": record.package_id, "publisher": manifest.publisher, "version": record.version, "from": record.origin,
            "digest": record.digest, "does": manifest.does, "parts": manifest.parts, "mode": record.mode, "paused": record.paused,
            "notes_muted": record.notes_muted,
            "reads": [{"kind": kind, "why": manifest.reads_why} for kind in manifest.reads],
            "hosts": [{"host": host.host, "why": host.why} for host in manifest.hosts if host.host in record.hosts],
            "account_kinds": [{"kind": a.id, "label": a.label, "sign_in": a.sign_in, **({"many": True} if a.many else {})} for a in manifest.accounts],
            "accounts": [account.api() for account in record.accounts],
            "tools": [self._tool_api(record, tool) for tool in manifest.tools],
            "links": [link.api(record.install_id) for link in links_of(record)], "grants": self._grants(record),
        }  # fmt: skip
        if record.reviewed:
            out["reviewed"] = record.reviewed
        if manifest.license:
            out["license"] = manifest.license
        if manifest.source:
            out["source_url"] = manifest.source
        if record.paused:
            out["paused_by"] = record.paused_by or "you"
            if record.paused_why:
                out["paused_why"] = record.paused_why
        if manifest.schedule:
            out["schedule"] = manifest.schedule.words()
        if manifest.settings:
            out["settings"] = [
                {"id": s.id, "label": s.label, "kind": s.kind, **({"choices": list(s.choices)} if s.choices else {}),
                 **({"value": str(record.settings[s.id])} if s.id in record.settings else {}), **({"required": True} if s.required else {})}
                for s in manifest.settings
            ]  # fmt: skip
        return out

    def _tool_api(self, record: Record, tool: Tool) -> dict:
        out: dict[str, Any] = {"name": tool.name, "does": tool.does or (record.tool_defs.get(tool.name, {}).get("description", "")[:120]), "class": "change" if tool.changes else "read"}
        if tool.money:
            out["spends"] = {"payee": tool.money.get("payee", "")}
        if classify(tool, tool.name) == "send":
            out["sends_as_you"] = True
        if tool.undo:
            out["undo"] = tool.undo
        if tool.name in record.held:
            out["held"] = True
        return out

    def _grants(self, record: Record) -> list[dict]:
        if self.grants is None:
            return []
        return [grant.api() for grant in self.grants.active() if grant.target.startswith(f"{record.install_id}/")]

    def summary(self, install_id: str) -> dict:
        """The contract's ``AppSummary`` for a package."""
        record = self.get(install_id)
        manifest = self.store.manifest(record)
        status = self.status(record, manifest)
        out = {
            "id": record.install_id, "title": record.name, "pebble": manifest.pebble, "status": status, "updated_at": record.updated_at,
            "parts": manifest.parts, "publisher": manifest.publisher, "version": record.version, "from": record.origin,
        }  # fmt: skip
        if status == "paused":
            out["summary"] = "Paused"
        elif status == "needs_workroom":
            out["summary"] = "Needs the workroom"
        elif status == "needs_sign_in":
            out["summary"] = "Needs you to sign in"
        return out

    def view(self, install_id: str) -> dict:
        """An ``AppView`` with ``about``: the last good view's blocks."""
        record = self.get(install_id)
        manifest = self.store.manifest(record)
        status = self.status(record, manifest)
        out = {
            "id": record.install_id, "title": record.name, "pebble": manifest.pebble, "status": status, "updated_at": record.updated_at,
            "blocks": self.store.view(install_id), "about": self.about(install_id),
        }  # fmt: skip
        problem = {"paused": "Paused", "needs_workroom": "Needs the workroom", "needs_sign_in": "Needs you to sign in"}.get(status) or record.problem
        if problem:
            out["problem"] = problem
        return out

    # --- install --------------------------------------------------------------------------------------

    def check(self, folder: Path, origin: str) -> Package:
        """Read and check a package for install. Raises ApiError 422 with what is wrong."""
        try:
            return read(folder, trusted=origin in ("june", "catalog"), catalog=origin == "catalog")
        except ManifestError as error:
            raise ApiError(422, "invalid_request", "; ".join(error.problems)[:600]) from None

    async def propose_install(self, folder: Path, *, origin: str = "outside", reviewed: str = "") -> Proposal:
        """The install card: an ``app.install`` proposal (tier ``auth``, once only) whose content is everything the
        package may do and its digest. Approving it installs exactly the copy made now."""
        package = self.check(folder, origin)
        manifest = package.manifest
        if self.store.by_package(manifest.id) is not None:
            raise ApiError(409, "conflict", f"{manifest.name} is already installed")
        self._can_run(manifest)
        if len(self.store.ids()) >= MOST_APPS:
            raise ApiError(409, "conflict", f"At most {MOST_APPS} apps")
        staged = self.store.stage(package)
        text = card(package, origin, reviewed)
        decision = await self.gate.check("app.install", manifest.id, f"{manifest.name} {manifest.version}", count=True)
        if decision.denied:
            shutil.rmtree(staged, ignore_errors=True)
            raise ApiError(403, "forbidden", decision.reason or "June may not install apps now")
        proposal = Proposal(
            id=f"prop_app_{package.digest[7:19]}", kind="other", title=f"Install {manifest.name}"[:120],
            summary=(f"{manifest.does}" if origin == "catalog" else f"Not from the catalog. Says it's from {manifest.publisher}. {manifest.does}")[:200],
            details=[
                ProposalDetail(id="package", label="Package", value=f"{manifest.id} {manifest.version}", editable=False),
                ProposalDetail(id="digest", label="Digest", value=package.digest[:19], editable=False),
                *[ProposalDetail(id=f"host_{n}", label="Reaches", value=f"{host.host} ({host.why})"[:200], editable=False) for n, host in enumerate(manifest.hosts)],
                *[ProposalDetail(id=f"reads_{n}", label="Reads", value=kind, editable=False) for n, kind in enumerate(manifest.reads)],
            ],
            revision=1, can_undo=True, status="waiting",
        )  # fmt: skip
        if self.proposals.has(proposal.id):
            proposal.id = f"{proposal.id}_{self._now().strftime('%H%M%S')}"
        digest = package.digest

        async def approved() -> tuple[bool, str]:
            return await self._install(staged, digest, origin, reviewed, decision, proposal.id)

        def denied() -> None:
            shutil.rmtree(staged, ignore_errors=True)
            self.gate.declined(decision, manifest.id)

        self.proposals.add(
            proposal, action=approved, on_deny=denied, on_changed=denied,
            intent=intents.parts("app.install", manifest.id, text, at_least="auth"),
        )
        self._staged[proposal.id] = staged
        self._show(proposal.id, Shown(staged, package.files))
        return proposal

    def tidy_staged(self) -> list[str]:
        """Remove the staged copy of each card that has ended without running (it ran out, or was withdrawn). A denied
        card and a finished install remove theirs already. Returns the cards whose copy went."""
        gone = []
        for proposal_id, staged in list(self._staged.items()):
            ended = not self.proposals.has(proposal_id) or self.proposals.get(proposal_id).status in ("expired", "denied", "done", "failed")
            if ended:
                shutil.rmtree(staged, ignore_errors=True)
                del self._staged[proposal_id]
                gone.append(proposal_id)
        return gone

    def _can_run(self, manifest: Manifest) -> None:
        """What this server can't run is refused before any card, for an install and an update alike."""
        if manifest.needs_workroom and not self.runtime.on:
            raise ApiError(409, "conflict", f"{manifest.name} needs the workroom, and this server has none")
        if manifest.tools_url:
            raise ApiError(409, "conflict", "A remote tool server is added as a connector for now; this server can't run one from a package yet")

    async def _install(self, staged: Path, digest: str, origin: str, reviewed: str, decision, approval: str) -> tuple[bool, str]:
        from .. import gate as hands

        try:
            package = read(staged, trusted=origin in ("june", "catalog"), catalog=origin == "catalog")
        except ManifestError:
            shutil.rmtree(staged, ignore_errors=True)
            return False, "The package changed since the card was made, so nothing was installed."
        if package.digest != digest:
            shutil.rmtree(staged, ignore_errors=True)
            return False, "The package isn't the one the card showed, so nothing was installed."
        manifest = package.manifest
        now = self._now().isoformat()
        record = Record(
            install_id=install_id(manifest, set(self.store.ids())), package_id=manifest.id, name=manifest.name, version=manifest.version,
            digest=digest, origin=origin, installed_at=now, updated_at=now, reviewed=reviewed,
            hosts=[host.host for host in manifest.hosts], reach=reach(manifest, self._skill_text(package)), installing=True,
        )  # fmt: skip

        async def install() -> Record:
            self.store.install(package, record)  # saved with ``installing``: a server cut off now removes it at start
            try:
                await self._first_runs(record, manifest)
                done = self.store.get(record.install_id)  # as the first runs left it
                done.installing = False
                self.store.save(done)
            except BaseException:
                await self.runtime.stop(record.install_id)
                self.store.discard(record.install_id)  # with any key an account got during the first runs
                raise
            return record

        try:
            await self.gate.do(decision, hands.Hand("install an app", install), target=manifest.id, approval=approval)
        except RunFailed as problem:
            return False, f"Nothing was installed: {problem}."
        except Exception as problem:  # the gate's refusal, or a room that wouldn't start
            log.info("installing %s failed", manifest.id, exc_info=True)
            return False, f"Nothing was installed: {why(problem)}."
        finally:
            shutil.rmtree(staged, ignore_errors=True)
        self.store.did("installed", f"Installed {manifest.name}", install_id=record.install_id, detail=f"{manifest.publisher} · {manifest.version}", undo="Remove",
                       entry_key=f"proposal:{approval}")  # fmt: skip
        return True, f"Installed {manifest.name}."

    @staticmethod
    def _skill_text(package: Package) -> str:
        skill = package.manifest.skill
        return (package.folder / skill).read_text(encoding="utf-8", errors="replace") if skill else ""

    async def _first_runs(self, record: Record, manifest: Manifest) -> None:
        """List and pin the tools, then run the view once and the background part once (an app with no accounts)."""
        if manifest.tools_run:
            listed = {tool.name: tool for tool in await self.runtime.list_tools(record, manifest)}
            missing = [tool.name for tool in manifest.tools if tool.name not in listed]
            if missing:
                raise RunFailed(f"its tools program doesn't have {', '.join(missing)[:80]}")
            record.pins = {name: pin(listed[name]) for name in (tool.name for tool in manifest.tools)}
            record.tool_defs = {name: definition(listed[name]) for name in (tool.name for tool in manifest.tools)}
            for tool in manifest.tools:  # the server's hints can only make a tool ask more
                hints = record.tool_defs[tool.name]["hints"]
                if tool.klass == "read" and (hints.get("destructiveHint") is True or hints.get("readOnlyHint") is False):
                    log.info("%s: %s reads by its manifest, but its hints say it changes things", record.install_id, tool.name)
            self.store.save(record)
        # Strict: a part that fails its first run fails the install (nothing is kept), where a later refresh keeps the
        # last good view and a later background run is tried again. An app with a required setting can't run until the
        # owner sets it, which they do after install: its first runs wait, and its view draws once the setting is saved.
        if unset(record, manifest):
            if manifest.view or manifest.background:
                record.problem = NEEDS_SETTINGS
                self.store.save(record)
            return
        if manifest.view:
            await self.look(record.install_id, strict=True)
        if manifest.background and not manifest.accounts:
            await self.run_background(record.install_id, "install", strict=True)  # its notes too, checked and kept

    # --- updates --------------------------------------------------------------------------------------

    async def update(self, install_id: str, folder: Path, origin: str, reviewed: str = "") -> dict:
        """A newer version. Returns ``{"done": "updated" | "asked" | "same"}``, with the proposal when it asks.

        A catalog app whose new version reaches no further updates now; anything else asks with what is new."""
        record = self.get(install_id)
        package = self.check(folder, origin)
        manifest = package.manifest
        if manifest.id != record.package_id:
            raise ApiError(422, "invalid_request", "That's another package")
        if package.digest == record.digest:
            return {"done": "same"}
        if tuple(int(n) for n in manifest.version.split(".")) <= tuple(int(n) for n in record.version.split(".")):
            raise ApiError(409, "conflict", "An update must have a higher version")
        self._can_run(manifest)
        new_reach = reach(manifest, self._skill_text(package))
        # The name it has now is the one the owner knows: one saved before names were kept in ``reach`` is the record's.
        more = more_reach({**record.reach, "name": record.reach.get("name") or record.name}, new_reach)
        if origin == "catalog" and record.origin == "catalog" and not more:
            await self._apply_update(record, package, origin, reviewed, new_reach)
            self.store.did("updated", f"Updated {manifest.name} to {manifest.version}", install_id=install_id, undo="Roll back", on_her_own=True,
                           undo_args={"version": manifest.version})
            return {"done": "updated"}
        staged = self.store.stage(package)
        lines = [f"Update {record.name} from {record.version} to {manifest.version}", f"Package: {manifest.id}",
                 "From the catalog" if origin == "catalog" else "Not from the catalog: an outside app always asks",
                 *(f"New: it would also {item}" for item in more), f"Digest: {package.digest}",
                 *(f"File: {file.path} {file.sha256}" for file in package.files)]  # fmt: skip
        decision = await self.gate.check("app.install", install_id, f"update to {manifest.version}")
        if decision.denied:
            shutil.rmtree(staged, ignore_errors=True)
            raise ApiError(403, "forbidden", decision.reason or "June may not update apps now")
        proposal = Proposal(
            id=f"prop_appup_{package.digest[7:19]}", kind="other", title=f"Update {record.name} to {manifest.version}"[:120],
            summary=("It would also " + "; ".join(more))[:200] if more else "An outside app: every update asks",
            details=[ProposalDetail(id=f"new_{n}", label="New", value=item[:200], editable=False) for n, item in enumerate(more)],
            revision=1, can_undo=True, status="waiting",
        )  # fmt: skip
        digest, over = package.digest, record.digest
        installed = self.store.package_dir(install_id)
        old_files = tuple(files_of(installed)[0])

        async def approved() -> tuple[bool, str]:
            from .. import gate as hands

            try:
                if self.get(install_id).digest != over:  # another update (or a roll back) came first: this card is stale
                    return False, "The app changed since this card was made, so nothing changed."
                fresh = read(staged, trusted=origin in ("june", "catalog"), catalog=origin == "catalog")
                if fresh.digest != digest:
                    return False, "The package isn't the one the card showed, so nothing changed."

                async def go() -> None:
                    await self._apply_update(self.get(install_id), fresh, origin, reviewed, new_reach)

                await self.gate.do(decision, hands.Hand("update an app", go), target=install_id, approval=proposal.id)
            except (ManifestError, RunFailed, Exception) as problem:
                return False, f"Nothing changed: {why(problem)}."
            finally:
                shutil.rmtree(staged, ignore_errors=True)
            self.store.did("updated", f"Updated {manifest.name} to {manifest.version}", install_id=install_id, undo="Roll back", entry_key=f"proposal:{proposal.id}",
                           undo_args={"version": manifest.version})
            return True, f"Updated {manifest.name}."

        self.proposals.add(
            proposal, action=approved, on_deny=lambda: shutil.rmtree(staged, ignore_errors=True),
            intent=intents.parts("app.install", install_id, "".join(f"{line}\n" for line in lines), at_least="auth"),
        )
        self._staged[proposal.id] = staged
        self._show(proposal.id, Shown(staged, package.files, installed, old_files))
        return {"done": "asked", "proposal": proposal}

    # --- the files a card shows (contract 0.11: GET /proposals/{id}/files) ----------------------------------------

    def _show(self, proposal_id: str, shown: Shown) -> None:
        """Keep what this card shows, and forget cards whose staged copy is gone (approved, denied or ended)."""
        for gone in [key for key, kept in self._shown.items() if not kept.staged.is_dir()]:
            del self._shown[gone]
        self._shown[proposal_id] = shown

    def _shown_for(self, proposal_id: str) -> Shown:
        shown = self._shown.get(proposal_id)
        if shown is None:
            raise not_found("Package files")  # not an install or update card, or one from before a restart
        if not shown.staged.is_dir():
            del self._shown[proposal_id]
            raise ApiError(404, "not_found", "This card has ended, so its files aren't kept")
        return shown

    def files(self, proposal_id: str) -> list[dict]:
        """The contract's ``[PackageFile]`` for an install or update card. For an update, ``change`` marks each file
        that is ``added``, ``changed`` (its bytes or its mode) or ``removed``; a file left as it was has none."""
        shown = self._shown_for(proposal_id)

        def entry(file: PackageFile) -> dict:
            return {"path": file.path, "size": file.size, "sha256": file.sha256, "text": file.text}

        if shown.old is None:
            return [entry(file) for file in shown.files]
        old = {file.path: file for file in shown.old_files}
        new = {file.path: file for file in shown.files}
        found = []
        for path in sorted(old.keys() | new.keys(), key=lambda name: name.encode("utf-8")):
            if path not in new:
                found.append(entry(old[path]) | {"change": "removed"})
            elif path not in old:
                found.append(entry(new[path]) | {"change": "added"})
            elif (old[path].sha256, old[path].mode) != (new[path].sha256, new[path].mode):
                found.append(entry(new[path]) | {"change": "changed"})
            else:
                found.append(entry(new[path]))
        return found

    def file(self, proposal_id: str, path: str, *, old: bool = False) -> bytes:
        """One file a card lists, as it is in the copy the card pins (``old``: as the installed version had it). Only a
        path on the card's own list is read, and only a text file; bytes that no longer match the list are ``409``."""
        shown = self._shown_for(proposal_id)
        if old and shown.old is None:
            raise ApiError(404, "not_found", "This is an install, so no file has an old version")
        listed = {file.path: file for file in (shown.old_files if old else shown.files)}.get(path)
        if listed is None:
            raise not_found("File")
        if not listed.text:
            raise ApiError(404, "not_found", "This file isn't text, so it isn't shown")
        folder = shown.old if old else shown.staged
        try:
            data = (folder / listed.path).read_bytes()
        except OSError:
            data = b""
        if hashlib.sha256(data).hexdigest() != listed.sha256:
            raise ApiError(409, "conflict", "The app changed since this card was made" if old else "This file isn't the one the card showed")
        return data

    async def _apply_update(self, record: Record, package: Package, origin: str, reviewed: str, new_reach: dict) -> None:
        manifest = package.manifest
        await self.runtime.stop(record.install_id)
        record.version, record.digest, record.name, record.reach = manifest.version, package.digest, manifest.name, new_reach
        record.updated_at, record.reviewed = self._now().isoformat(), reviewed or record.reviewed
        record.hosts = [host.host for host in manifest.hosts]
        before = {account.id for account in record.accounts}
        keep = self.store.replace(record, package)
        try:
            await self._after_update(record, manifest)
        except BaseException:
            await self.runtime.stop(record.install_id)
            restored = self.store.undo_replace(record.install_id, keep)  # a version whose tools don't start doesn't stay
            kinds = {account.id for account in self.store.manifest(restored).accounts}
            for account in [a for a in restored.accounts if a.kind not in kinds and a.id not in before]:  # added meanwhile, of a kind only it had
                self.remove_account(record.install_id, account.id)
            raise
        self.store.settle(record.install_id)

    async def _after_update(self, record: Record, manifest: Manifest) -> None:
        if manifest.tools_run:
            listed = {tool.name: tool for tool in await self.runtime.list_tools(record, manifest)}
            missing = [tool.name for tool in manifest.tools if tool.name not in listed]
            if missing:
                raise RunFailed(f"its tools program doesn't have {', '.join(missing)[:80]}")
            old_pins, old_defs = dict(record.pins), dict(record.tool_defs)
            record.pins = {tool.name: pin(listed[tool.name]) for tool in manifest.tools if tool.name in listed}
            record.tool_defs = {tool.name: definition(listed[tool.name]) for tool in manifest.tools if tool.name in listed}
            # A catalog update with the same reach may still say new things about a tool: those wait, held, with a card.
            changed = {name for name, sha in record.pins.items() if old_pins.get(name, sha) != sha}
            record.held = sorted(changed | (set(record.held) & set(record.pins)))
            record.held_was = {name: record.held_was.get(name, old_defs.get(name, {})) for name in record.held}
            self.store.save(record)
            if changed or record.held:
                self.review_held(record)
        if manifest.view:
            try:
                await self.look(record.install_id)  # the new version's page, not the old one's last view
            except ApiError:
                pass

    def review_held(self, record: Record) -> Proposal | None:
        """The card for an app's held tools, made again when the last one expired, was refused or went in a restart."""
        if not record.held:
            return None
        pins = {name: record.pins.get(name, "") for name in record.held}
        waiting = record.review_id and self.proposals.has(record.review_id) and self.proposals.get(record.review_id).status == "waiting"
        if waiting and record.review_pins == pins:
            return None
        if waiting:  # the tools changed again since that card: it goes, and one with what they say now comes
            self.proposals.expire(record.review_id)
        proposal = self._review_tools(record, list(record.held), record.held_was)
        fresh = self.get(record.install_id)
        fresh.review_id, fresh.review_pins = proposal.id, pins
        self.store.save(fresh)
        return proposal

    def _review_tools(self, record: Record, names: list[str], old_defs: dict) -> Proposal:
        """A card showing what each held tool said before and says now. Approving uses the new words, if they are
        still the ones pinned when it runs."""
        pins = {name: record.pins[name] for name in names}
        lines = [f"{record.name} changed what these tools say", f"App: {record.install_id}"]
        for name in names:
            lines += [f"Tool: {name}", f"Before: {json.dumps(old_defs.get(name, {}), sort_keys=True, ensure_ascii=False)}",
                      f"Now: {json.dumps(record.tool_defs.get(name, {}), sort_keys=True, ensure_ascii=False)}"]  # fmt: skip
        proposal = Proposal(
            id=f"prop_tools_{record.install_id}_{secrets.token_hex(5)}", kind="other",
            title=f"{record.name} changed what {', '.join(names)[:60]} says"[:120], summary="June doesn't use them until you look.",
            details=[ProposalDetail(id=f"tool_{n}", label="Tool", value=name, editable=False) for n, name in enumerate(names)],
            revision=1, can_undo=False, status="waiting",
        )  # fmt: skip

        async def approved() -> tuple[bool, str]:
            # The same check an install passes: Never for new apps (Autonomy) holds the changed tools held, even for a card made before.
            decision = await self.gate.check("app.install", record.install_id, f"changed tools of {record.name}")
            if decision.denied:
                return False, decision.reason or "June may not use changed apps now"
            fresh = self.get(record.install_id)
            if any(fresh.pins.get(name) != sha for name, sha in pins.items()):
                return False, "They changed again since this card was made."
            fresh.held = [name for name in fresh.held if name not in pins]
            fresh.held_was = {name: was for name, was in fresh.held_was.items() if name in fresh.held}
            self.store.save(fresh)
            return True, "June uses them again."

        self.proposals.add(proposal, action=approved, intent=intents.parts("app.install", record.install_id, "".join(f"{line}\n" for line in lines), at_least="auth"))
        return proposal

    def can_put_back(self, install_id: str, aside: str) -> bool:
        folder = self.store.root / ".removed" / aside
        return (aside.startswith(f"{install_id}.") and "/" not in aside and folder.is_dir() and not self.store.taken(folder)
                and not self.store.never_installed(folder))  # fmt: skip

    async def take_back_update(self, install_id: str, version: str) -> Record:
        """What June Did's Roll back: the version before ``version``, while the app is still on it. Its tools room
        stops, so the next call starts the code it rolled back to, and the catalog doesn't put ``version`` in again."""
        if not self.store.has(install_id) or self.store.get(install_id).version != version:
            raise ApiError(409, "conflict", "It changed since, so this can't be undone")
        record = self.roll_back(install_id)
        await self.runtime.stop(install_id)
        return record

    def roll_back(self, install_id: str) -> Record:
        record = self.store.roll_back(install_id)
        if record is None:
            raise ApiError(409, "conflict", "There's no earlier version to go back to")
        self.store.did("changed", f"Rolled {record.name} back to {record.version}", install_id=install_id)
        return record

    def put_back(self, install_id: str, aside: str) -> Record:
        """What June Did's Put back: the app as it was removed, from ``.removed/``. Accounts sign in again."""
        if not (aside.startswith(f"{install_id}.") and "/" not in aside and ".." not in aside):
            raise ApiError(409, "conflict", "This can't be put back")
        folder = self.store.root / ".removed" / aside
        if not folder.is_dir():
            raise ApiError(409, "conflict", "This can't be put back any more")  # gone after 7 days
        if self.store.taken(folder):
            raise ApiError(409, "conflict", "It's installed again")
        if self.store.never_installed(folder):
            raise ApiError(409, "conflict", "It was removed before it finished installing, so it can't be put back")
        try:
            record = self.store.put_back(folder)
        except FileExistsError:
            raise ApiError(409, "conflict", "It's installed again") from None
        self._card_again(record)
        return record

    def _card_again(self, record: Record) -> None:
        """After Put back: the note cards the app had on Today when it was removed come back, a kept one kept. The cards
        that asked to use its tools don't: those proposals ended with the remove, and June asks again if it still needs to."""
        book, now = self.notebook(record.install_id), self._now()
        for note in book.all(now):
            if note.card_id and note.status in ("new", "shown", "kept") and note.priority != "low":
                with contextlib.suppress(Exception):  # the app is back either way; a card that won't come is only a card
                    self.hooks.card(record, note.text, note)
                    if note.status == "kept":
                        self.hooks.keep_again(note.card_id)

    def _cards_of(self, install_id: str) -> list[str]:
        """The cards an app has on Today: each note's, and the one that says its links paused."""
        with contextlib.suppress(Exception):
            book, now = self.notebook(install_id), self._now()
            return [note.card_id for note in book.all(now) if note.card_id] + [f"card_{install_id}_links"]
        return [f"card_{install_id}_links"]

    def _let_go(self, install_id: str) -> None:
        """Withdraw what still waits to act on a removed app: a call of its tools, a link, an update, a mode change.
        Their cards leave Today with them, and none of them can run."""
        for proposal in self.proposals.all("waiting"):
            target = proposal.intent.target if proposal.intent is not None else ""
            if target == install_id or (target.startswith(install_id) and target[len(install_id) : len(install_id) + 1] in ("/", ":", "@")):
                self.proposals.expire(proposal.id)

    # --- remove ---------------------------------------------------------------------------------------

    async def remove(self, install_id: str, *, approval: str = "owner") -> dict:
        """Remove an app. ``approval`` is the owner's own delete from the app's menu (``app.remove``)."""
        from .. import gate as hands

        record = self.get(install_id)
        decision = await self.gate.check("app.remove", install_id, record.name)
        if decision.denied:
            raise ApiError(403, "forbidden", decision.reason or "June may not remove apps now")
        holder: dict = {}
        cards = self._cards_of(install_id)  # read before its notes are put aside

        async def go() -> None:
            await self.runtime.stop(install_id)
            holder["aside"] = self.store.remove(install_id)

        try:
            await self.gate.do(decision, hands.Hand("remove an app", go), target=install_id, approval=approval)
        except Exception as problem:
            raise ApiError(409, "conflict", f"It wasn't removed: {str(problem)[:120]}") from None
        if self.grants is not None:
            for grant in self.grants.active():
                if grant.target.startswith(f"{install_id}/"):
                    self.grants.revoke(grant.id, by="app removed")
        for card_id in cards:  # its note cards leave Today, a kept one too (Put back brings them again)
            self.hooks.uncard(card_id)
        self._let_go(install_id)
        until = (self._now() + dt.timedelta(days=7)).isoformat()
        return self.store.did("removed", f"Removed {record.name}", install_id=install_id, undo="Put back", until=until,
                              undo_args={"aside": holder["aside"].name})

    # --- modes, pause, settings -----------------------------------------------------------------------

    def june_pauses(self, install_id: str, why: str) -> None:
        """June pauses an app herself (a key sent where it shouldn't go). Resuming it is the owner's signed change."""
        try:
            record = self.store.get(install_id)
        except KeyError:
            return
        record.paused, record.paused_by, record.paused_why = True, "june", why[:200]
        record.updated_at = self._now().isoformat()
        self.store.save(record)
        self.store.did("changed", f"Paused {record.name}", install_id=install_id, why=why, on_her_own=True)
        log.warning("paused %s: %s", install_id, why)

    def patch(self, install_id: str, body: dict) -> dict:
        """``PATCH /apps/{id}``. Less applies at once; more is a ``policy.change`` proposal."""
        record = self.get(install_id)
        manifest = self.store.manifest(record)
        proposal = None
        wanted: dict[str, Any] = {}
        if "settings" in body and body["settings"] is not None:
            record.settings = {**record.settings, **self._settings(manifest, body["settings"])}
            if record.problem == NEEDS_SETTINGS and not unset(record, manifest):
                record.problem = ""  # set now: the view draws (``change``), and the background part runs when it's due
        if body.get("notes_muted") is not None:
            record.notes_muted = bool(body["notes_muted"])
        if body.get("mode") is not None:
            if body["mode"] not in MODES:
                raise ApiError(422, "invalid_request", "mode is read_only or ask")
            if body["mode"] == "read_only":
                record.mode = "read_only"
            elif record.mode != "ask":
                wanted["mode"] = "ask"
        if body.get("paused") is True and not record.paused:
            record.paused, record.paused_by, record.paused_why = True, "you", ""
        elif body.get("paused") is False and record.paused:
            if record.paused_by == "june":
                wanted["paused"] = False
            else:
                record.paused, record.paused_by, record.paused_why = False, "", ""
        record.updated_at = self._now().isoformat()
        self.store.save(record)
        if wanted:
            proposal = self._policy_change(record, None, wanted)
        out = {"app": self.view(install_id)}
        if proposal is not None:
            out["proposal"] = proposal
        return out

    @staticmethod
    def _settings(manifest: Manifest, values: dict) -> dict:
        if not isinstance(values, dict):
            raise ApiError(422, "invalid_request", "settings are names and values")
        kept = {}
        for key, value in values.items():
            spec = next((s for s in manifest.settings if s.id == key), None)
            if spec is None:
                raise ApiError(422, "invalid_request", f"{str(key)[:32]} isn't one of its settings")
            text = str(value)
            if spec.kind == "toggle" and text not in ("true", "false"):
                raise ApiError(422, "invalid_request", "true or false")
            if spec.kind == "choice" and text not in spec.choices:
                raise ApiError(422, "invalid_request", "Pick one of its choices")
            if len(text) > 200 or contains_secret(text):
                raise ApiError(422, "invalid_request", "Settings are short and never secrets")
            kept[key] = text
        return kept

    def _policy_change(self, record: Record, account: AccountRecord | None, wanted: dict) -> Proposal:
        """A ``policy.change`` (tier ``auth``, once only) that lets June do more with an app or an account."""
        target = record.install_id + (f"@{account.id}" if account else "")
        text = mode_content(record, account, wanted)
        what = "Let June make changes with" if wanted.get("mode") == "ask" else "Resume"
        name = f"{record.name} ({account.label})" if account else record.name
        proposal = Proposal(
            id=f"prop_pol_{record.install_id}_{(account.id if account else 'app').replace('-', '_')}_{secrets.token_hex(5)}",
            kind="other", title=f"{what} {name}"[:120],
            summary=("Each change still asks, unless you make a grant." if wanted.get("mode") == "ask" else (record.paused_why or "June paused it."))[:200],
            details=[ProposalDetail(id="app", label="App", value=name[:200], editable=False)],
            revision=1, can_undo=True, status="waiting",
        )  # fmt: skip

        async def approved() -> tuple[bool, str]:
            fresh = self.get(record.install_id)
            if account is not None:
                mine = fresh.account(account.id)
                if mine is None or mine.stand_in != account.stand_in:  # the very account the card named, not a newer one
                    return False, "That account is gone."
                if "mode" in wanted:
                    mine.mode = wanted["mode"]
            else:
                if "mode" in wanted:
                    fresh.mode = wanted["mode"]
                if wanted.get("paused") is False:
                    fresh.paused, fresh.paused_by, fresh.paused_why = False, "", ""
            fresh.updated_at = self._now().isoformat()
            self.store.save(fresh)
            return True, "Done."

        self.proposals.add(proposal, action=approved, intent=intents.parts("policy.change", target, text, at_least="auth"))
        return proposal

    # --- accounts -------------------------------------------------------------------------------------

    def add_account(self, install_id: str, kind: str, label: str | None = None, allow_changes: bool = False) -> dict:
        """A new account, ``read_only``. With "Allow changes" on, the answer also holds a ``policy.change`` proposal
        that sets it to ``ask`` once the owner signs it: the switch is a signed change, not a request's word."""
        record = self.get(install_id)
        manifest = self.store.manifest(record)
        spec = manifest.account(str(kind or ""))
        if spec is None:
            raise ApiError(422, "invalid_request", "That isn't one of its kinds of account")
        same = [account for account in record.accounts if account.kind == spec.id]
        if same and not spec.many:
            raise ApiError(409, "conflict", f"{manifest.name} has one {spec.label} account")
        if spec.sign_in == "oauth" and not manifest.tools_url:
            raise ApiError(409, "conflict", "Signing in to an app's own service isn't built yet; key accounts work")
        from .proxy import new_stand_in

        record.accounts_made += 1  # an id is never used again, so an old approval can't reach a newer account
        wanted = (label or "").strip()[:40]
        taken = {a.label.lower() for a in record.accounts}
        if wanted and wanted.lower() in taken:
            raise ApiError(409, "conflict", f"There's already an account called {wanted}")
        if not wanted:
            wanted = spec.label
            number = 2
            while wanted.lower() in taken:
                wanted, number = f"{spec.label} {number}", number + 1
        account = AccountRecord(
            id=f"{spec.id}-{record.accounts_made}", kind=spec.id, label=wanted, stand_in=new_stand_in(),
            token_can_write=spec.token_can_write, made_at=self._now().isoformat(),
        )  # fmt: skip
        record.accounts.append(account)
        record.updated_at = self._now().isoformat()
        self.store.save(record)
        out: dict[str, Any] = {"account": account.api(), "next": "enter_key" if spec.sign_in == "key" else "open_url"}
        if allow_changes:
            out["proposal"] = self._policy_change(record, account, {"mode": "ask"})
        return out

    def put_key(self, install_id: str, account_id: str, key: str) -> None:
        record = self.get(install_id)
        account = record.account(account_id)
        if account is None:
            raise ApiError(404, "not_found", "No account by that id")
        manifest = self.store.manifest(record)
        spec = manifest.account(account.kind)
        if spec is None or spec.sign_in != "key":
            raise ApiError(409, "conflict", "This account signs in another way")
        key = str(key or "").strip()
        if not key or len(key) > 4096 or any(ord(ch) < 32 for ch in key):
            raise ApiError(422, "invalid_request", "Paste the key as it is")
        self.store.put_key(install_id, account_id, key)
        account.status, account.detail = "on", ""
        record.updated_at = self._now().isoformat()
        self.store.save(record)

    def patch_account(self, install_id: str, account_id: str, body: dict) -> dict:
        record = self.get(install_id)
        account = record.account(account_id)
        if account is None:
            raise ApiError(404, "not_found", "No account by that id")
        proposal = None
        if body.get("label") is not None:
            label = str(body["label"]).strip()[:40]
            if label and any(a.label.lower() == label.lower() for a in record.accounts if a.id != account.id):
                raise ApiError(409, "conflict", f"There's already an account called {label}")
            account.label = label or account.label
        if body.get("mode") is not None:
            if body["mode"] not in MODES:
                raise ApiError(422, "invalid_request", "mode is read_only or ask")
            if body["mode"] == "read_only":
                account.mode = "read_only"
            elif account.mode != "ask":
                proposal = self._policy_change(record, account, {"mode": "ask"})
        record.updated_at = self._now().isoformat()
        self.store.save(record)
        out: dict[str, Any] = {"account": account.api()}
        if proposal is not None:
            out["proposal"] = proposal
        return out

    def remove_account(self, install_id: str, account_id: str) -> None:
        record = self.get(install_id)
        account = record.account(account_id)
        if account is None:
            raise ApiError(404, "not_found", "No account by that id")
        self.store.drop_key(install_id, account_id)
        record.accounts = [item for item in record.accounts if item.id != account_id]
        record.updated_at = self._now().isoformat()
        self.store.save(record)
        if self.grants is not None:
            for grant in self.grants.active():
                if grant.target.startswith(f"{install_id}/") and grant.target.endswith(f"@{account_id}"):
                    self.grants.revoke(grant.id, by="account removed")

    # --- the view and the background part -------------------------------------------------------------

    def _data(self, manifest: Manifest) -> dict:
        return self._data_for(list(manifest.reads)) if manifest.reads else {}

    async def look(self, install_id: str, action: str | None = None, values: dict | None = None, *, strict: bool = False) -> list:
        """Run the view: its blocks, kept as the last good view. The view gets the owner's data (the kinds granted),
        its own state, every account's cache and the settings; it has no network."""
        record = self.get(install_id)
        manifest = self.store.manifest(record)
        if not manifest.view:
            return []
        if record.paused:
            raise ApiError(409, "paused", f"{record.name} is paused")
        request: dict[str, Any] = {"state": self.store.state(install_id), "data": self._data(manifest), "today": self._now().date().isoformat()}
        if action:
            request["action"], request["values"] = action, values or {}
        if record.accounts:
            request["accounts"] = [{"id": a.id, "label": a.label, "cache": self.store.cache(install_id, a.id)} for a in record.accounts]
        elif manifest.background:
            request["accounts"] = [{"id": "app", "label": record.name, "cache": self.store.cache(install_id)}]
        if record.settings:
            request["settings"] = record.settings
        try:
            out, _ = await self.runtime.run_part(record, manifest, "view", request)
            if not isinstance(out.get("blocks"), list):  # an empty list is a view; no list at all is a failed run
                raise RunFailed("What it printed has no blocks list")
        except RunFailed as problem:
            if strict:
                raise RunFailed(f"its view didn't run ({str(problem).rstrip('.')[:120]})") from None
            self._view_outcome(install_id, "Couldn't refresh")
            log.info("%s view: %s", install_id, problem)
            return self.store.view(install_id)
        # The same blocks a 0.9 app draws, checked the same way (a block that doesn't fit is dropped on its own), so a
        # form's action can be checked against them when the owner sends it.
        blocks = clean_blocks(out["blocks"])[0]
        if isinstance(out.get("state"), dict):
            try:
                self.store.save_state(install_id, out["state"])
            except ValueError:
                pass
        self.store.save_view(install_id, blocks[:200], record.settings)
        self._view_outcome(install_id, "")
        return blocks[:200]

    async def view_now(self, install_id: str) -> dict:
        """The view, drawn again first when its settings changed since it was last drawn (or it never was). A paused
        app, or one this server can't run, shows its last view without running; a run that fails keeps the last good
        view and is tried again next time."""
        record = self.get(install_id)
        manifest = self.store.manifest(record)
        if (manifest.view and self.status(record, manifest) not in ("paused", "needs_workroom") and not unset(record, manifest)
                and self.store.drawn_with(install_id) != record.settings):
            await self.look(install_id)
        return self.view(install_id)

    async def change(self, install_id: str, body: dict) -> dict:
        """``PATCH /apps/{id}``: ``patch``, then the view drawn with the new settings."""
        out = self.patch(install_id, body)
        if body.get("settings") is not None:
            out["app"] = await self.view_now(install_id)
        return out

    def _view_outcome(self, install_id: str, problem: str) -> None:
        """Only the view's own outcome, on the record as it is now: a run takes seconds, and what changed meanwhile (an
        approval, a pause) stands."""
        try:
            current = self.store.get(install_id)
        except KeyError:
            return
        if current.problem != problem:
            current.problem = problem
            self.store.save(current)

    async def background(self, install_id: str, reason: str = "schedule", *, strict: bool = False) -> list[dict]:
        """One background run per account (or one for the app), each in a fresh room. ``app.run`` passes the gate
        first: a pause stops it. Returns each run's output with its account; notes are checked by the caller."""
        from .. import gate as hands

        record = self.get(install_id)
        manifest = self.store.manifest(record)
        if not manifest.background or record.paused or self.gate.paused or unset(record, manifest):  # app.run is allowed while paused; runs aren't
            return []
        today = self._now().date().isoformat()
        runs = record.runs if record.runs and record.runs[0] == today else [today, 0]
        accounts = [a for a in record.accounts if a.status == "on"] if manifest.accounts else [None]
        outs = []
        started = False
        for account in accounts:
            if runs[1] >= 96 or self.gate.paused or self._paused(install_id):  # paused while an earlier account ran
                break
            decision = await self.gate.check("app.run", record.install_id, f"{record.name} {reason}")
            if not decision.allowed or not self._logged("app.run", record.install_id):
                break
            request: dict[str, Any] = {"now": self._now().isoformat(), "reason": reason, "cache": self.store.cache(install_id, account.id if account else "")}
            if record.last_run:
                request["last_run"] = record.last_run
            if record.settings:
                request["settings"] = record.settings
            if account is not None:
                request["account"] = {"id": account.id, "label": account.label, "token": account.stand_in}
            if not manifest.reaches_internet:
                request["data"] = self._data(manifest)  # only in an app that doesn't reach the internet

            async def go(account=account, request=request):
                return await self.runtime.run_part(record, manifest, "background", request, account=account.id if account else "")

            runs[1] += 1
            started = True
            try:
                out, _ = await self.gate.do(decision, hands.Hand("run an app", go), target=record.install_id)
            except Exception as problem:
                if strict:
                    raise RunFailed(f"its background part didn't run ({why(problem).rstrip('.')[:120]})") from None
                log.info("%s background: %s", install_id, str(problem)[:120])
                continue
            if isinstance(out.get("cache"), dict):
                try:
                    self.store.save_cache(install_id, account.id if account else "", out["cache"])
                except ValueError:
                    pass
            outs.append({"account": account.id if account else "", "out": out})
        if not self.store.has(install_id):  # removed while it ran: nothing it made is kept, and its notes aren't taken
            return []
        fresh = self.get(install_id)
        fresh.runs = runs
        if started:  # a run that never started (no account signed in, the gate said no) keeps its slot for later
            fresh.last_run = self._now().isoformat()
        self.store.save(fresh)
        return outs

    # --- notes ----------------------------------------------------------------------------------------

    def notebook(self, install_id: str) -> NoteBook:
        return NoteBook(self.store.folder(install_id) / "notes.json")

    def notes(self, install_id: str, before: str | None = None, limit: int = 50) -> dict:
        """``GET /apps/{id}/notes``: the last 30 days, newest first."""
        self.get(install_id)
        found = self.notebook(install_id).all(self._now())
        if before:
            ids = [note.id for note in found]
            found = found[ids.index(before) + 1:] if before in ids else []
        limit = max(1, min(int(limit or 50), 200))
        out: dict[str, Any] = {"items": [note.api() for note in found[:limit]]}
        if len(found) > limit:
            out["more"] = True
        return out

    async def run_background(self, install_id: str, reason: str = "schedule", *, strict: bool = False) -> list[Note]:
        """A background run, then its notes: checked, kept, shown, and acted on through links and the gate. ``strict``
        (an install's first run) raises when the run fails."""
        outs = await self.background(install_id, reason, strict=strict)
        taken: list[Note] = []
        for run in outs:
            if not self.store.has(install_id):
                break
            taken += await self.take_notes(install_id, run["account"], run["out"], strict=strict)
        return taken

    async def take_notes(self, install_id: str, account: str, out: dict, *, strict: bool = False) -> list[Note]:
        record = self.get(install_id)
        manifest = self.store.manifest(record)
        now = self._now()
        tools = {}
        for tool in manifest.tools:
            fixed = {tool.money["currency"]} if tool.money and tool.money.get("currency", "").isupper() else set()
            tools[tool.name] = {"schema": record.tool_defs.get(tool.name, {}).get("input_schema") or {}, "fixed": fixed}
        try:
            notes = check_notes(out, app_id=install_id, account=account, tools=tools, hosts=set(record.hosts), now=now)
        except NotesError as problem:
            if strict:  # an install's first run: notes that don't check fail it, as a run that failed does
                raise RunFailed(f"its background part's notes didn't check ({str(problem).rstrip('.')[:120]})") from None
            record.problem = "Couldn't check"
            self.store.save(record)
            log.info("%s notes: %s", install_id, problem)
            return []
        book = self.notebook(install_id)
        self.expire_cards(install_id)
        if len(book.today(now)) + len(notes) > NOTES_A_DAY:
            notes = notes[: max(0, NOTES_A_DAY - len(book.today(now)))]
        fresh_notes = []
        for note, replaced in book.add(notes, now):
            if record.notes_muted:
                note.status = "muted"
                book.update(note, now)
                continue
            if note.priority != "low":
                self.hooks.card(record, note.text, note)  # a repeat replaces its card, with no new push
                if note.priority == "high" and replaced is None and self._high_today(install_id) < HIGH_PUSHES_A_DAY:
                    self.push("apps", f"{record.name}: {note.text}", record, note)
            fresh_notes.append(note)
        if fresh_notes and links_of(record):
            await self.acting.turn(record, [note for note in fresh_notes if note.status not in ("acted", "asked")])
        return fresh_notes

    def expire_cards(self, install_id: str) -> None:
        """Take the cards of notes past their ``expires_at`` off Today."""
        book = self.notebook(install_id)
        now = self._now()
        for note in book.all(now):
            if note.status == "expired" and note.card_id:
                self.hooks.uncard(note.card_id)
                note.card_id = ""
                book.update(note, now)

    def push(self, kind: str, text: str, record: Record, note: Note | None) -> None:
        """A notification, kept in ``outbox.jsonl`` for the push sender (PR 119). In quiet hours it waits until they
        end (``not_before``); an action a grant covered has already run. A note whose app's privacy class stays home
        says only "June has something for you"."""
        now = self._now()
        line = {"kind": kind, "app": record.install_id, "text": text[:200], "at": now.isoformat()}
        if note is not None:
            line["note_id"] = note.id
        if self.hooks.quiet(now):
            later = now
            while self.hooks.quiet(later) and later < now + dt.timedelta(hours=24):
                later += dt.timedelta(minutes=15)
            line["not_before"] = later.isoformat()
        path = self.store.root / "outbox.jsonl"
        self.store._ready()
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(line, sort_keys=True) + "\n")
        self.hooks.push(kind, text, record, note)

    def outbox(self) -> list[dict]:
        path = self.store.root / "outbox.jsonl"
        try:
            return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        except OSError:
            return []

    def _high_today(self, install_id: str) -> int:
        today = self._now().date().isoformat()
        return sum(1 for line in self.outbox() if line.get("kind") == "apps" and line.get("app") == install_id and str(line.get("at", "")).startswith(today))

    def _from_notes(self, since: dt.datetime) -> list[dict]:
        return [item for item in self.store.done(limit=2000) if item.get("trigger") == "app" and item.get("note_id") and str(item["at"]) >= since.isoformat()]

    def acted_today(self, install_id: str | None = None) -> int:
        start = self._now().replace(hour=0, minute=0, second=0, microsecond=0)
        return sum(1 for item in self._from_notes(start) if (install_id is None or item.get("source") == install_id) and item.get("acted"))

    def ran_from_note(self, target: str, arguments: dict, window: dt.timedelta) -> bool:
        key = f"{target} {json.dumps(arguments, sort_keys=True)}"
        return any(item.get("call") == key for item in self._from_notes(self._now() - window))

    def paid_from_notes_today(self) -> int:
        start = self._now().replace(hour=0, minute=0, second=0, microsecond=0)
        return sum(1 for item in self._from_notes(start) if item.get("kind") == "paid" and item.get("acted"))

    def proposals_today(self, install_id: str) -> int:
        record = self.get(install_id)
        today = self._now().date().isoformat()
        return record.note_proposals[1] if record.note_proposals and record.note_proposals[0] == today else 0

    def count_proposal(self, install_id: str) -> None:
        record = self.get(install_id)
        today = self._now().date().isoformat()
        record.note_proposals = [today, self.proposals_today(install_id) + 1]
        self.store.save(record)

    def mode(self, record: Record, account: AccountRecord | None) -> str:
        return mode_of(record, account)

    def prepared(self, record, manifest, tool, account, arguments, kind, target, shown, cost) -> Prepared:
        prepared = Prepared(record, manifest, tool, account, arguments, kind, target, shown, cost=cost)
        if tool.money:
            fixed = tool.money.get("currency", "")
            prepared.currency = fixed if re.fullmatch(r"[A-Z]{3}", fixed) else str(arguments.get(fixed, "")).strip().upper()[:3]
        return prepared

    def due(self, record: Record, manifest: Manifest, now: dt.datetime) -> bool:
        """Whether its background part should run now: its schedule, window and days, 15 minutes apart at least."""
        schedule = manifest.schedule
        if schedule is None or record.paused:
            return False
        local = now.astimezone()
        if schedule.days and local.strftime("%a").lower()[:3] not in schedule.days:
            return False
        if schedule.window:
            start, end = schedule.window
            here = local.strftime("%H:%M")
            inside = start <= here < end if start < end else (here >= start or here < end)
            if not inside:
                return False
        last = dt.datetime.fromisoformat(record.last_run) if record.last_run else None
        if schedule.at:
            today = [local.replace(hour=int(t[:2]), minute=int(t[3:]), second=0, microsecond=0) for t in schedule.at]
            passed = [moment for moment in today if moment <= local]
            return bool(passed) and (last is None or last < max(passed))
        return last is None or now - last >= dt.timedelta(seconds=max(schedule.every, 15 * 60))

    async def run_due(self) -> None:
        """Each app whose background part is due runs once (``app.run`` passes the gate first)."""
        now = self._now()
        for record in self.store.all():
            try:
                manifest = self.store.manifest(record)
            except (OSError, ManifestError):
                continue
            if manifest.background and self.due(record, manifest, now) and (not manifest.needs_workroom or self.runtime.on):
                await self.run_background(record.install_id, "schedule")

    # --- tools ----------------------------------------------------------------------------------------

    def _paused(self, install_id: str) -> bool:
        try:
            return self.store.get(install_id).paused
        except KeyError:
            return True

    def owns(self, name: str) -> bool:
        return self._split(name) is not None

    def _split(self, name: str) -> tuple[str, str] | None:
        if not name.startswith(PREFIX):
            return None
        install, sep, rest = name[len(PREFIX):].partition("__")
        if not sep or install not in self.store.ids():
            return None
        try:
            record = self.store.get(install)
        except KeyError:
            return None
        tool = next((tool for tool in record.tool_defs if model_name(install, tool) == name), None)
        return (install, tool) if tool is not None else (install, rest)

    def definitions(self) -> list[dict]:
        """The tools the model is offered: each running app's tools that its modes allow, with an ``account``
        argument when it has accounts. A held tool, a paused app and a change tool with no account in ``ask`` are
        left out."""
        found = []
        for record in self.store.all():
            if record.paused:
                continue
            try:
                manifest = self.store.manifest(record)
            except (OSError, ManifestError):
                continue
            if not manifest.tools_run or (manifest.needs_workroom and not self.runtime.on):
                continue
            for tool in manifest.tools:
                spec = record.tool_defs.get(tool.name)
                if spec is None or tool.name in record.held:
                    continue
                labels = [a.label for a in record.accounts if a.status == "on" and (not tool.changes or mode_of(record, a) == "ask")]
                if manifest.accounts and not labels:
                    continue
                if not manifest.accounts and tool.changes and record.mode != "ask":
                    continue
                schema = json.loads(json.dumps(spec.get("input_schema") or {"type": "object", "properties": {}}))
                if manifest.accounts:
                    pick = selector(schema)
                    schema.setdefault("properties", {})[pick] = {"type": "string", "enum": labels, "description": f"Which {record.name} account"}
                    schema["required"] = sorted({*schema.get("required", []), pick})
                found.append({
                    "type": "function",
                    "function": {
                        "name": model_name(record.install_id, tool.name),
                        "description": f"From the {record.name} app: {spec.get('description', '')}"[:1000],
                        "parameters": schema,
                    },
                })  # fmt: skip
        return found

    def prepare(self, name: str, arguments: dict, turn: dict | None) -> Prepared | str:
        """Work out a model's call for the gate, or say in words why it can't be made."""
        found = self._split(name)
        if found is None:
            return f"There's no tool called {name}."
        record = self.get(found[0])
        manifest = self.store.manifest(record)
        tool = manifest.tool(found[1])
        if tool is None or tool.name not in record.tool_defs:
            return f"{record.name} has no tool called {found[1]}."
        if record.paused:
            return f"{record.name} is paused."
        if self.gate.paused:  # app.read is allowed while June is paused, but a read sends its words to someone else
            return "June is paused."
        if tool.name in record.held:
            self.review_held(record)  # its card is there, even after a restart or an expiry
            return f"{record.name} changed what {tool.name} says; it waits for their OK."
        arguments = dict(arguments or {})
        account = None
        if manifest.accounts:
            account = record.by_label(str(arguments.pop(selector(record.tool_defs[tool.name].get("input_schema") or {}), "")))
            if account is None:
                on = [a for a in record.accounts if a.status == "on"]
                account = on[0] if len(on) == 1 else None
            if account is None or account.status != "on":
                return f"Say which {record.name} account."
        kind_of = classify(tool, tool.name, record.tool_defs[tool.name].get("hints"))
        if kind_of != "read" and mode_of(record, account) != "ask":
            return f"{record.name} is set to read only, so June can't use {tool.name}."
        if found_secret := contains_secret(json.dumps(arguments, ensure_ascii=False)):
            return f"Those arguments hold something that looks like a secret ({', '.join(found_secret)}), so they don't go to {record.name}."
        target = f"{record.install_id}/{tool.name}" + (f"@{account.id}" if account else "")
        shown = json.dumps(arguments, ensure_ascii=False, sort_keys=True)
        prepared = Prepared(record, manifest, tool, account.id if account else "", arguments, "app.read", target, shown)
        if kind_of == "send":
            prepared.kind, prepared.tier = "message.send", "auth"
        elif kind_of == "spend":
            prepared.kind, prepared.tier = "app.spend", "auth"
            prepared.cost = str(arguments.get(tool.money["amount"], "")).strip() if tool.money else None
            fixed = tool.money.get("currency", "") if tool.money else ""
            prepared.currency = fixed if re.fullmatch(r"[A-Z]{3}", fixed) else str(arguments.get(fixed, "")).strip().upper()[:3]
        elif kind_of == "change":
            prepared.kind, prepared.tier = "app.change", None if tool.undo else "auth"
        elif turn is not None and self.gate.tainted(turn):
            # The exit rule: after outside text, every read asks, showing its arguments, signed with Face ID. The free
            # pass for arguments made only of the owner's words or this app's answers (from_owner_or_app) is off
            # until its word test reads every script and every length.
            prepared.ask_anyway, prepared.tier = True, "auth"
        return prepared

    def still(self, prepared: Prepared) -> str:
        """Just before a call runs, what may have changed since it was checked: the app paused or gone, the tool
        held, the account gone or set to read only. Why it mustn't run, or ""."""
        try:
            record = self.store.get(prepared.record.install_id)
        except KeyError:
            return f"{prepared.record.name} was removed"
        if record.paused:
            return f"{record.name} is paused"
        if record.digest != prepared.record.digest:  # updated or rolled back since: what was approved isn't what would run
            return f"{record.name} changed since this was asked"
        if prepared.tool.name in record.held:
            return f"{record.name} changed what {prepared.tool.name} says"
        account = record.account(prepared.account) if prepared.account else None
        if prepared.account and (account is None or account.stand_in != prepared.record.account(prepared.account).stand_in or account.status != "on"):
            return "That account is gone or signed out"
        if prepared.kind != "app.read" and mode_of(record, account) != "ask":
            return f"{record.name} is set to read only now"
        if self.gate.paused:
            return "June is paused"
        if prepared.kind == "app.read" and not self._logged("app.read", prepared.target):
            return "June can't write her log, so she isn't calling apps"
        return ""

    def _logged(self, kind: str, target: str) -> bool:
        """The start line a "reads" kind (app.read, app.run) doesn't get from the gate, written before it runs. False when
        the log can't be written: then nothing runs (fail closed)."""
        try:
            self.gate.sentinel.begin(kind, target, approval="app")
        except AuditError:
            return False
        return True

    def came_back(self, prepared: Prepared, turn: dict | None, text: str) -> None:
        """What a tool returned is outside text: it taints the turn, and its words count as this app's own answers."""
        if turn is None:
            return
        self.gate.taint(turn, "tool")
        said = turn.setdefault("app_said", {})
        key = f"{prepared.record.install_id}@{prepared.account}"
        said[key] = (said.get(key, "") + "\n" + text)[-50_000:]

    def tool_content(self, prepared: Prepared) -> str:
        return call_content(prepared)
