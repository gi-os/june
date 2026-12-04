"""Keys: the small program that holds June's secrets, under an account of its own.

It owns the secrets folder (the Bitwarden session, API keys) and answers a few exact requests on a
Unix socket that only Core's account can reach:

- ``GET /status``: what is set up, never a secret;
- ``POST /accounts``: the logins saved for one https page, names and user names only;
- ``POST /cards``: the saved cards, names, brands and last four digits only;
- ``POST /login``: one password, for a sign-in the gate approved (the request names the page and the
  gate's record, and the login must be saved for that very site);
- ``POST /card``: one card, for a checkout the gate approved, only with both of Keys' own caps set and the
  amount under them;
- ``/forward/<name>/<path>``: one request to the service a named API key is for, with the key attached
  here. Core never holds the key.
- ``POST /outlook/trade``, ``/outlook/check``, ``/outlook/clear`` and ``GET /outlook/graph/<path>``: the work
  Microsoft 365 account (``outlook.py``). Keys trades the sign-in code, keeps and refreshes the tokens, and forwards
  Graph reads on a few paths with the token put on here. Core never holds those tokens either.

There is no "list everything" and no "give me the vault". Every request is a line in Keys' own log,
without the secret. Run it with ``june-keys --config /path/to/keys.toml`` (see ``deploy/keys.example.toml``).
"""

from __future__ import annotations

import argparse
import datetime as dt
import http.client
import json
import logging
import os
import pwd
import ssl
import stat
import sys
import threading
import tomllib
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from june_server.passwords import Bitwarden, PasswordsUnavailable

from . import wire
from .microsoft import GRAPH_HOST, LOGIN_HOST, TIMEOUT, MicrosoftError, graph_path
from .outlook import OutlookTokens
from .records import Records, amount, origin

log = logging.getLogger("june.keys")

MOST_FORWARD = 48_000_000  # a Claude request with a few images in it
REQUEST_HEADERS = ("content-type", "accept", "anthropic-version", "anthropic-beta")
RESPONSE_HEADERS = ("content-type", "request-id", "retry-after", "retry-after-ms", "x-should-retry")
GRAPH_REQUEST_HEADERS = ("accept", "prefer")
MOST_GRAPH = 8_000_000  # bytes of one Graph answer that Keys passes on
GRAPH_RESPONSE_HEADERS = ("content-type", "retry-after", "www-authenticate")
OUTLOOK_STATUS = {"sign_in": 401, "later": 503, "refused": 403}
GRAPH_TIMEOUT = 60.0  # seconds for one Graph read (the Claude forward's 600 s is for long answers, not for this)
# Keys' own answer to an Outlook request carries this header, with its kind. Keys sets it, and never passes it on from
# Graph (``GRAPH_RESPONSE_HEADERS`` is what passes), so Core can tell a refusal of Keys' from a status of Graph's.
KEYS_SAID = "x-june-keys"


@dataclass(frozen=True)
class ApiKey:
    """A key Keys attaches to requests for one service: the file it is in, the host, the header, the paths."""

    file: str
    host: str
    header: str = "x-api-key"
    paths: tuple[str, ...] = ("/v1/",)


DEFAULT_KEYS = {"anthropic": ApiKey(file="anthropic_key", host="api.anthropic.com", header="x-api-key", paths=("/v1/messages", "/v1/models"))}


@dataclass(frozen=True)
class KeysConfig:
    socket: Path
    folder: Path  # Keys' own: secrets/, the ledger and the log
    allowed: frozenset[int]  # the user ids that may ask: Core's
    audit_log: Path | None = None  # Core's audit log, read-only, to check the gate's records
    record_hours: float = 24.0
    daily_cap: Decimal | None = None
    per_purchase_cap: Decimal | None = None
    bw: str = "bw"
    api_keys: dict[str, ApiKey] = field(default_factory=lambda: dict(DEFAULT_KEYS))

    @property
    def secrets(self) -> Path:
        return self.folder / "secrets"

    @property
    def caps_set(self) -> bool:
        return self.daily_cap is not None and self.per_purchase_cap is not None

    @classmethod
    def load(cls, path: Path) -> KeysConfig:
        with path.open("rb") as handle:
            raw = tomllib.load(handle)
        allowed = {int(uid) for uid in raw.get("core_uids", [])}
        for name in raw.get("core_users", []):
            allowed.add(pwd.getpwnam(str(name)).pw_uid)
        if not allowed:
            raise ValueError("keys.toml names no account that may ask (core_users)")
        card = raw.get("card", {})
        api_keys = dict(DEFAULT_KEYS)
        for name, table in (raw.get("api_keys") or {}).items():
            api_keys[str(name)] = ApiKey(
                file=str(table["file"]), host=str(table["host"]), header=str(table.get("header", "x-api-key")),
                paths=tuple(str(p) for p in table.get("paths", ["/v1/"])),
            )
        audit = str(raw.get("audit_log") or "").strip()
        return cls(
            socket=Path(raw["socket"]),
            folder=Path(raw["folder"]),
            allowed=frozenset(allowed),
            audit_log=Path(audit) if audit else None,
            record_hours=float(raw.get("record_hours", 24)),
            daily_cap=amount(card["daily_cap"]) if str(card.get("daily_cap", "")).strip() else None,
            per_purchase_cap=amount(card["per_purchase_cap"]) if str(card.get("per_purchase_cap", "")).strip() else None,
            bw=str(raw.get("bw") or "bw"),
            api_keys=api_keys,
        )


class Ledger:
    """What Keys has handed out: the gate records already used (one fill each) and today's card total."""

    def __init__(self, path: Path, keep_hours: float, now=None) -> None:
        self.path = path
        self.keep = dt.timedelta(hours=max(keep_hours, 1) * 2)
        self._now = now or (lambda: dt.datetime.now(dt.timezone.utc))
        self._lock = threading.Lock()
        try:
            self._data = json.loads(path.read_text())
        except (OSError, ValueError):
            self._data = {}
        self._data.setdefault("used", {})
        self._data.setdefault("spent", {})

    def _save(self) -> None:
        now = self._now()
        self._data["used"] = {k: t for k, t in self._data["used"].items() if now - dt.datetime.fromisoformat(t) < self.keep}
        today = now.date().isoformat()
        self._data["spent"] = {d: v for d, v in self._data["spent"].items() if d == today}
        temporary = self.path.with_suffix(".tmp")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as handle:
            json.dump(self._data, handle)
        os.replace(temporary, self.path)

    def use(self, key: str) -> bool:
        """Mark a record used. False if it was used before."""
        with self._lock:
            if key in self._data["used"]:
                return False
            self._data["used"][key] = self._now().isoformat()
            self._save()
            return True

    def unuse(self, key: str) -> None:
        """The fill could not happen (the vault was locked): the record may be used again."""
        with self._lock:
            self._data["used"].pop(key, None)
            self._save()

    def spent_today(self) -> Decimal:
        with self._lock:
            return Decimal(self._data["spent"].get(self._now().date().isoformat(), "0"))

    def spend_within(self, cost: Decimal, cap: Decimal) -> bool:
        """Count ``cost`` as spent today if it fits under ``cap``, in one step: two cards asked for at once
        can't both fit under a cap that holds one. False, and nothing counted, if it doesn't fit."""
        with self._lock:
            today = self._now().date().isoformat()
            spent = Decimal(self._data["spent"].get(today, "0"))
            if spent + cost > cap:
                return False
            self._data["spent"][today] = str(spent + cost)
            self._save()
            return True


class AccessLog:
    """One JSON line per request: when, who, what, and how it went. Never a secret."""

    def __init__(self, path: Path, now=None) -> None:
        self.path = path
        self._now = now or (lambda: dt.datetime.now(dt.timezone.utc))
        self._lock = threading.Lock()

    def write(self, uid: int | None, op: str, result: str, **what: Any) -> None:
        entry = {"ts": self._now().isoformat(), "uid": uid, "op": op, **{k: v for k, v in what.items() if v not in (None, "")}, "result": result}
        line = json.dumps(entry, sort_keys=True, separators=(",", ":")) + "\n"
        with self._lock:
            try:
                fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
                try:
                    os.write(fd, line.encode())
                finally:
                    os.close(fd)
            except OSError as problem:
                log.warning("Keys can't write its log: %s", problem.strerror)


class Refused(Exception):
    pass


def https_site(url: Any) -> str:
    """The origin of an https page, or raise ``Refused``."""
    found = origin(str(url or ""))
    if not found.startswith("https://"):
        raise Refused("Only an https page gets a password or a card.")
    return found


def _private_folder(path: Path) -> str:
    """Why a folder Keys keeps secrets in is not safe, or ""."""
    try:
        info = path.stat()
    except OSError:
        return f"{path} is missing"
    if info.st_uid != os.getuid():
        return f"{path} belongs to another account"
    if stat.S_IMODE(info.st_mode) & 0o077:
        return f"{path} can be opened by other accounts (chmod 700)"
    return ""


class Keys:
    def __init__(self, config: KeysConfig, vault=None, now=None) -> None:
        self.cfg = config
        self.vault = vault if vault is not None else Bitwarden(config.secrets / "bw_session", program=config.bw)
        self.records = Records(config.audit_log, config.record_hours, now=now)
        self.ledger = Ledger(config.folder / "ledger.json", config.record_hours, now=now)
        self.log = AccessLog(config.folder / "keys.log", now=now)
        self.upstream = lambda host: http.client.HTTPSConnection(host, 443, timeout=600, context=ssl.create_default_context())
        # Outlook's own connections, not the Claude forward's: Microsoft's sign-in host gets ``TIMEOUT`` (30 s) and Graph
        # ``GRAPH_TIMEOUT``, so a host that stalls can't hold the token lock, and every read and clear behind it, for long.
        self.outlook_upstream = lambda host: http.client.HTTPSConnection(
            host, 443, timeout=TIMEOUT if host == LOGIN_HOST else GRAPH_TIMEOUT, context=ssl.create_default_context(),
        )
        self.outlook = OutlookTokens(config.secrets, lambda host: self.outlook_upstream(host))

    # --- the requests ---

    def status(self) -> dict:
        session = self.cfg.secrets / "bw_session"
        vault = "set" if session.is_file() else "locked"
        keys = {name: (self.cfg.secrets / key.file).is_file() for name, key in self.cfg.api_keys.items()}
        return {
            "vault": vault,
            "keys": keys,
            "records": "checked" if self.records.readable() else "unreadable" if self.records.checked else "unchecked",
            "caps": self.cfg.caps_set,
            "outlook": self.outlook.signed_in(),
            "program": [sys.executable, str(Path(__file__).resolve().parent)],
            "uid": os.getuid(),
        }

    def accounts(self, body: dict) -> dict:
        site = body.get("site")
        https_site(site)
        found = self.vault.accounts(str(site))
        return {"accounts": [{"id": a.id, "name": a.name, "username": a.username} for a in found]}

    def cards(self, body: dict) -> dict:  # noqa: ARG002
        return {"cards": [{"id": c.id, "name": c.name, "brand": c.brand, "last4": c.last4} for c in self.vault.cards()]}

    def login(self, body: dict, uid: int | None) -> dict:
        site, account = str(body.get("site") or ""), str(body.get("account") or "")
        if not Records.named(body.get("record")):
            raise Refused("There is no gate record.")
        where = https_site(site)
        why, key = self.records.check(body.get("record"), "browser.signin", where)
        if why:
            raise Refused(why)
        if not self.ledger.use(key):
            raise Refused("That gate record was used already.")
        try:
            # Only a login saved for this very site: the same rule as the list June shows.
            if account not in {a.id for a in self.vault.accounts(site)}:
                raise Refused("That login isn't saved for this site.")
            password = self.vault.password(account)
        except BaseException:
            self.ledger.unuse(key)
            raise
        self.log.write(uid, "login", "given", site=where, account=account, record=_seq(body))
        return {"password": password}

    def card(self, body: dict, uid: int | None) -> dict:
        if not self.cfg.caps_set:
            raise Refused("Keys gives a card only with both spending caps set in its own settings.")
        if not Records.named(body.get("record")):
            raise Refused("There is no gate record.")
        cost = amount(body.get("cost"))
        if cost is None:
            raise Refused("A card request needs the amount.")
        where = https_site(body.get("origin"))
        if cost > self.cfg.per_purchase_cap:
            raise Refused(f"That is more than the {self.cfg.per_purchase_cap} limit for one purchase.")
        if self.ledger.spent_today() + cost > self.cfg.daily_cap:
            raise Refused(f"That would go past today's cap of {self.cfg.daily_cap}.")
        why, key = self.records.check(body.get("record"), "browser.checkout", where, cost)
        if why:
            raise Refused(why)
        card_id = str(body.get("card") or "")
        if not self.ledger.use(key):
            raise Refused("That gate record was used already.")
        try:
            if card_id not in {c.id for c in self.vault.cards()}:
                raise Refused("There is no such card.")
            details = self.vault.card(card_id)
            # Checked and counted in one step right before the card leaves Keys, on the day it leaves,
            # whether or not the order goes through. A card that doesn't fit never leaves.
            if not self.ledger.spend_within(cost, self.cfg.daily_cap):
                del details
                raise Refused(f"That would go past today's cap of {self.cfg.daily_cap}.")
        except BaseException:
            self.ledger.unuse(key)
            raise
        self.log.write(uid, "card", "given", site=where, card=card_id, cost=str(cost), record=_seq(body))
        return {"card": details}

    def key(self, name: str) -> tuple[ApiKey, str]:
        key = self.cfg.api_keys.get(name)
        if key is None:
            raise Refused("Keys holds no key by that name.")
        path = self.cfg.secrets / key.file
        try:
            if stat.S_IMODE(path.stat().st_mode) & 0o077:
                raise Refused("The key file can be read by other accounts (chmod 600).")
            secret = path.read_text().strip()
        except OSError:
            raise Refused("Keys has no such key yet.") from None
        if not secret or any(ch.isspace() or ord(ch) < 33 for ch in secret):
            raise Refused("The key file should hold only the key.")
        return key, secret


def _seq(body: dict) -> int | None:
    record = body.get("record")
    return record.get("seq") if isinstance(record, dict) and isinstance(record.get("seq"), int) else None


class KeysHandler(wire.Handler):
    keys: Keys  # set on the class made for a server

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/status":
            self.send_json(200, self.keys.status())
            return
        if self.path.startswith("/forward/"):
            self._forward("GET")
            return
        if self.path.startswith("/outlook/graph/"):
            self._graph()
            return
        self.close_connection = True
        self.send_json(404, {"error": "No such request."})

    def do_POST(self) -> None:  # noqa: N802
        if self.path.startswith("/forward/"):
            self._forward("POST")
            return
        op = self.path.strip("/")
        uid = self.caller
        body = self.read_json()
        if op in ("outlook/trade", "outlook/check", "outlook/clear") and body is not None:
            self._outlook(op, body, uid)
            return
        if op not in ("accounts", "cards", "login", "card"):
            self.close_connection = body is None
            self.send_json(404, {"error": "No such request."})
            return
        if body is None:
            self.keys.log.write(uid, op, "refused: not JSON")
            self.send_json(400, {"error": "The request wasn't JSON."})
            return
        try:
            if op == "accounts":
                answer = self.keys.accounts(body)
            elif op == "cards":
                answer = self.keys.cards(body)
            elif op == "login":
                answer = self.keys.login(body, uid)
            else:
                answer = self.keys.card(body, uid)
        except Refused as why:
            self.keys.log.write(uid, op, f"refused: {why}", site=origin(str(body.get("site") or body.get("origin") or "")), record=_seq(body))
            self.send_json(403, {"error": str(why)})
            return
        except PasswordsUnavailable as problem:
            self.keys.log.write(uid, op, f"failed: {problem}")
            self.send_json(503, {"error": str(problem)})
            return
        except Exception as problem:  # never its words: they can quote what was asked for
            self.keys.log.write(uid, op, f"failed: {type(problem).__name__}")
            self.send_json(500, {"error": "Keys couldn't do that."})
            return
        if op in ("accounts", "cards"):
            self.keys.log.write(uid, op, "listed", site=origin(str(body.get("site") or "")))
        self.send_json(200, answer)
        del answer  # the password or card is gone with the reply

    def _forward(self, method: str) -> None:
        """Send one request on to the service a named key is for, with the key put on here."""
        uid = self.caller
        _, _, rest = self.path.partition("/forward/")
        name, _, tail = rest.partition("/")
        target = "/" + tail
        path_only = urlsplit(target).path
        body = self.read_body(MOST_FORWARD)
        if body is None:
            self.close_connection = True
            self.send_json(413, {"error": "The request is too big, or sent in a way Keys doesn't take."})
            return
        try:
            key, secret = self.keys.key(name)
            if not any(path_only == p or path_only.startswith(p.rstrip("/") + "/") for p in key.paths):
                raise Refused("That key isn't for that request.")
        except Refused as why:
            self.keys.log.write(uid, "forward", f"refused: {why}", key=name, path=path_only)
            self.send_json(403, {"error": str(why)})
            return
        headers = {h: self.headers[h] for h in REQUEST_HEADERS if self.headers.get(h)}
        headers["accept-encoding"] = "identity"
        headers[key.header] = secret
        try:
            upstream = self.keys.upstream(key.host)
            upstream.request(method, target, body=body if method == "POST" else None, headers=headers)
            response = upstream.getresponse()
        except (OSError, http.client.HTTPException) as problem:
            del secret, headers
            self.keys.log.write(uid, "forward", f"failed: {type(problem).__name__}", key=name, path=path_only)
            self.send_json(502, {"error": f"{key.host} didn't answer."})
            return
        del secret, headers
        sent = 0
        try:
            self.send_response(response.status)
            for h in RESPONSE_HEADERS:
                if value := response.getheader(h):
                    self.send_header(h, value)
            self.send_header("transfer-encoding", "chunked")
            self.end_headers()
            while chunk := response.read1(65536):
                self.wfile.write(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
                self.wfile.flush()
                sent += len(chunk)
            self.wfile.write(b"0\r\n\r\n")
        except OSError:
            self.close_connection = True
        finally:
            upstream.close()
            self.keys.log.write(uid, "forward", str(response.status), key=name, path=path_only, bytes=sent)


    # --- Outlook ---

    def _outlook(self, op: str, body: dict, uid: int | None) -> None:
        try:
            if op == "outlook/trade":
                answer = self.keys.outlook.trade(body)
            elif op == "outlook/check":
                self.keys.outlook.token()
                answer = {"ok": True}  # never the token
            else:
                answer = {"ok": True, "cleared": self.keys.outlook.clear(body)}
        except MicrosoftError as problem:
            self.keys.log.write(uid, op, f"refused: {problem.kind}", code=problem.code)
            self.send_json(OUTLOOK_STATUS.get(problem.kind, 503), {"error": "Microsoft didn't let June in.", "kind": problem.kind, "code": problem.code}, {KEYS_SAID: problem.kind})
            return
        except Exception as problem:  # never its words
            self.keys.log.write(uid, op, f"failed: {type(problem).__name__}")
            self.send_json(500, {"error": "Keys couldn't do that.", "kind": "later"}, {KEYS_SAID: "later"})
            return
        self.keys.log.write(uid, op, "done")  # never the tenant or the user: those stay in the file
        self.send_json(200, answer)

    def _graph(self) -> None:
        """One Graph read, ``GET`` on a read path, with the account's token put on here."""
        uid = self.caller
        target = graph_path(self.path.removeprefix("/outlook/graph"))
        shape = _shape(self.path.removeprefix("/outlook/graph"))
        if target is None or self.read_body(0) != b"":
            self.close_connection = True
            self.keys.log.write(uid, "outlook/graph", "refused: not a read June may make", path=shape)
            self.send_json(403, {"error": "That isn't a read June may make.", "kind": "refused"}, {KEYS_SAID: "refused"})
            return
        headers = {h: self.headers[h] for h in GRAPH_REQUEST_HEADERS if self.headers.get(h)}
        headers["accept-encoding"] = "identity"
        try:
            most = max(0, min(int(self.headers.get("x-june-most") or MOST_GRAPH), MOST_GRAPH))  # Core wants no more than this
        except ValueError:
            most = MOST_GRAPH
        response = upstream = None
        turned_down = None  # the token Graph turned down, if it did
        for _ in range(2):  # a token Graph turns down is refreshed once
            try:
                token = self.keys.outlook.token(turned_down is not None, turned_down)
                headers["authorization"] = "Bearer " + token
            except MicrosoftError as problem:
                self.keys.log.write(uid, "outlook/graph", f"refused: {problem.kind}", path=shape, code=problem.code)
                self.send_json(
                    OUTLOOK_STATUS.get(problem.kind, 503), {"error": "Sign in to Outlook again.", "kind": problem.kind, "code": problem.code},
                    {KEYS_SAID: problem.kind},
                )
                return
            try:
                upstream = self.keys.outlook_upstream(GRAPH_HOST)
                upstream.request("GET", target, headers=headers)
                response = upstream.getresponse()
            except (OSError, http.client.HTTPException) as problem:
                headers.pop("authorization", None)
                self.keys.log.write(uid, "outlook/graph", f"failed: {type(problem).__name__}", path=shape)
                self.send_json(502, {"error": f"{GRAPH_HOST} didn't answer.", "kind": "later"}, {KEYS_SAID: "later"})
                return
            if response.status != 401 or turned_down is not None:
                break
            turned_down = token  # refreshed next, unless another read refreshed it meanwhile
            response.read()
            upstream.close()
        headers.pop("authorization", None)
        sent = 0
        try:
            self.send_response(response.status)
            for h in GRAPH_RESPONSE_HEADERS:
                if value := response.getheader(h):
                    self.send_header(h, value)
            self.send_header("transfer-encoding", "chunked")
            self.end_headers()
            while sent < most and (chunk := response.read1(min(65536, most - sent))):
                self.wfile.write(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
                self.wfile.flush()
                sent += len(chunk)
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        except OSError:
            self.close_connection = True
        finally:
            upstream.close()
            self.keys.log.write(uid, "outlook/graph", str(response.status), path=shape, bytes=sent)


def _shape(target: str) -> str:
    """A Graph path for Keys' log, without ids or the query: ``/v1.0/me/messages/…/$value``."""
    path = urlsplit(target).path
    return "/".join(part if part in _PATH_WORDS else "…" for part in path.split("/"))[:120]


_PATH_WORDS = frozenset({"", "v1.0", "me", "mailFolders", "messages", "$value", "calendarView", "contacts", "delta", "inbox", "sentitems"})


def serve(keys: Keys) -> wire.Server:
    """A server for ``keys`` on its socket. The caller runs ``serve_forever`` and closes it."""
    handler = type("Handler", (KeysHandler,), {"keys": keys})

    class KeysServer(wire.Server):
        def refused(self, uid: int | None) -> None:
            keys.log.write(uid, "connect", "refused: not Core's account")

    return KeysServer(keys.cfg.socket, handler, set(keys.cfg.allowed))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="june-keys", description="Hold June's secrets under an account of their own.")
    parser.add_argument("--config", type=Path, required=True, help="keys.toml")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    os.umask(0o077)
    config = KeysConfig.load(args.config)
    for folder in (config.folder, config.secrets):
        if problem := _private_folder(folder):
            sys.exit(f"Keys won't start: {problem}.")
    if os.getuid() in config.allowed:
        sys.exit("Keys won't start: it runs as the same account as Core, so it would fence off nothing.")
    server = serve(Keys(config))
    log.info("Keys is listening")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
