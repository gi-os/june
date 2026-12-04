"""What June has right now, read from live state: the answer to "what can you do" and "why can't you reach X".

It is a tool (``what_i_can_do``), not a block in every prompt: the tool's definition costs a few dozen tokens a
turn and the summary is read only when she needs it, where a block would cost a few hundred tokens on every turn.

Nothing here is written by hand. Each line comes from what the server holds at that moment: the tools offered,
the connectors in Setup and the tool servers in the config (with the reason one is down), the commands that run
at once, the home machines in the config, the workspace folders, which models are ready, and what the privacy
settings keep from the cloud. A cloud model is never told an address, a count of items, a connector's detail
(it can name a host) or a tool server's error, and a source the privacy settings keep home is only "kept home".

Tools are offered whether or not they can work, so "Won't work right now" names the offered ones that can't and
why: the browser without Chromium, sign-in and paying with the password manager locked, mail, Messages and the
calendar with nothing connected. She asks for that one thing instead of calling the tool and giving up.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from collections.abc import Iterable

from . import checks
from .brain import AGENT_TOOL_NAMES, BROWSER_TOOL_NAMES
from .commands import SAFE, SAFE_GIT, TIMEOUT_SECONDS
from .passwords import PasswordsUnavailable

log = logging.getLogger("june.capabilities")

GROUPS = (
    ("memory", {"search_memory", "remember"}),
    ("home server", {"run_command", "read_file", "write_file", "list_files"}),
    ("skills", {"read_skill", "save_skill"}),
    ("mail, Messages, calendar, their day, what June did, drafts, reminders and the schedule", AGENT_TOOL_NAMES),
    ("browser (the public web only, never the home network)", BROWSER_TOOL_NAMES),
)
_FROM_SERVER = re.compile(r"^From the (\S+) tool server\.")
MOST_FOLDERS = 20


def _where(turn: dict) -> str:
    """Where the model that asked runs. A Desk task's turn names no brain, but a cloud one always withholds something."""
    brain = turn.get("brain")
    if brain is not None:
        return getattr(brain, "where", "local")
    return "cloud" if turn.get("withheld") else "local"


def _tools(offered: Iterable[dict]) -> tuple[list[str], Counter[str]]:
    """The tools offered this turn, in groups, and how many each tool server gave."""
    names: list[str] = []
    servers: Counter[str] = Counter()
    for tool in offered:
        function = tool.get("function") or {}
        name = function.get("name", "")
        if name.startswith("mcp__"):
            found = _FROM_SERVER.match(function.get("description") or "")
            servers[found.group(1) if found else name.split("__")[1]] += 1
        elif name and name != "what_i_can_do":
            names.append(name)
    lines, left = [], set(names)
    for label, members in GROUPS:
        mine = [name for name in names if name in members]
        if mine:
            lines.append(f"- {label}: {', '.join(mine)}")
            left -= set(mine)
    if left:
        lines.append(f"- other: {', '.join(name for name in names if name in left)}")
    return lines, servers


def _brains(state, where: str) -> list[str]:
    settings = state.settings
    lines = [
        "- answering now: "
        + (f"Claude ({_model(state, where)}), in the cloud" if where == "cloud" else f"the model at home ({settings.gpu.main_model})")
    ]
    if state.on_claude:
        lines.append("- this server runs on Claude: there is no model at home")
        return lines
    lines.append(f"- model at home: {'ready' if state.local_brain is not None else 'not set up ([machines.gpu] base_url)'}")
    claude = state.claude_brain(settings.claude.default_model)
    if claude is None:
        lines.append(f"- Claude: not set up ({state.claude_problem or 'no key'})")
        return lines
    cloud = state.privacy.settings.cloud
    allowed = {"never": "off in privacy", "ask": "asks them first", "allowed": "allowed"}.get(cloud, cloud)
    lines.append(f"- Claude ({settings.claude.default_model}, {settings.claude.hard_model} for hard tasks): key set, cloud {allowed}")
    lines.append("- when the model at home gets stuck, the turn goes to Claude by itself if privacy allows it")
    return lines


def _model(state, where: str) -> str:
    return state.settings.claude.default_model if where == "cloud" else state.settings.gpu.main_model


def _commands() -> list[str]:
    return [
        f"- run at once: {', '.join(sorted(SAFE))} (ping only -c up to 5), and local git ({', '.join(sorted(SAFE_GIT))})",
        "- those read only inside your workspace",
        "- anything else (installs, restarts, the network, paths outside the workspace) is an approval card, "
        f"and runs when they approve. Every command stops after {TIMEOUT_SECONDS} s",
    ]


def _sources(state) -> list | None:
    try:
        return list(state.onboarding.setup().sources)
    except Exception as problem:  # a reader that can't answer: say so, don't fail the tool
        log.warning("Couldn't read the connectors for what_i_can_do: %s", type(problem).__name__)
        return None


def _kept(source, withheld: frozenset[str]) -> bool:
    """Whether a Setup source is kept home from the cloud: its category is never sent, or its space is kept."""
    return source.id in withheld or (getattr(source, "space", None) or "") in withheld


def _not_working(state, offered: set[str], sources: list | None, withheld: frozenset[str] = frozenset()) -> list[str]:
    """The offered tools that can't work right now, and why, each in a few words. For a cloud model, nothing about
    a source that is kept home from it."""
    lines = []
    if offered & BROWSER_TOOL_NAMES:
        if not checks.playwright_present():
            lines.append("- the browser: the playwright package isn't installed on the home server")
        elif not checks.chromium_installed():
            lines.append("- the browser: Chromium isn't installed on the home server (playwright install chromium)")
        elif getattr(state.browser, "state", "") in ("yours", "needs_you"):
            lines.append("- the browser: they have it right now; wait until they hand it back")
    if offered & {"browser_sign_in", "browser_pay"}:
        try:
            state.passwords._session()
        except PasswordsUnavailable as problem:
            lines.append(f"- browser_sign_in, browser_pay: {problem}")
        except Exception:
            lines.append("- browser_sign_in, browser_pay: the password manager couldn't be checked")
    if sources is not None:
        on = {source.id for source in sources if source.status == "on"}
        inbox = {"mail", "messages"} - withheld
        if offered & {"search_messages", "read_message"} and inbox and not on & inbox:
            names = " or ".join({"mail": "mail", "messages": "Messages"}[kind] for kind in sorted(inbox))
            lines.append(f"- search_messages, read_message: no {names} connected (Setup in the app)")
        if "calendar" in offered and "calendar" not in withheld and "calendar" not in on:
            lines.append("- calendar: no calendar connected (Setup in the app)")
    return lines


def _connectors(sources: list | None, where: str = "local", withheld: frozenset[str] = frozenset()) -> list[str]:
    if sources is None:
        return ["- couldn't read them right now"]
    lines = []
    home = where == "local"
    for source in sources:
        if not home and _kept(source, withheld):
            lines.append(f"- {source.name}: kept home from the cloud")
            continue
        count = f", {source.items} items" if home and source.status == "on" and source.items else ""
        detail = f" ({source.detail})" if home and source.detail else ""  # a detail can name a host
        lines.append(f"- {source.name}: {source.status}{count}{detail}")
    lines.append("- one that is off is turned on from Setup in the app")
    return lines


def _servers(state, servers: Counter[str], where: str = "local") -> list[str]:
    configured = list(state.settings.mcp.servers)
    if not configured:
        return ["- none set up. One goes in [[mcp.servers]] in the config"]
    lines = []
    links = getattr(state.mcp, "_links", {})
    for server in configured:
        count = servers.get(server.name, 0)
        if count:
            asks = "each call asks first" if server.approve == "all" else "runs without asking"
            lines.append(f"- {server.name}: {count} tools, {asks}")
        else:
            why = (getattr(links.get(server.name), "_why", "") if where == "local" else "") or "not signed in, or not answering"
            lines.append(f"- {server.name}: no tools right now ({why})")
    return lines


def _machines(state, where: str) -> list[str]:
    settings = state.settings
    home = where == "local"  # a cloud model is never told an address
    gpu = settings.gpu.base_url
    mac = settings.mac.ssh_host
    return [
        "- the home server: where your commands, files and browser run",
        f"- the GPU box: {(gpu if home else 'set') if gpu else 'not in the config ([machines.gpu] base_url)'}",
        f"- the Mac: {(mac if home else 'set') if mac else 'not in the config ([machines.mac] ssh_host)'}",
        "- anything else on the home network (a media server, a NAS) has no connector: find its address with "
        "search_memory, reach it with run_command (ping -c 3 runs at once, curl asks first), or ask them for it",
    ]


def _workspace(state) -> list[str]:
    workspace = state.commands.workspace
    try:
        folders = sorted(p.name + "/" for p in workspace.iterdir() if p.is_dir() and not p.name.startswith("."))
    except OSError:
        folders = []
    if not folders:
        return ["- empty so far"]
    more = f" and {len(folders) - MOST_FOLDERS} more" if len(folders) > MOST_FOLDERS else ""
    return [f"- folders: {', '.join(folders[:MOST_FOLDERS])}{more}"]


def _gate(state, where: str = "local") -> list[str]:
    """Whether the gate lets her act at all: paused (reads only), or stopped by a policy file it can't read.

    A policy file that can't be read stops reads too, so the gate refuses this tool then, with the same words;
    the line here is for the moment it breaks while she is already answering."""
    try:
        status = state.gate.sentinel.summary()
    except Exception as problem:  # the gate's own state can't be read: say so, don't guess
        log.warning("Couldn't read the gate for what_i_can_do: %s", type(problem).__name__)
        return ["- couldn't read the gate's state right now"]
    if status.get("policy_problem"):
        return ["- stopped: June's policy file can't be read, so she does nothing, reading included, until it is fixed"]
    if status.get("log_problem"):
        return ["- stopped: June can't write her log, so she does nothing but read until it is fixed"]
    if status.get("paused"):
        # The owner's own words for the pause can say anything (where they are): only the model at home reads them.
        why = f" ({status['paused_reason']})" if where == "local" and status.get("paused_reason") else ""
        return [f"- paused{why}: reading still works, everything else waits until they resume"]
    return ["- open: every action still passes the gate, and some ask first"]


def _privacy(state, where: str) -> list[str]:
    settings = state.privacy.settings
    lines = [f"- cloud: {settings.cloud}"]
    if settings.never_send:
        lines.append(f"- never sent to the cloud: {', '.join(settings.never_send)}, and recordings")
    spaces = state.privacy.kept_spaces()
    if spaces:
        lines.append(f"- spaces kept home: {', '.join(spaces)}")
    if where == "cloud":
        lines.append("- you are in the cloud now, so what is kept home is left out of what you see")
    return lines


def summary(state, turn: dict, offered: Iterable[dict]) -> str:
    """The whole summary, as short lines under a few headings."""
    where = _where(turn)
    withheld = frozenset(turn.get("withheld") or ()) if where == "cloud" else frozenset()
    offered = list(offered)
    tools, servers = _tools(offered)
    names = {(tool.get("function") or {}).get("name", "") for tool in offered}
    sources = _sources(state)
    sections = [
        ("Gate", _gate(state, where)),
        ("Models", _brains(state, where)),
        ("Tools this turn", tools),
        ("Won't work right now", _not_working(state, names, sources, withheld)),
        ("Commands", _commands()),
        ("Connectors", _connectors(sources, where, withheld)),
        ("Tool servers", _servers(state, servers, where)),
        ("Home machines", _machines(state, where)),
        ("Workspace", _workspace(state)),
        ("Privacy", _privacy(state, where)),
    ]
    return "\n\n".join(f"{title}:\n" + "\n".join(lines) for title, lines in sections if lines)
