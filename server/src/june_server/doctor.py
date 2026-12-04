"""``june doctor``: check that June can work, and say what fixes each problem.

One line per check: ``ok`` passed, ``!!`` failed (and the command that fixes it
on the next line), ``??`` worth a look (not counted), ``--`` not set up or not needed. The exit status is 1 when
anything failed.
"""

from __future__ import annotations

import argparse
import dataclasses
import io
import json
import os
import platform
import urllib.error
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from . import CONTRACT_VERSION, __version__, hardening, home_tls, rooms, sandbox, zones
from .autonomy import Autonomy
from .budgets import KEYS, Budgets
from .brain_watch import SWITCH_FIX, first_words, switch_note
from .checks import ANTHROPIC_VERSION, Tools, _kind_of, answer, chromium_installed, claude_answers, healthy, playwright_present
from .config import ConfigError, KeyFileError, Settings, claude_key, claude_key_file, load_settings
from .home import View, load_view, resolve_config
from .pair_page import PLAIN_HTTP_NOTE, plain_http_only
from .saving import FIX, disk_problem
from .probe import models_at
from .sentinel import Sentinel
from .tunnel import CONFIG_FILE, CONNECT_PATHS, is_public_tunnel, read_routes, restart_hint, running_tunnel
from .push import load_apns
from .voice import find_soul
from .wizard import real_tools

BROWSER_FIX = "june install-browser"
BW_FIX = "brew install bitwarden-cli"


@dataclass
class Line:
    what: str
    state: str  # "ok", "fail", "warn" or "skip"
    text: str
    fix: str = ""


def ok(what: str, text: str) -> Line:
    return Line(what, "ok", text)


def fail(what: str, text: str, fix: str) -> Line:
    return Line(what, "fail", text, fix)


def skip(what: str, text: str) -> Line:
    return Line(what, "skip", text)


def warn(what: str, text: str, fix: str = "") -> Line:
    return Line(what, "warn", text, fix)


# What to try for each kind of problem the Claude check can find.
CLAUDE_FIXES = {
    "invalid key": "june setup",
    "not allowed": "june setup",
    "no credit": "add credit at console.anthropic.com, then run june doctor",
    "model not found": "june setup",
    "rate limited": "wait a minute, then run june doctor",
    "no network": "check the internet connection, then run june doctor",
    "server error": "wait a few minutes, then run june doctor",
    "unexpected reply": "run june doctor again, and if it keeps failing, june setup",
}


class Doctor:
    def __init__(self, view: View, tools: Tools, settings: Settings) -> None:
        self.view = view
        self.t = tools
        # The server's own settings, with the data folder made absolute the way the server will see it,
        # so the key is read exactly as the server reads it (config.claude_key). It is never shown.
        self.settings = settings

    def data_folder(self) -> Line:
        folder = self.view.data_dir
        try:
            folder.mkdir(parents=True, exist_ok=True)
            (folder / ".write-test").write_text("")
            (folder / ".write-test").unlink()
        except OSError as problem:
            return fail("Data folder", f"{folder} cannot be written: {problem.strerror or problem}", "june setup")
        return ok("Data folder", f"{folder} can be written")

    def home_wifi(self) -> list[Line]:
        """The server's own key on home Wi-Fi (issue 475): its files' modes and owner, the name on the network, and
        whether it is in use while an https address is set, where it isn't needed."""
        from . import home_tls
        from .home_listener import announcer

        raw = self.view.raw.get("server", {}).get("home_wifi") is True
        if not raw:
            return []
        if self.t.container:
            return [warn("Home Wi-Fi", "Off in a container: behind published ports June can't tell who is calling", "run june setup and pick Tailscale")]
        if self.view.public_url:
            return [warn("Home Wi-Fi", "home_wifi is on, but public_url is set, so the server's own key isn't used",
                         "remove home_wifi, or public_url, with june setup")]
        where = home_tls.folder(self.view.data_dir)
        home = home_tls.current(self.view.data_dir)
        if home is None:
            return [warn("Home Wi-Fi", "No key yet. June makes it when it starts", "june start")]
        lines = []
        if home.key_file.exists() and home_tls._load_key(home.key_file) is None:
            return [fail("Home Wi-Fi", "The key file is there but can't be used, so home Wi-Fi is off. June leaves it alone",
                         "fix its owner or mode, or make a new key with june tls rotate (every phone pairs again)")]
        bad = [p.name for p in (where, home.key_file, home.cert_file) if p.exists() and (p.stat().st_mode & 0o077)]
        if bad or (home.key_file.exists() and home.key_file.stat().st_uid != os.getuid()):
            lines.append(fail("Home Wi-Fi", "The key's files can be read by others, or belong to another account",
                              f"chmod 700 {where} and chmod 600 its files"))
        else:
            lines.append(ok("Home Wi-Fi", f"https as {home.host}, key {home_tls.fingerprint(home.pin)}"))
        if announcer(home.name, ["0.0.0.0"], self.view.port) is None:
            lines.append(warn("Home Wi-Fi", "No dns-sd or avahi-publish, so phones can't find June by its name",
                              "install Avahi (avahi-utils) on Linux"))
        return lines

    def disk(self) -> Line:
        """Whether the disk has room to save what you change. June keeps a reserve there for the changes that make her safer
        (saving.py): a full disk with no reserve left means a pause or a "never send" could be lost in a restart."""
        found = disk_problem(self.view.data_dir)  # the words of the gate's `problem` and of the card on Today, in two halves
        if found is None:
            return ok("Disk", "there is room to save changes")
        what, full = found
        return fail("Disk", what, f"{FIX} Then restart June.") if full else warn("Disk", what, FIX)

    @staticmethod
    def loose(path: Path) -> int | None:
        """The mode of a key file that other users can read, else None."""
        try:
            mode = path.stat().st_mode & 0o777
        except OSError:
            return None
        return mode if mode & 0o077 else None

    def brain(self) -> Line:
        view, settings = self.view, self.settings
        provider = view.provider
        if provider == "local":
            url = str(view.gpu.get("base_url", ""))
            served = models_at(url, timeout=5.0) if url else None
            if served is None:
                return fail("Brain", f"the model server at {url or 'no address'} does not answer", "june setup")
            model = str(view.gpu.get("main_model", ""))
            if model and model not in served:
                return fail("Brain", f"{model} is not on the model server", "june setup")
            return ok("Brain", f"{model or 'the model server'} answers at {url}")
        path = claude_key_file(settings)
        if path is not None and self.loose(path) is not None and zones.held_claude_key(settings) is None:
            return skip("Brain", "not checked until the key file is private (see Key file)")
        try:
            key = claude_key(settings)
        except KeyFileError as problem:  # its words name the file, never its path or what is in it
            return fail("Brain", str(problem), "june setup")
        if provider == "claude" or key:
            if not key:
                return fail("Brain", "Claude has no API key", "june setup")
            model = settings.claude.fast_model
            if isinstance(key, zones.HeldKey):
                return self._claude_through_keys(key, model)
            verdict = claude_answers(key, model)
            if verdict.ok:
                return ok("Brain", f"Claude answers (…{key[-4:]}, {model})")
            return fail("Brain", f"Claude did not answer: {verdict.kind}", CLAUDE_FIXES.get(verdict.kind, "june setup"))
        return fail("Brain", "no brain is set up", "june setup")

    def model_speed(self) -> list[Line]:
        """What the running server saw of the model server: how fast a first word comes, and whether switching
        between the main and the fast model makes the next answer wait while one is unloaded and the other loaded."""
        if self.view.provider != "local":
            return []
        note = switch_note(self.view.data_dir)
        if note:
            return [warn("Models", note, SWITCH_FIX)]
        speeds = first_words(self.view.data_dir)
        if speeds:
            return [ok("Models", "first word in " + ", ".join(f"{seconds:.1f} s ({model})" for model, seconds in sorted(speeds.items())))]
        return []

    def _claude_through_keys(self, key, model: str) -> Line:
        try:
            answered, status, body = zones.claude_answers_through_keys(key, model, ANTHROPIC_VERSION)
        except zones.KeysError as problem:
            return fail("Brain", str(problem), "sudo launchctl kickstart -k system/io.github.gi-os.june-keys")
        if answered:
            return ok("Brain", f"Claude answers through Keys ({model})")
        try:
            said = json.loads(body).get("error")
        except (ValueError, AttributeError):
            said = None
        if isinstance(said, str):  # Keys' own no, in its words
            return fail("Brain", f"Keys: {said}", "see server/docs/zones.md")
        problem = urllib.error.HTTPError("", status, "", {}, io.BytesIO(body))  # type: ignore[arg-type]
        kind = _kind_of(problem)
        return fail("Brain", f"Claude did not answer: {kind}", CLAUDE_FIXES.get(kind, "june setup"))

    def key_file(self) -> Line:
        if self.view.provider == "local":
            return skip("Key file", "not used with a model on this network")
        if zones.held_claude_key(self.settings) is not None:
            return skip("Key file", "Keys holds the Claude key, under its own account")
        path = claude_key_file(self.settings)
        if path is None:
            return skip("Key file", f"the key comes from ${self.settings.claude.api_key_env}, not a file")
        if not path.exists():
            return skip("Key file", f"no key file yet at {path}")
        mode = self.loose(path)
        if mode is not None:
            return fail("Key file", f"{path} can be read by other users (mode {mode:o})", f"chmod 600 {path}")
        return ok("Key file", f"{path} is private")

    def service(self) -> Line:
        view, service = self.view, self.t.service
        up = healthy(view.local_address, timeout=2.0)
        running = service.running() if service else False
        if up:
            how = "in the background" if running else "but not as a background service" if service else ""
            return ok("Service", f"June answers at {view.local_address}" + (f", {how}" if how else ""))
        if running:
            return fail("Service", "started, but June does not answer", "june logs")
        if self.t.container:
            return fail("Service", "June does not answer", "docker compose up -d")
        if service is None:
            return fail("Service", "June does not answer", "june serve")
        return fail("Service", "June is not running", "june start" if service.installed() else "june setup")

    def public_address(self) -> Line:
        address = self.view.public_url
        if not address:
            return skip("Public URL", "not set, so the phone can only reach June on the home network")
        if healthy(address, timeout=5.0):
            return ok("Public URL", f"{address} answers")
        host = urlsplit(address).hostname or ""
        fix = f"tailscale serve --bg {self.view.port}" if host.endswith(".ts.net") else "june setup"
        return fail("Public URL", f"{address} does not answer", fix)

    def phone(self) -> list[Line]:
        """A phone that reaches June only over plain http can't pair or approve: the server takes both over https,
        from this machine or over Tailscale (routes/pairing.py, routes/proposals.py). Said when that is the case."""
        view = self.view
        home = home_tls.ready(view.data_dir, view.home_wifi, self.t.container)
        if plain_http_only(view.public_url, view.host, self.t.container, home_ready=home):
            return [warn("Phone", PLAIN_HTTP_NOTE, "run june setup and pick Tailscale")]
        return []

    def tunnel(self) -> list[Line]:
        """The Claude app's public address carries /mcp, /oauth and /.well-known, and none of the rest of June.

        Read from the config of a cloudflared running here, when it has a route for that address, and
        fetched through the tunnel from this machine. Cloudflare may refuse a fetch from a server (403):
        then the config is the only answer, and without one the doctor says it could not tell."""
        address = self.view.connect_url or (self.view.public_url if is_public_tunnel(self.view.public_url) else "")
        if not address:
            return []
        host = urlsplit(address).hostname or ""
        found = running_tunnel(self.t.processes())
        config = found.config if found else None
        routes = read_routes(config, host) if config else None
        if routes:
            narrow = f"in {config}, keep one rule for {host}, the one that sends it to June, with the line  path: '{CONNECT_PATHS}'  then {restart_hint()}"
        elif found:
            narrow = f"in Cloudflare's dashboard, give {host} the path {CONNECT_PATHS} and no other route"
        else:
            narrow = f"june setup (option 3), or give the tunnel the path {CONNECT_PATHS} and no other route"
        if routes and routes.everything:
            return [fail("Tunnel", f"{config} sends all of {address} to June, not only what the Claude app needs", narrow)]
        health = answer(address, "/healthz")
        if health == 200:
            if routes:  # the file is narrow, so something else carries the address
                narrow = f"{config} has the path, so another route serves {host}: look for it in Cloudflare's dashboard"
            return [fail("Tunnel", f"{address} lets the internet reach all of June, not only what the Claude app needs", narrow)]
        carried = answer(address, "/.well-known/oauth-protected-resource")
        mcp = answer(address, "/mcp")  # June asks for a token here (401): no token needed to check the route

        def missing(code: int | None) -> bool:
            return code is None or code == 404 or code >= 500

        if missing(carried) and missing(mcp):
            if routes and not routes.connect:
                fix = narrow
            elif found:
                fix = f"check that {host} points to the tunnel running here, in Cloudflare's dashboard"
            else:
                fix = f"cloudflared tunnel --config {self.view.path.parent / CONFIG_FILE} run <tunnel name>"
            return [fail("Tunnel", f"{address} does not answer for the Claude app", fix)]
        if missing(carried) or missing(mcp) or (routes and not routes.connect):
            return [fail("Tunnel", f"{address} carries only part of what the Claude app needs (/mcp, /oauth/ and /.well-known/oauth-)", narrow)]
        if health != 404 and routes is None:
            said = f"it answered {health}" if health else "nothing answered"
            return [warn("Tunnel", f"could not tell from here whether {address} lets the internet reach all of June ({said})",
                         f'open {address}/healthz in a browser. A blank page or Not Found is right; {{"ok":true}} means all of June is open')]
        return [ok("Tunnel", f"{address} carries only what the Claude app needs" + (f" ({config})" if routes else ""))]

    def browser(self) -> Line:
        if not playwright_present():
            return skip("Chromium", "this version of June has no browser yet")
        if chromium_installed():
            return ok("Chromium", "installed")
        return fail("Chromium", "not installed, so June cannot browse", BROWSER_FIX)

    def bitwarden(self) -> Line:
        if zones.load(self.settings).keys_on:
            return skip("Bitwarden", "Keys uses it, under its own account")
        found = self.t.which("bw")
        wanted = (self.view.data_dir / "secrets" / "bw_session").is_file()
        if found:
            return ok("Bitwarden", "bw is installed")
        if wanted:
            return fail("Bitwarden", "bw is not installed, and June's browser signs in with it", BW_FIX)
        return skip("Bitwarden", f"bw is not installed. Only needed for sign-ins in June's browser: {BW_FIX}")

    def push(self) -> Line:
        """Push through Apple: set up (a key June can use), not set up, or set up wrong. Nothing about the key is shown."""
        apns, problem = load_apns(self.settings)
        if apns is not None:
            from .push import PushStore

            private = PushStore(self.settings.server.data_dir).settings.private
            mode = (
                "pushes are private: Apple gets no words, and the phone fetches them from home"
                if private
                else "pushes carry their titles and lines, except what stays home (turn on private in the app's notification settings)"
            )
            return ok("Push", f"the APNs key is private and usable, so June can notify you when the app is closed; {mode}")
        if problem:
            return fail("Push", problem, "fix [push] in the config (see server/docs/notifications.md), then run june doctor")
        return skip("Push", "no APNs key is set, so June can't notify you when the app is closed (server/docs/notifications.md)")

    def soul(self) -> Line:
        configured = str(self.view.raw.get("server", {}).get("soul_file", ""))
        found = find_soul(configured, start=self.view.base)
        if found is not None and found.is_file():
            return ok("SOUL.md", str(found))
        # Setup downloads nothing: the installer copies the file from the release (deploy/install.sh).
        return fail("SOUL.md", "not found, so June has no personality", f"run the install line again, or copy SOUL.md from the repository into {self.view.base}")

    def command_sandbox(self) -> Line:
        """Whether commands June runs after your approval are fenced in."""
        if sandbox.disabled():
            return warn("Sandbox", f"{sandbox.OFF_VARIABLE}=off, so commands June runs are not sandboxed", f"unset {sandbox.OFF_VARIABLE}, then restart June")
        kind = sandbox.backend()
        if kind == "seatbelt":
            return ok("Sandbox", "commands run in the macOS sandbox (no network, writes only in the workspace)")
        if kind == "bwrap":
            return ok("Sandbox", "commands run in bubblewrap (no network, writes only in the workspace)")
        if platform.system() == "Linux":
            return warn("Sandbox", "no sandbox here, so commands June runs are not fenced in", "sudo apt install bubblewrap (or your system's package for it)")
        return warn("Sandbox", "the macOS sandbox does not run here (inside another sandbox?), so commands June runs are not fenced in")

    def split(self) -> Line:
        """Whether June's secrets and her Messages reader are out of the server's own account (zones.md)."""
        split = zones.load(self.settings)
        if not split.on:
            return skip("Zones", "off: secrets and Messages are read in the server's own account (server/docs/zones.md)")
        parts = []
        if split.keys_on:
            state = zones.keys_state(split)
            if not state.answered:
                return fail("Zones", "Keys does not answer, so sign-ins, checkouts and a Claude key it holds stop", "sudo launchctl kickstart -k system/io.github.gi-os.june-keys")
            parts.append("Keys holds the secrets")
        if split.messages_on:
            state = zones.reader_state(split)
            if not state.answered:
                return fail("Zones", "the Messages reader does not answer", "sudo launchctl kickstart -k system/io.github.gi-os.june-reader")
            parts.append("the reader has Messages")
        return ok("Zones", "on: " + " and ".join(parts))

    def budgets(self) -> Line:
        """What chat, tasks and calls have used today against their daily token budgets (budgets.py)."""
        if self.view.provider != "claude":
            return skip("Budgets", "not used: June runs on a model at home, so nothing is counted or refused")
        counted = Budgets.read(self.settings.server.data_dir, self.settings.budgets).snapshot()
        parts, spent = [], []
        for name, (used, limit) in counted.items():
            parts.append(f"{name} {used:,} of {limit:,}" if limit else f"{name} {used:,} (no limit)")
            if limit and used >= limit:
                spent.append(KEYS[name])
        text = "tokens used today: " + ", ".join(parts) + ". They reset at midnight"
        if spent:
            return warn("Budgets", text + f". Used up: {', '.join(spent)}", "wait until midnight, or raise it under [budgets] in the config and restart June")
        return ok("Budgets", text)

    def autonomy(self) -> list[Line]:
        """What the policy file says that Settings override, or that makes them stricter (autonomy.py), and, on a
        server whose policy settings moved into Autonomy, what going back to 0.6.0 would lose."""
        data = self.settings.server.data_dir
        lines: list[Line] = []
        if (data / "sentinel.json.before-autonomy").is_file():
            lines.append(ok(
                "Rollback",
                "going back to 0.6.0 or earlier drops the profile, caps and verdicts you set (they now live in autonomy.json, which "
                "0.6.0 doesn't read) unless sentinel.json.before-autonomy is put back as sentinel.json first. "
                "Changes made under Autonomy since the update are not carried back. Steps: server/docs/deploy.md, \"Going back to a version before Autonomy\"",
            ))
        if not (data / "sentinel.json").is_file():
            return lines
        store = Autonomy.open(data, None, currency=self.settings.actions.currency)
        if store.problem:
            return [fail("Autonomy", store.problem, "fix or delete autonomy.json in the data folder"), *lines]
        notes = store.notes(Sentinel(data, repair=False))
        if not notes:
            return [ok("Autonomy", "sentinel.json and the settings agree"), *lines]
        return [*(warn("Autonomy", note, "change it in Settings, or edit sentinel.json") for note in notes), *lines]

    def research(self) -> Line:
        """Research reads the web only in a workroom (server/docs/research.md): without one it isn't offered."""
        level, _, _ = rooms.doctor_line(self.settings)
        if level == "ok":
            return ok("Research", "offered: it reads the web in a room of the workroom")
        return Line("Research", "skip", "not offered: it reads the web only in a workroom, and this server has none (server/docs/workroom.md)")

    def hardening(self) -> list[Line]:
        """File modes, links out of the workspace, synced folders, disk encryption and risky settings (hardening.py)."""
        found = hardening.check_all(self.settings)
        lines = []
        for item in sorted(found, key=lambda item: ("fail", "warn", "ok").index(item.level)):
            if item.level != "ok":
                text = item.what + (f" ({item.path})" if item.path else "")
                lines.append(Line("Hardening", item.level, text, item.fix))
        passed = sum(item.level == "ok" for item in found)
        if passed:
            lines.append(ok("Hardening", f"{passed} check{'' if passed == 1 else 's'} passed"))
        return lines

    def lines(self) -> list[Line]:
        return [
            self.data_folder(),
            self.disk(),
            self.brain(),
            *self.model_speed(),
            self.key_file(),
            self.service(),
            self.public_address(),
            *self.phone(),
            *self.home_wifi(),
            *self.tunnel(),
            self.browser(),
            self.bitwarden(),
            self.push(),
            self.soul(),
            self.command_sandbox(),
            Line("Workroom", *rooms.doctor_line(self.settings)),
            self.research(),
            self.split(),
            self.budgets(),
            *self.autonomy(),
            *self.hardening(),
        ]


def show(line: Line, say) -> None:
    mark = {"ok": "ok ", "fail": "!! ", "warn": "?? ", "skip": "-- "}[line.state]
    say(f"{mark} {line.what:<12} {line.text}")
    if line.fix:
        say(f"{'':<16}Fix: {line.fix}")


def run(argv: list[str], tools: Tools | None = None) -> int:
    """``june doctor``. Returns 1 if any check failed."""
    parser = argparse.ArgumentParser(prog="june doctor", description="Check that June can work, and say how to fix what cannot.")
    parser.add_argument("--config", type=Path, help="settings file (default: found like the server finds it, else in ~/.june)")
    args = parser.parse_args(argv)
    tools = tools or real_tools()
    say = tools.say
    say(f"June {__version__}, API contract v{CONTRACT_VERSION}")

    path = resolve_config(args.config)
    if path is None or not path.is_file():
        show(fail("Config", "no settings file found", "june setup"), say)
        say("1 thing to fix.")
        return 1
    try:
        settings = load_settings(path)
        view = load_view(path)
        settings = dataclasses.replace(settings, server=dataclasses.replace(settings.server, data_dir=view.data_dir))
    except ConfigError as problem:
        show(fail("Config", str(problem), f"open {path} and fix what it says"), say)
        say("1 thing to fix.")
        return 1
    except (OSError, ValueError, TypeError) as problem:
        show(fail("Config", f"cannot read {path}: {problem}", f"open {path} and fix the line it names"), say)
        say("1 thing to fix.")
        return 1
    show(ok("Config", str(path)), say)
    for warning in settings.warnings:
        show(warn("Config", warning, f"fix the spelling in {path}, or take the line out"), say)

    problems = 0
    for line in Doctor(view, tools, settings).lines():
        show(line, say)
        problems += line.state == "fail"
    if problems:
        say(f"{problems} thing{'' if problems == 1 else 's'} to fix.")
        return 1
    say("Everything works.")
    return 0
