"""``june app import-truffle``: a Truffle remote-connector manifest as a June connector package.

Truffle (Deepshard) describes an app in ``truffile.yaml``. The format is public: the SDK repository
(github.com/deepshard/truffile, MIT, read at cda5146 of 2026-11-06) and its docs (github.com/deepshard/docs,
``sdk/accounts.mdx``, ``sdk/install-steps.mdx``, read at 356ab6a of 2026-11-14). A remote connector is
``truffile_version: 5`` with ``metadata.foreground.connector.upstream_url``, an MCP server elsewhere; its sign-in is a
step of ``type: oauth``.

Only remote connectors are imported. A Truffle app with a process (its own code) or a background part needs
Truffle's runtime library, whose license is unclear, so it is refused. Nothing of Truffle's code is copied or run.

| Truffle | June |
|---|---|
| ``metadata.name`` | ``app.name`` |
| ``metadata.bundle_id`` | ``app.id``: ``truffle.`` and its last part, in lower case |
| ``metadata.description`` | ``app.does``, cut to 120 |
| ``metadata.foreground.connector.upstream_url`` | ``tools.url``, https only |
| the ``oauth`` step's scopes | ``accounts[].scopes_write``. Truffle doesn't split read from write, so the token can write even in read only |
| the ``oauth`` step's ``authorization_server_metadata_endpoint`` or ``auth_endpoint`` | ``accounts[].issuer``, its origin |
| ``connections: multi`` | ``accounts[].many = true`` |
| ``redirect_uri`` | June's own callback, so dropped |
| client secrets and ids, env vars, ``bash``/``files``/``text``/``welcome`` steps, ``icon_file``, identity, transport, overlay, ``alias_from`` | dropped, and listed |

The result is version ``0.1.0``, publisher "Imported from Truffle": an outside app until someone reviews it into the
catalog. Values of dropped fields are never printed, only their names.

``truffile.yaml`` is YAML. The server has no YAML library, so ``load_yaml`` reads the block style these manifests use
(mappings, lists, plain and quoted scalars, empty ``{}`` and ``[]``, and flat lists like ``[a, b]``) and refuses the
rest (anchors, tags, ``|`` and ``>`` blocks, flow mappings) with the line number.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from .. import tomlwrite
from .manifest import ManifestError, host_ok, parse

MOST_BYTES = 256 * 1024
PUBLISHER = "Imported from Truffle"
REFUSED = "Only Truffle's remote connectors can be imported"


class TruffleError(ValueError):
    """A manifest that can't be imported. The message says why, in plain words."""


# --- a small YAML reader ------------------------------------------------------------------------


class YamlError(TruffleError):
    pass


def _strip_comment(line: str) -> str:
    quote = None
    for at, char in enumerate(line):
        if quote:
            if char == quote:
                quote = None
        elif char in "'\"":
            quote = char
        elif char == "#" and (at == 0 or line[at - 1] in " \t"):
            return line[:at]
    return line


def _lines(text: str) -> list[list]:
    out: list[list] = []
    for number, raw in enumerate(text.splitlines(), 1):
        line = _strip_comment(raw).rstrip()
        if not line.strip():
            continue
        lead = line[: len(line) - len(line.lstrip())]
        if "\t" in lead:
            raise YamlError(f"line {number}: tabs aren't read, only spaces")
        if line.strip() in ("---", "...") and not out:
            continue
        if line.strip() in ("---", "..."):
            raise YamlError(f"line {number}: only one document is read")
        out.append([len(lead), line.strip(), number])
    return out


_KEY = re.compile(r"""^("(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[^\s:'"#\[\]{},&*!|>?][^:]*?)\s*:(?:\s+|$)""")


def _split_key(content: str, number: int) -> tuple[str, str] | None:
    found = _KEY.match(content)
    if not found:
        return None
    key = found.group(1)
    if key[0] in "'\"":
        key = _scalar(key, number)
    return str(key), content[found.end():]


def _scalar(text: str, number: int):
    text = text.strip()
    if text[:1] in ("&", "*", "!", "|", ">", "?", "%", "@", "`"):
        raise YamlError(f"line {number}: anchors, tags and block text aren't read")
    if text.startswith('"'):
        if not text.endswith('"') or len(text) < 2:
            raise YamlError(f"line {number}: a quote that isn't closed")
        try:
            return json.loads(text)
        except ValueError:
            raise YamlError(f"line {number}: a quoted value that can't be read") from None
    if text.startswith("'"):
        if not text.endswith("'") or len(text) < 2:
            raise YamlError(f"line {number}: a quote that isn't closed")
        return text[1:-1].replace("''", "'")
    if text == "{}":
        return {}
    if text.startswith("{"):
        raise YamlError(f"line {number}: flow mappings aren't read")
    if text.startswith("["):
        if not text.endswith("]"):
            raise YamlError(f"line {number}: a list that isn't closed")
        inner = text[1:-1].strip()
        if not inner:
            return []
        if any(mark in inner for mark in "[]{}"):
            raise YamlError(f"line {number}: nested flow lists aren't read")
        return [_scalar(part, number) for part in inner.split(",")]
    lower = text.lower()
    if lower in ("null", "~"):
        return None
    if lower in ("true", "false"):
        return lower == "true"
    if re.fullmatch(r"-?[0-9]+", text):
        return int(text)
    return text


def _block(lines: list[list], at: int, indent: int):
    content = lines[at][1]
    if content == "-" or content.startswith("- "):
        return _sequence(lines, at, indent)
    return _mapping(lines, at, indent)


def _is_item(content: str) -> bool:
    return content == "-" or content.startswith("- ")


def _sequence(lines: list[list], at: int, indent: int):
    items = []
    while at < len(lines) and lines[at][0] == indent and _is_item(lines[at][1]):
        rest, number = lines[at][1][1:].strip(), lines[at][2]
        if not rest:
            at += 1
            if at < len(lines) and lines[at][0] > indent:
                value, at = _block(lines, at, lines[at][0])
            else:
                value = None
        elif _split_key(rest, number) is not None:
            lines[at] = [indent + 2, rest, number]  # the mapping starts on the dash's own line
            value, at = _mapping(lines, at, indent + 2)
        else:
            value, at = _scalar(rest, number), at + 1
        items.append(value)
    if at < len(lines) and lines[at][0] > indent:
        raise YamlError(f"line {lines[at][2]}: unexpected indentation")
    return items, at


def _mapping(lines: list[list], at: int, indent: int):
    out: dict = {}
    while at < len(lines) and lines[at][0] == indent and not _is_item(lines[at][1]):
        content, number = lines[at][1], lines[at][2]
        split = _split_key(content, number)
        if split is None:
            raise YamlError(f"line {number}: expected key: value")
        key, rest = split
        if key in out:
            raise YamlError(f"line {number}: {key} is there twice")
        at += 1
        if not rest.strip():
            if at < len(lines) and (lines[at][0] > indent or (lines[at][0] == indent and _is_item(lines[at][1]))):
                value, at = _block(lines, at, lines[at][0])
            else:
                value = None
        else:
            value = _scalar(rest, number)
        out[key] = value
    if at < len(lines) and lines[at][0] > indent:
        raise YamlError(f"line {lines[at][2]}: unexpected indentation")
    return out, at


def load_yaml(text: str):
    lines = _lines(text)
    if not lines:
        return None
    value, at = _block(lines, 0, lines[0][0])
    if at != len(lines):
        raise YamlError(f"line {lines[at][2]}: unexpected indentation")
    return value


# --- the import ------------------------------------------------------------------------------------

# Paths June maps; everything else in the manifest is dropped and listed.
MAPPED = {
    "truffile_version", "connections", "metadata", "metadata.name", "metadata.bundle_id", "metadata.description",
    "metadata.foreground", "metadata.foreground.connector", "metadata.foreground.connector.upstream_url", "steps",
}  # fmt: skip
STEP_MAPPED = {"type", "scopes", "authorization_server_metadata_endpoint", "auth_endpoint", "name", "description"}


@dataclass
class Imported:
    manifest: str  # the app.toml text
    package_id: str
    dropped: list[str] = field(default_factory=list)  # field names, never values

    def write(self, folder: Path) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "app.toml").write_text(self.manifest, encoding="utf-8")
        return folder


def _paths(value, prefix: str = "") -> list[str]:
    if isinstance(value, dict):
        found = []
        for key, item in value.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            found.append(path)
            found += _paths(item, path)
        return found
    return []


def _clean(text, most: int) -> str:
    return re.sub(r"[\x00-\x1f\x7f]", " ", str(text or "")).strip()[:most]


def _origin(url) -> str:
    try:
        parts = urlsplit(str(url or ""))
    except ValueError:
        return ""
    host = (parts.hostname or "").lower()
    return f"https://{host}" if parts.scheme == "https" and host_ok(host) and not parts.port else ""


def import_truffle(source: Path) -> Imported:
    """Read ``truffile.yaml`` (or a folder with one) and make the June package's manifest. Raises TruffleError."""
    path = Path(source)
    if path.is_dir():
        path = next((path / name for name in ("truffile.yaml", "truffile.yml") if (path / name).is_file()), path / "truffile.yaml")
    if not path.is_file():
        raise TruffleError(f"There is no {path.name} there")
    if path.stat().st_size > MOST_BYTES:
        raise TruffleError("That manifest is bigger than 256 KB")
    raw = load_yaml(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise TruffleError("That isn't a Truffle manifest")
    metadata = raw.get("metadata") if isinstance(raw.get("metadata"), dict) else {}
    foreground = metadata.get("foreground") if isinstance(metadata.get("foreground"), dict) else {}
    connector = foreground.get("connector") if isinstance(foreground.get("connector"), dict) else None
    if raw.get("truffile_version") != 5 or connector is None or "process" in foreground or "background" in metadata:
        raise TruffleError(REFUSED)
    url = str(connector.get("upstream_url") or "").strip()
    host = (urlsplit(url).hostname or "").lower() if url else ""
    if not url.startswith("https://") or not host_ok(host):
        raise TruffleError("Its upstream_url isn't an https address June can reach")
    name = _clean(metadata.get("name"), 40) or host
    last = str(metadata.get("bundle_id") or name).strip().split(".")[-1].lower()
    package_id = "truffle." + (re.sub(r"[^a-z0-9_-]", "", last)[:40] or "connector")
    does = _clean(metadata.get("description"), 120) or f"Tools from {host}"

    dropped: list[str] = []
    for found in _paths(raw):
        if found in MAPPED or found.startswith("steps") or found == "metadata.foreground.connector.upstream_url":
            continue
        if not any(found.startswith(f"{shown}.") for shown in dropped):  # its parent is listed already
            dropped.append(found)
    steps = raw.get("steps") if isinstance(raw.get("steps"), list) else []
    oauth = None
    for number, step in enumerate(steps):
        if not isinstance(step, dict):
            continue
        kind = str(step.get("type") or "")
        if kind == "oauth" and oauth is None:
            oauth = step
            dropped += [f"steps[{number}].{key}" for key in step if key not in STEP_MAPPED]
        else:
            dropped.append(f"steps[{number}] ({kind or 'a step'})")

    data: dict = {"format": 1, "app": {"id": package_id, "name": name, "version": "0.1.0", "publisher": PUBLISHER, "does": does},
                  "tools": {"url": url}}  # fmt: skip
    if oauth is not None:
        scopes = [str(scope) for scope in (oauth.get("scopes") or []) if isinstance(scope, (str, int))]
        account = {"id": "main", "label": name, "sign_in": "oauth", "scopes_write": scopes}
        issuer = _origin(oauth.get("authorization_server_metadata_endpoint")) or _origin(oauth.get("auth_endpoint"))
        if issuer:
            account["issuer"] = issuer
        if raw.get("connections") == "multi":
            account["many"] = True
        data["accounts"] = [account]
    elif raw.get("connections") is not None:
        dropped.append("connections")
    text = "# Imported from a Truffle remote-connector manifest by june app import-truffle. Review it before installing.\n" + tomlwrite.dumps(data)
    try:
        parse(text)
    except ManifestError as problem:
        raise TruffleError(f"The result doesn't check: {problem}") from None
    return Imported(text, package_id, sorted(set(dropped)))
