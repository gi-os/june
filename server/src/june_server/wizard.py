"""``june setup``: a guided setup that ends with the phone paired.

Six steps, each with a default. Running it again is safe: every step shows the
current value and keeps it when you press Enter, and each finished step is
saved at once, so stopping halfway loses nothing.

Nothing here prints an API key. The key is read with hidden input, saved alone
to ``<data_dir>/secrets/anthropic_key`` (mode 600), and checked with one small
call. Only its last four characters are ever shown.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import segno

from . import catalog, home_tls, tomlwrite
from .checks import Tools, claude_key_works, healthy
from .devices import clean_name, close_window, data_folder, open_window
from .home import (
    CLAUDE_KEY_FILE,
    CLAUDE_MODELS,
    LOCAL_MODELS_URL,
    PAIRING_CODE_FILE,
    View,
    in_container,
    load_view,
    resolve_config,
    write_private,
)
from .pair_page import LOOPBACK, PLAIN_HTTP_NOTE, WILDCARD, base_address, pairing_link, plain_http_only
from .probe import Seen, look_at
from .service import for_this_machine, job_for
from .tomlwrite import DELETE
from .voice import find_soul

STEPS = 6
WAIT_SECONDS = 600  # how long to wait for a phone to pair
ATTEMPTS = 3  # how many times a step asks again after a problem
TAILSCALE_APP = Path("/Applications/Tailscale.app/Contents/MacOS/Tailscale")


@dataclass(frozen=True)
class Runtime:
    """A program that serves models over the OpenAI API."""

    key: str
    name: str
    url: str  # where it listens unless told otherwise
    start: str  # what to say when nothing answers: the first of two lines


LLAMACPP = Runtime("llamacpp", "llama.cpp", "http://localhost:9931/v1", "Start the server first, for example: llama-server -hf ggml-org/gpt-oss-20b-GGUF --alias gpt-oss-20b --jinja -c 65536 -np 2")
LEMONADE = Runtime("lemonade", "Lemonade", "http://localhost:13305/v1", "Lemonade runs as a service on this machine. Check it with: lemonade status")
LMSTUDIO = Runtime("lmstudio", "LM Studio", LOCAL_MODELS_URL, "Start the LM Studio server first, for example: lms server start")
OTHER = Runtime("other", "another server", "", "")
OPEN_RUNTIMES = (LLAMACPP, LEMONADE)


def runtime_of(url: str) -> Runtime:
    """Which runtime an address belongs to, by its port. Anything else is another server."""
    try:
        port = urlsplit(url).port if url else None
    except ValueError:  # a saved address with a bad port must not stop setup from replacing it
        return OTHER
    return next((r for r in (LLAMACPP, LEMONADE, LMSTUDIO) if port and port == urlsplit(r.url).port), OTHER)


def looks_like_ryzen_ai(cpuinfo: Path = Path("/proc/cpuinfo")) -> bool:
    """True on a Linux machine whose processor is named Ryzen AI (the machines Lemonade is made for)."""
    try:
        text = cpuinfo.read_text(errors="replace")
    except OSError:
        return False
    return any("ryzen ai" in line.lower() for line in text.splitlines() if line.startswith("model name"))


def worth_picking(seen: Seen) -> list[str]:
    """The models to choose between. A model the server itself marks as an embedding or reranking model cannot
    chat, so it is left out. A name is never judged by its spelling: an alias may say anything."""
    models = seen.models or []
    return [m for m in models if m not in seen.not_chat] or models


class SetupError(Exception):
    """Setup cannot go on. The message says why, in words for the person running it."""


def real_tools() -> Tools:
    """The tools for a real run: this machine's keyboard, service manager and network."""
    return Tools(
        service=for_this_machine(),
        container=in_container(),
        color=sys.stdout.isatty() and not _no_color(),
    )


def _no_color() -> bool:
    return bool(os.environ.get("NO_COLOR"))


def qr_lines(text: str, color: bool = False, border: int = 2) -> list[str]:
    """A QR code for ``text`` as lines of block characters, two rows of the code per line.

    With ``color`` it is black on white whatever the terminal's theme, which is
    what a phone camera reads best.
    """
    matrix = segno.make(text, error="m", micro=False).matrix
    size = len(matrix)

    def dark(row: int, column: int) -> bool:
        return 0 <= row < size and 0 <= column < size and bool(matrix[row][column])

    lines = []
    for row in range(-border, size + border, 2):
        cells = []
        for column in range(-border, size + border):
            top, bottom = dark(row, column), dark(row + 1, column)
            cells.append("█" if top and bottom else "▀" if top else "▄" if bottom else " ")
        line = "".join(cells)
        lines.append(f"\x1b[30;47m{line}\x1b[0m" if color else line)
    return lines


def normalize_models_url(text: str) -> str:
    """``host:1234`` or ``http://host:1234`` as ``http://host:1234/v1``."""
    text = text.strip().rstrip("/")
    if "://" not in text:
        text = "http://" + text
    if not urlsplit(text).path:
        text += "/v1"
    return text


def clean_public_url(text: str) -> str | None:
    """An https address the phone can open, without a trailing slash, ``/v1`` or ``/pair``; None if it is not one."""
    text = text.strip()
    if "://" not in text:
        text = "https://" + text
    parts = urlsplit(text)
    if parts.scheme != "https" or not parts.hostname:
        return None
    base = base_address(urlunsplit((parts.scheme, parts.netloc.lower(), parts.path, "", "")))
    return base[: -len("/pair")] if base.endswith("/pair") else base


def devices_in(folder: Path) -> dict:
    """The paired devices by token hash, or nothing if the file is not there or not readable."""
    try:
        found = json.loads((folder / "devices.json").read_text())
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


# The home network choice when June serves home Wi-Fi with its own key (not in a container: see reach_home).
HOME_WIFI_CHOICE = (
    "Home network only. Nothing to install. On your Wi-Fi June uses https with its own key, which your phone checks.\n"
    "     Your phone pairs and approves there. No browser on your Wi-Fi: use Tailscale for one."
)


class Wizard:
    def __init__(self, path: Path, tools: Tools, data_dir: Path | None = None) -> None:
        self.path = path
        self.t = tools
        self.data_dir = data_dir  # `june pair --data-dir`: where a server started by hand keeps its data
        self.view: View = load_view(path)
        self.unchecked_public = False  # an address was set but June was not running to answer
        self.phone_moved_from = ""  # the tunnel address the phone used, when this run moved it off

    # --- talking ---------------------------------------------------------------------------

    def say(self, text: str = "") -> None:
        self.t.say(text)

    def title(self, number: int, text: str) -> None:
        self.say()
        self.say(f"{number} of {STEPS}: {text}")

    def text(self, prompt: str, default: str = "") -> str:
        shown = f"{prompt} [{default}]: " if default else f"{prompt}: "
        return self.t.ask(shown).strip() or default

    def yes(self, prompt: str, default: bool = True) -> bool:
        hint = "[Y/n]" if default else "[y/N]"
        while True:
            answer = self.t.ask(f"{prompt} {hint}: ").strip().lower()
            if not answer:
                return default
            if answer in ("y", "yes"):
                return True
            if answer in ("n", "no"):
                return False
            self.say("Please answer y or n.")

    def choose(self, prompt: str, options: list[str], default: int = 1) -> int:
        for number, option in enumerate(options, 1):
            self.say(f"  {number}. {option}")
        while True:
            answer = self.t.ask(f"{prompt} [{default}]: ").strip()
            if not answer:
                return default
            if answer.isdigit() and 1 <= int(answer) <= len(options):
                return int(answer)
            self.say(f"Enter a number from 1 to {len(options)}.")

    def save(self, changes: dict) -> None:
        try:
            raw = tomlwrite.update_file(self.path, changes)
        except ValueError as problem:
            raise SetupError(str(problem)) from None
        except OSError as problem:
            hint = " In Docker, mount the config folder without :ro." if self.t.container else ""
            raise SetupError(f"Could not write {self.path}: {problem.strerror or problem}.{hint}") from None
        self.view = View(self.path, raw)

    # --- the steps --------------------------------------------------------------------------

    def run(self) -> None:
        self.say("June setup")
        self.say("Press Enter to keep the value in [brackets]. You can run this again any time.")
        self.say(f"Settings file: {self.path}")
        self.step_data()
        self.step_name()
        self.step_brain()
        self.step_reach()
        self.step_service()
        self.step_pair()

    # 1. Data folder

    def folder(self, typed: str) -> Path:
        chosen = Path(typed).expanduser()
        return chosen if chosen.is_absolute() else self.view.base / chosen

    def step_data(self) -> None:
        self.title(1, "Where June keeps data")
        self.say("Your wiki, photos and paired phones live here. Back this folder up.")
        before = self.view.data_dir
        current = str(self.view.raw.get("server", {}).get("data_dir") or before)
        for _ in range(ATTEMPTS):
            typed = self.text("Folder", current)
            folder = self.folder(typed)
            try:
                folder.mkdir(parents=True, exist_ok=True, mode=0o700)
                scratch = folder / ".write-test"
                scratch.write_text("")
                scratch.unlink()
                break
            except OSError as problem:
                self.say(f"Could not use {folder}: {problem.strerror or problem}.")
        else:
            raise SetupError("No folder June can write to.")
        self.save({"server": {"data_dir": typed}})
        if self.folder(typed).resolve() != before.resolve() and (before / "devices.json").is_file():
            self.say(f"Your earlier data stays in {before}. Copy it over to keep it.")
        self.ensure_soul()

    def ensure_soul(self) -> None:
        """June's personality file, found where the server will look. It comes with the release: the installer
        copies it from the release's checkout into June's folder (deploy/install.sh), and the compose file mounts it.
        Setup never downloads it."""
        configured = str(self.view.raw.get("server", {}).get("soul_file", ""))
        if find_soul(configured, start=self.view.base) is not None:
            return
        self.say("June's personality file (SOUL.md) is not here, so June works without it.")
        self.say(f"It comes with each release. Run the install line again, or copy SOUL.md from the repository into {self.view.base}.")
        self.say("Run june doctor to check.")

    # 2. Name

    def step_name(self) -> None:
        self.title(2, "Your name")
        name = self.text("What should June call you? (Enter to skip)", self.view.name)
        if name != self.view.name or "name" in self.view.raw.get("you", {}):
            self.save({"you": {"name": name}})

    # 3. Brain

    def step_brain(self) -> None:
        self.title(3, "June's brain")
        self.say("June needs a language model to think with.")
        options = [
            "Claude (Anthropic API key). Easiest. Needs an account and a key from console.anthropic.com.",
            "A model server on this network (llama.cpp, Lemonade, LM Studio or another OpenAI-compatible one).",
            "A model on this computer, with June on the same machine (one machine, nothing else to set up).",
        ]
        default = 2 if self.view.provider == "local" else 1
        picked = self.choose("Pick one", options, default)
        if picked == 1:
            done = self.brain_claude()
        elif picked == 2:
            done = self.brain_local()
        else:
            done = self.brain_one_machine()
        if not done:
            self.say("The brain is not set up yet. Run june setup again to finish it.")

    def read_key(self) -> str:
        try:
            return self.view.new_key_file.read_text().strip()
        except OSError:
            return ""

    def keep_key_file(self) -> bool:
        """Make the saved key file private, so it can be kept. False if that cannot be done (it is not yours, say)."""
        path = self.view.new_key_file
        try:
            if os.name == "posix" and path.stat().st_mode & 0o077:
                os.chmod(path, 0o600)  # the server refuses a key file other people can read
                self.say("Made the key file private (only you can read it).")
        except OSError as problem:
            self.say(f"The saved key file cannot be made private: {problem.strerror or 'not allowed'}.")
            self.say("Paste a new key to replace it.")
            return False
        return True

    def brain_claude(self) -> bool:
        saved = self.read_key()
        self.say("Your key is saved only on this machine, in a file only you can read.")
        self.say("Your messages go to Anthropic when Claude answers. What you keep home in Settings never does.")
        for _ in range(ATTEMPTS):
            if saved:
                self.say(f"A key is saved (…{saved[-4:]}). Press Enter to keep it.")
            typed = self.t.ask_secret("Paste your API key (hidden): ").strip()
            key = typed or saved
            if not key:
                self.say("No key entered.")
                continue
            if not typed and not self.keep_key_file():
                saved = ""  # it cannot be kept; ask for a new key, which is written to a new file
                continue
            verdict = claude_key_works(key)
            if verdict.ok:
                self.say(f"Key works (…{key[-4:]})")
                self.save_claude(key if typed else None)
                return True
            self.say(f"Could not use the key: {verdict.kind}.")
            # A problem on the way (no network, Anthropic down) is not the key's fault: let it be saved.
            if typed and verdict.kind in ("no network", "server error", "rate limited"):
                if self.yes("Save it anyway?", False):
                    self.save_claude(typed)
                    return True
            if not self.yes("Try again?", True):
                break
        return False

    def save_claude(self, key: str | None) -> None:
        claude = self.view.claude
        path = self.view.new_key_file
        if key is not None:
            write_private(path, key + "\n")
        # The file wins over the environment variable, so a key saved here is the one June uses.
        changes = {
            "api_key_file": str(self.view.raw.get("claude", {}).get("api_key_file") or "").strip() or CLAUDE_KEY_FILE,
            **{name: claude[name] for name in CLAUDE_MODELS},
        }
        self.save({"brain": {"provider": "claude"}, "claude": changes})

    def pick_model(self, label: str, models: list[str], default: str) -> str:
        if not models:
            return self.text(f"{label} (its id)", default)
        # With several models and no saved choice among them, nothing is picked for the user: a server may list
        # models that cannot chat (an embedding model) without saying so, and Enter must not save one of those.
        wanted = str(models.index(default) + 1) if default in models else "1" if len(models) == 1 else ""
        if not wanted:
            self.say("Pick a chat model. The list may include models that cannot chat, such as embedding models.")
        while True:
            answer = self.text(f"{label}, number or id", wanted)
            if answer.isdigit() and 1 <= int(answer) <= len(models):
                return models[int(answer) - 1]
            if answer in models:
                return answer
            self.say(f"Pick a number from 1 to {len(models)}, or an id from the list.")

    def pick_runtime(self, current: str) -> Runtime:
        """Which program serves the models. llama.cpp is the default; Lemonade is offered on a Ryzen AI machine
        or when something already answers on its address."""
        here = runtime_of(current) if current else LLAMACPP
        lemonade = here is LEMONADE or looks_like_ryzen_ai() or look_at(LEMONADE.url, timeout=1.0).state != "down"
        choices = [
            (LLAMACPP, "llama.cpp (llama-server). Open source. The default."),
            *([(LEMONADE, "Lemonade. Open source, made by AMD for Ryzen AI machines.")] if lemonade else []),
            (LMSTUDIO, "LM Studio. Free to use, but not open source."),
            (OTHER, "Another server that speaks the OpenAI API (Ollama, vLLM and others)."),
        ]
        self.say("Which program serves the models? June only talks to it. It downloads no models.")
        wanted = next((n for n, (r, _) in enumerate(choices, 1) if r is here), 1)
        return choices[self.choose("Pick one", [text for _, text in choices], wanted) - 1][0]

    def say_not_answering(self, runtime: Runtime, url: str, seen: Seen) -> None:
        self.say(f"Could not reach the model server at {url}.")
        if seen.state == "loading":
            self.say("It answers but is still loading its model. Wait until it is ready, then try again.")
        elif seen.state == "needs key":
            self.say("It asks for an API key, and June does not send one to the model server yet. Start it without one.")
        elif runtime.start:
            self.say(runtime.start)
            self.say("The settings June needs are in server/docs/models.md.")
        elif runtime is OTHER:
            self.say("Start the server first. Ollama is http://localhost:11434/v1.")
            self.say("It must serve the OpenAI API, with tool calls. See server/docs/models.md.")

    def say_models(self, runtime: Runtime, models: list[str]) -> None:
        if not models:
            self.say("The server answers but lists no models.")
            if runtime is LEMONADE:
                self.say("Lemonade lists only models it has downloaded. Run lemonade pull with a model name, then run setup again.")
            elif runtime is LLAMACPP:
                self.say("Start llama-server with a model (-hf or -m). See server/docs/models.md.")
            return
        self.say(f"Found {len(models)} model{'' if len(models) == 1 else 's'}:")
        for number, model in enumerate(models[:30], 1):
            self.say(f"  {number}. {model}")
        if len(models) > 30:
            self.say(f"  …and {len(models) - 30} more. You can type an id.")
        if runtime is LLAMACPP and len(models) == 1:
            self.say("llama-server serves one model. June uses it for both jobs.")
            if "/" in models[0] or models[0].endswith(".gguf"):
                self.say("The name is a file path. Start llama-server with --alias NAME for a shorter one.")

    def brain_local(self) -> bool:
        gpu = self.view.gpu
        current = str(gpu.get("base_url") or "")
        runtime = self.pick_runtime(current)
        kept = current if current and runtime_of(current) is runtime else ""
        url = kept or runtime.url
        for _ in range(ATTEMPTS):
            typed = self.text("Model server address", url)
            if not typed:
                self.say("Type the address, like http://localhost:11434/v1.")
                continue
            url = normalize_models_url(typed)
            seen = look_at(url, timeout=5.0)
            if seen.models is not None:
                break
            self.say_not_answering(runtime, url, seen)
            if not self.yes("Try again?", True):
                return False
        else:
            return False
        models = worth_picking(seen)
        self.say_models(runtime, models)
        main = self.pick_model("Main model", models, str(gpu.get("main_model", "")))
        fast = self.pick_model("Fast model", models, str(gpu.get("fast_model") or main))
        self.save({"brain": {"provider": "local"}, "machines": {"gpu": {"base_url": url, "main_model": main, "fast_model": fast}}})
        return True

    def brain_one_machine(self) -> bool:
        """June and the model runtime on this one computer: loopback addresses, a context that fits the memory,
        and a plain word about what will be slow. Nothing is downloaded or started."""
        try:
            models = catalog.load()
        except catalog.CatalogError as problem:
            self.say(str(problem))
            return False
        total = catalog.memory_gb()
        self.say(f"This computer has {total:g} GB of memory." if total else "Could not read this computer's memory, so June cannot say what fits.")
        start = catalog.where_to_start(total, models)
        if start:
            self.say(f"A good model to start with here: {start.id} ({start.license}, about {catalog.size_text(start.size_gb)}).")
        elif total:
            self.say("None of the models on June's list fits here with the context June needs. Pick a smaller one, or use Claude.")
        gpu = self.view.gpu
        runtime = self.pick_runtime(str(gpu.get("base_url") or ""))
        url = runtime.url.replace("localhost", "127.0.0.1")  # the loopback address: only this computer can reach it
        self.say("Both programs run here, so June talks to the model server on 127.0.0.1 and nothing else can reach it.")
        sized = catalog.context_for(start, total, models) if start and total else None
        if runtime is LLAMACPP and start:
            context, slots = sized or (models.context_tokens, 2)
            self.say("Start it with: " + catalog.llama_command(start, context=context, slots=slots, port=urlsplit(url).port or 9931))
        for _ in range(ATTEMPTS):
            typed = self.text("Model server address", url)
            url = normalize_models_url(typed) if typed else url
            seen = look_at(url, timeout=5.0)
            if seen.models is not None:
                break
            self.say_not_answering(runtime, url, seen)
            if not self.yes("Try again?", True):
                if start:
                    self.save({"brain": {"provider": "local"}, "machines": {"gpu": {"base_url": url, "main_model": start.id, "fast_model": start.id}}})
                    self.say(f"Saved the address and {start.id}. June cannot think until the model server runs. Then check with: june models test")
                return bool(start)
        else:
            return False
        self.say_models(runtime, worth_picking(seen))
        picks = worth_picking(seen)
        wanted = start.id if start and start.id in picks else str(gpu.get("main_model", ""))
        main = self.pick_model("Main model", picks, wanted)
        fast = self.pick_model("Fast model", picks, str(gpu.get("fast_model") or main))
        self.save({"brain": {"provider": "local"}, "machines": {"gpu": {"base_url": url, "main_model": main, "fast_model": fast}}})
        self.say("What will be slow: the model and June share this computer's memory and processor. A long answer, a big mail job and June's browser can slow each other down, and the first answer after a restart waits while the model loads.")
        self.say("Measure it on this machine with: june models test")
        return True

    # 4. How the phone reaches June

    def step_reach(self) -> None:
        self.title(4, "How the phone reaches June")
        self.say("The phone talks to June over the network. How should it get here?")
        home_line = HOME_WIFI_CHOICE if not self.t.container else (
            "Home network only. Nothing to install. Your phone can't pair or approve, and only this machine can use June.\n"
            "     On plain http anyone on the same Wi-Fi can read what the phone and June say to each other, the phone's token included. "
            "Use it only on a Wi-Fi you trust."
        )
        options = [
            home_line,
            "Tailscale. Works anywhere, and your phone can pair and approve. Private and encrypted. Free for personal use.",
            "Tailscale or home Wi-Fi for the phone, and a Cloudflare tunnel for the Claude app. Needs a domain.",
        ]
        public = self.view.public_url
        tunnel = self.view.connect_url or (public and not self.is_tailscale(public))
        default = 3 if tunnel else 2 if public else 1
        picked = self.choose("Pick one", options, default)
        if picked == 2:
            self.reach_tailscale()
        elif picked == 3:
            self.reach_cloudflare()
        else:
            self.reach_home()
        if picked != 3 and self.view.connect_url:
            self.save({"server": {"connect_url": DELETE}})  # no tunnel for the Claude app
        self.check_public(first=True)

    @staticmethod
    def is_tailscale(address: str) -> bool:
        return (urlsplit(address).hostname or "").endswith(".ts.net")

    def reach_home(self) -> None:
        host = self.view.host
        address = host if host not in LOOPBACK | WILDCARD else "0.0.0.0"
        if self.t.container:
            # Behind published ports the server can't tell who is calling, so it never serves home Wi-Fi in a container.
            self.save({"server": {"host": address, "public_url": DELETE, "home_wifi": DELETE}})
            self.say(PLAIN_HTTP_NOTE)
            self.say("To use a phone, run june setup again and pick Tailscale.")
            return
        self.save({"server": {"host": address, "public_url": DELETE, "home_wifi": True}})
        self.say("On your Wi-Fi June uses https with its own key, which the phone checks every time. Browsers aren't")
        self.say("served there: use the app at home, or Tailscale for a browser.")

    def tailscale_program(self) -> str | None:
        found = self.t.which("tailscale")
        if found:
            return found
        return str(TAILSCALE_APP) if TAILSCALE_APP.is_file() else None

    def tailscale_address(self, program: str | None) -> tuple[str | None, str]:
        """This machine's https address on the tailnet, or why there is none."""
        if not program:
            return None, "Tailscale is not installed on this machine."
        result = self.t.run([program, "status", "--json"])
        try:
            status = json.loads(result.stdout)
        except ValueError:
            return None, "Tailscale is not running or not signed in."
        if status.get("BackendState") != "Running":
            return None, "Tailscale is not signed in."
        name = str(status.get("Self", {}).get("DNSName", "")).rstrip(".")
        if not name:
            return None, "Tailscale has no name for this machine. Turn on MagicDNS in its admin page."
        return f"https://{name}", ""

    def reach_tailscale(self) -> None:
        self.say("Tailscale joins your devices in a private network. Put it on this machine and on")
        self.say("your iPhone (tailscale.com/download) and sign in to both.")
        program = self.tailscale_program()
        address, problem = self.tailscale_address(program)
        existing = self.view.public_url if self.is_tailscale(self.view.public_url) else ""
        if address is None:
            self.say(problem)
            typed = self.text("Your June address (https://...), or Enter to use the home network for now", existing)
            address = clean_public_url(typed) if typed else None
            if typed and address is None:
                self.say("That address needs to start with https://. Using the home network for now.")
            if address is None:
                return self.reach_home()
        else:
            port = self.view.port
            self.say(f"This machine is {address} on your tailnet.")
            if self.yes(f"Let your devices open June there? (runs: tailscale serve --bg {port})", True):
                ran = self.t.run([program, "serve", "--bg", str(port)])
                if ran.returncode != 0:
                    self.say("Could not turn that on. Tailscale may need HTTPS turned on for your tailnet.")
                    self.say(f"Run this yourself, then run june setup again: tailscale serve --bg {port}")
        self.save({"server": {"host": "127.0.0.1", "public_url": address, "home_wifi": DELETE}})

    def reach_cloudflare(self) -> None:
        # An older setup sent the phone through this tunnel too, at public_url: it becomes the Claude app's address.
        public = self.view.public_url
        existing = self.view.connect_url or ("" if self.is_tailscale(public) else public)
        self.reach_tailscale()  # the phone: Tailscale, or the home network without it
        if public and not self.is_tailscale(public) and self.view.public_url != public:
            self.phone_moved_from = public
            self.say(f"Your phone uses {public} today. Once the tunnel is narrowed, that address carries only the Claude app,")
            self.say(f"so pair the phone again with {self.view.public_url or 'the home network'} (step 6 shows the link) before you change the tunnel.")
        self.say("The Claude app reaches June through a Cloudflare tunnel on a domain you own.")
        self.say("The tunnel carries only /mcp, /oauth and /.well-known, which is all the app needs. The phone never uses it.")
        if not self.t.which("cloudflared"):
            self.say("cloudflared is not installed here. On a Mac: brew install cloudflared")
        for _ in range(ATTEMPTS):
            typed = self.text("The tunnel's address (https://...)", existing)
            address = clean_public_url(typed) if typed else None
            if address:
                break
            self.say("Enter an address that starts with https://.")
        else:
            self.say("No tunnel for now. Run june setup again when it is ready.")
            self.save({"server": {"connect_url": DELETE}})
            return
        self.narrow_tunnel(address)
        self.say("The API docs page is turned off, since this address is public.")
        self.save({"server": {"connect_url": address, "docs": False}})

    def narrow_tunnel(self, address: str) -> None:
        """Say how to make the tunnel carry only the Claude app's paths: in the config of a cloudflared that
        already runs here, in Cloudflare's dashboard, or in a config written next to June's settings."""
        from .tunnel import CONNECT_PATHS, read_routes, restart_hint, running_tunnel, write_config

        host = urlsplit(address).hostname or ""
        found = running_tunnel(self.t.processes())
        routes = read_routes(found.config, host) if found and found.config else None
        if found and found.config and routes:
            if not routes.everything and routes.connect:
                self.say(f"cloudflared runs here with {found.config}, which already carries only what the Claude app needs.")
                return
            if routes.everything:
                self.say(f"cloudflared runs here with {found.config}, which sends all of {host} to June.")
            else:
                self.say(f"cloudflared runs here with {found.config}, which does not carry all the Claude app needs from {host}.")
            self.say(f"Keep one rule for {host} in that file, the one that sends it to June, and add this line to it (in place of any path line):")
            self.say(f"    path: '{CONNECT_PATHS}'")
            if not routes.catch_all:
                self.say("And end its ingress list with:")
                self.say("  - service: http_status:404")
            self.say(f"Then {restart_hint()}.")
            return
        if found and found.config:
            self.say(f"cloudflared runs here with {found.config}, which has no route for {host}. Add these lines above its last rule:")
            self.say(f"  - hostname: {host}")
            self.say(f"    path: '{CONNECT_PATHS}'")
            self.say(f"    service: http://127.0.0.1:{self.view.port}")
            self.say(f"Then {restart_hint()}.")
            return
        if found:
            self.say(f"cloudflared runs here with its routes in Cloudflare's dashboard. There, give {host} this path, and add no other route:")
            self.say(f"  {CONNECT_PATHS}")
            return
        written = write_config(self.path.parent, address, self.view.port)
        self.say(f"Wrote {written}. Run the tunnel with it: cloudflared tunnel --config {written} run <tunnel name>")
        self.say("If you made the tunnel in Cloudflare's dashboard, give June's hostname this path there, and add no other route:")
        self.say(f"  {CONNECT_PATHS}")

    def check_public(self, first: bool) -> None:
        address = self.view.public_url
        if not address:
            return
        if healthy(address, timeout=5.0):
            self.say(f"{address} answers.")
            self.unchecked_public = False
        elif first:
            self.say(f"{address} does not answer yet. That is normal until June is running.")
            self.say("I will check again after it starts.")
            self.unchecked_public = True
        else:
            self.say(f"{address} still does not answer. Run june doctor for help.")

    # 5. Background

    def wait_until_up(self) -> bool:
        for _ in range(40):
            if healthy(self.view.local_address, timeout=1.0):
                return True
            self.t.sleep(0.5)
        return False

    def step_service(self) -> None:
        self.title(5, "Run in the background")
        service = self.t.service
        if service is None:
            if self.t.container:
                self.say("In Docker, compose keeps June running: docker compose up -d")
            else:
                self.say("This system cannot run June in the background by itself. Start it with: june serve")
            return
        self.say("June can start when you log in and start again if it stops.")
        if not self.yes("Run June in the background?", True):
            self.say("Start it any time with: june serve")
            return
        if service.installed():
            self.say("Restarting June with the new settings.")
        job = job_for(self.path, self.view.base)
        if not service.install(job):
            self.say("Could not start the background service. Try june serve, then run june doctor.")
            return
        if self.wait_until_up():
            self.say("June is running.")
        else:
            self.say("June did not answer yet. See what it says: june logs")
        self.say("Stop it with: june stop")
        self.say("Start it again with: june start. It also starts at login.")
        if note := service.note():
            self.say(note)
        if self.unchecked_public:
            self.check_public(first=False)

    # 6. Pair

    def read_code(self) -> str | None:
        try:
            return (data_folder(self.view, self.data_dir) / PAIRING_CODE_FILE).read_text().strip() or None
        except OSError:
            return None

    def step_pair(self) -> None:
        self.title(6, "Pair your phone")
        self.say("The June app needs to be on the phone first. See docs/setup.md if it is not.")
        if self.t.container:
            # Setup runs in a one-off container, and June is started after it. Nothing could answer a phone yet.
            self.say("Start June, then open pairing and scan the code:")
            self.say("  docker compose up -d")
            self.say("  docker compose run --rm june june pair")
            self.say()
            self.say("All set. Run june doctor any time to check that everything works.")
            return
        if self.phone_moved_from:
            self.say(f"Pair your phone again: it used {self.phone_moved_from}, which will carry only the Claude app.")
        if not self.pair():
            self.say("You can pair later with: june pair")
            return
        if self.phone_moved_from:
            self.say("The phone has its new address. Now narrow the tunnel as step 4 said.")
        self.say()
        self.say("All set. Run june doctor any time to check that everything works.")

    def pair(self) -> bool:
        """Open pairing for ten minutes, show the code (and a link and QR code when a phone can use one), and wait."""
        view = self.view
        folder = data_folder(view, self.data_dir)
        if not self.t.container and not healthy(view.local_address, timeout=2.0):
            self.say("June is not running, so a phone can't pair yet.")
            self.say("Start it with june start (or june serve), then run june pair.")
            return False
        host: str | None = view.host
        home_ready = home_tls.ready(folder, view.home_wifi, self.t.container)
        if plain_http_only(view.public_url, host, self.t.container, home_ready=home_ready):
            # The server refuses a pairing that comes over plain http (routes/pairing.py), so no link would work.
            self.say(PLAIN_HTTP_NOTE)
            self.say("To pair a phone, run june setup and pick Tailscale. Here is the code for a client on this machine:")
            host = None
        elif not view.public_url and host in LOOPBACK:
            self.say("June only listens on this machine, so there is no link for a phone.")
            self.say("Run june setup and pick another way to reach it. Here is the code for a client on this machine:")
            host = None
        self.say(f"Data folder: {folder}")
        known = set(devices_in(folder))
        window = open_window(folder, WAIT_SECONDS)
        code = window.code
        shown: str | None = None
        try:
            for _ in range(WAIT_SECONDS):
                code = self.read_code() or code
                if code != shown:
                    home = home_tls.current(folder) if home_ready else None
                    link = pairing_link(code, view.public_url, host, view.port, home=home) if host is not None or home is not None else None
                    self.show_link(link, first=shown is None, code=code, typed=home_tls.typed_string(code, home.spki) if home else "")
                    shown = code
                paired = {token: info for token, info in devices_in(folder).items() if token not in known}
                if paired:
                    name = clean_name(next(iter(paired.values())).get("device_name")) or "Your phone"
                    self.say(f"Paired: {name}. Pairing is closed again.")
                    return True
                self.t.sleep(1)
        except KeyboardInterrupt:
            self.say()
            self.say("Stopped waiting. Pairing is closed.")
            return False
        finally:
            close_window(folder)  # the code does not stay on disk after this command
        self.say("No phone paired yet. Pairing is closed. Run june pair to open it again.")
        return False

    def show_link(self, link: str | None, first: bool, code: str = "", typed: str = "") -> None:
        if link is None:
            self.say("Pairing is open for 10 minutes." if first else "The pairing code changed. Use this one:")
        else:
            self.say("Pairing is open for 10 minutes. Scan this with the iPhone camera, or open the link on the phone:" if first else "The pairing code changed. Use this one:")
            self.say()
            for line in qr_lines(link, self.t.color):
                self.say("  " + line)
            self.say()
            self.say(f"  {link}")
        if code:
            self.say(f"  Code: {code}")
        if typed:
            self.say(f"  Typing the code instead? The phone shows this first, and it must match: {typed}")
        self.say()
        if first:
            self.say("Waiting for the phone... (Ctrl+C to stop waiting)")


def run(argv: list[str], tools: Tools | None = None) -> int:
    """``june setup``."""
    parser = argparse.ArgumentParser(prog="june setup", description="Set up June: data, brain, phone access, background service, pairing.")
    parser.add_argument("--config", type=Path, help="settings file (default: found like the server finds it, else in ~/.june)")
    args = parser.parse_args(argv)
    tools = tools or real_tools()
    path = resolve_config(args.config, create=True)
    try:
        Wizard(path, tools).run()
    except (SetupError, ValueError) as problem:
        print(f"june setup: {problem}", file=sys.stderr)
        return 1
    except (EOFError, KeyboardInterrupt):
        print("\nStopped. What you finished is saved. Run june setup to go on.", file=sys.stderr)
        return 1
    return 0
