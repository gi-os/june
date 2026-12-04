"""The zones: Keys holds the secrets and the Messages reader holds Full Disk Access, each behind a socket
that checks who is calling (server/docs/zones.md). Temporary folders and sockets, a fake Bitwarden, a fake
Anthropic API, and no real users: the tests run as one account, so "another account" is another user id."""

import asyncio
import dataclasses
import datetime as dt
import http.client
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from fake_anthropic import KEY as FAKE_KEY
from fake_anthropic import fake_claude  # noqa: F401  (a fixture)
from june_keys import wire
from june_keys.client import KeysClient, KeysError
from june_keys.daemon import Keys, KeysConfig, serve
from june_keys.records import Records
from june_reader import messages as reader
from june_server import clock, doctor, hardening, zones
from june_server.browser import origin_of
from june_server.claude import ClaudeBrain
from june_server.config import Settings, ServerSettings, claude_key
from june_server.inbox import chatdb
from june_server.passwords import Bitwarden, GateRecord, KeysVault, PasswordsUnavailable, open_vault
from june_server.sentinel import Sentinel
from test_messages import ChatDb

SECRET = "correct-horse-battery-staple"
CARD_NUMBER = "4111111111111111"
API_KEY = "sk-test-held-by-keys-0000"
SERVER = Path(__file__).resolve().parent.parent
ME = os.getuid()


@pytest.fixture(autouse=True)
def no_reader_said_yet(monkeypatch):
    """What a reader last said about Full Disk Access stays in this test."""
    monkeypatch.setattr(chatdb, "_reader_program", "")


@pytest.fixture
def short():
    """A folder with a short path: a Unix socket's path has to fit in about 100 bytes."""
    base = "/tmp" if os.access("/tmp", os.W_OK) else None
    folder = Path(tempfile.mkdtemp(prefix="jz", dir=base))
    yield folder
    shutil.rmtree(folder, ignore_errors=True)


@pytest.fixture
def bw(short):
    """A fake `bw`: one login saved for shop.example and one card, and a session it insists on."""
    items = [
        {"id": "itm_1", "type": 1, "name": "Shop", "login": {"username": "sam.shopper", "password": SECRET, "uris": [{"uri": "https://shop.example/login"}]}},
        {"id": "card_1", "type": 3, "name": "Personal", "card": {"number": CARD_NUMBER, "brand": "Visa", "cardholderName": "Sam Shopper", "expMonth": "4", "expYear": "2031", "code": "123"}},
    ]
    script = short / "bw"
    script.write_text(
        "#!/bin/sh\n"
        'if [ "$BW_SESSION" != "good-session" ]; then echo "locked" >&2; exit 1; fi\n'
        'case "$1" in\n'
        "  sync) echo ok ;;\n"
        f"  list) echo '{json.dumps(items)}' ;;\n"
        '  get) case "$3" in\n'
        f"    itm_1) echo '{json.dumps(items[0])}' ;;\n"
        f"    card_1) echo '{json.dumps(items[1])}' ;;\n"
        "    *) exit 1 ;;\n"
        "  esac ;;\n"
        "esac\n"
    )
    script.chmod(0o700)
    return script


class Running:
    def __init__(self, keys: Keys) -> None:
        self.keys = keys
        self.server = serve(keys)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.client = KeysClient(keys.cfg.socket, timeout=10)

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def log(self) -> list[dict]:
        path = self.keys.cfg.folder / "keys.log"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


@pytest.fixture
def start_keys(short, bw):
    """Start Keys in a temporary folder. ``allowed`` stands in for Core's account."""
    running: list[Running] = []
    data = short / "core"  # Core's folder, with its gate and audit log
    sentinel = Sentinel(data)

    def start(*, allowed=None, caps=("100", "60"), audit=True) -> Running:
        folder = short / f"keys{len(running)}"
        secrets = folder / "secrets"
        secrets.mkdir(parents=True, mode=0o700)
        folder.chmod(0o700)
        for name, value in (("bw_session", "good-session"), ("anthropic_key", API_KEY)):
            (secrets / name).write_text(value + "\n")
            (secrets / name).chmod(0o600)
        config = KeysConfig(
            socket=short / f"k{len(running)}.sock",
            folder=folder,
            allowed=frozenset({ME} if allowed is None else allowed),
            audit_log=sentinel.audit_path if audit else None,
            daily_cap=Decimal(caps[0]) if caps[0] else None,
            per_purchase_cap=Decimal(caps[1]) if caps[1] else None,
            bw=str(bw),
        )
        found = Running(Keys(config))
        running.append(found)
        return found

    start.sentinel = sentinel
    yield start
    for found in running:
        found.close()


def approved(sentinel: Sentinel, kind: str, target: str, cost=None) -> dict:
    """What Core sends with a fill: the gate's check of it (a line in the audit log) and the approval."""
    decision = sentinel.check_now(kind, target, "", cost=cost)
    assert decision.id > 0 and not decision.denied
    return {"seq": decision.id, "approval": "prp_test" if decision.needs_approval else ""}


def no_secrets_in(text: str) -> None:
    for secret in (SECRET, CARD_NUMBER, API_KEY, "good-session", "123\""):
        assert secret not in text


# --- who may ask -------------------------------------------------------------------------------


def test_keys_refuses_a_caller_with_another_user_id(start_keys):
    running = start_keys(allowed={ME + 1})  # Core is someone else: this test's account is "another user"
    with pytest.raises(KeysError, match="don't answer"):
        running.client.status()
    with pytest.raises(KeysError):
        running.client.password("itm_1", "https://shop.example/login", approved(start_keys.sentinel, "browser.signin", "https://shop.example/login"))
    assert [line["result"] for line in running.log()] == ["refused: not Core's account"] * 2
    assert running.log()[0]["uid"] == ME


def test_the_peer_check_reads_the_user_id_from_the_kernel(short):
    seen = []

    class Answer(wire.Handler):
        def do_GET(self):  # noqa: N802
            seen.append(self.caller)
            self.send_json(200, {"ok": True})

    server = wire.Server(short / "p.sock", Answer, {ME})
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        assert wire.call(short / "p.sock", "GET", "/") == (200, {"ok": True}, ME)
        assert seen == [ME]
        assert stat.S_IMODE(os.stat(short / "p.sock").st_mode) == 0o660
    finally:
        server.shutdown()
        server.server_close()
    assert not (short / "p.sock").exists()


def test_status_says_what_is_set_up_and_never_a_secret(start_keys):
    running = start_keys()
    assert running.client.status()[0]["records"] == "unreadable"  # no audit log yet
    approved(start_keys.sentinel, "browser.signin", "https://shop.example/login")
    status, uid = running.client.status()
    assert uid == ME
    assert status["vault"] == "set" and status["keys"] == {"anthropic": True}
    assert status["records"] == "checked" and status["caps"] is True
    no_secrets_in(json.dumps(status))


# --- a password, for a sign-in the gate approved -----------------------------------------------


def test_a_login_with_no_gate_record_is_refused(start_keys):
    running = start_keys()
    for record in (None, {}, {"seq": 0}, {"seq": "7"}, {"seq": True}):
        with pytest.raises(KeysError, match="no gate record") as refused:
            running.client.password("itm_1", "https://shop.example/login", record)
        assert refused.value.status == 403
    assert all(line["result"] == "refused: There is no gate record." for line in running.log())
    no_secrets_in((running.keys.cfg.folder / "keys.log").read_text())


def test_a_login_the_gate_approved_is_given_once(start_keys):
    running = start_keys()
    record = approved(start_keys.sentinel, "browser.signin", "https://shop.example/login")
    assert running.client.password("itm_1", "https://shop.example/login", record) == SECRET
    with pytest.raises(KeysError, match="used already"):
        running.client.password("itm_1", "https://shop.example/login", record)
    given = [line for line in running.log() if line["result"] == "given"]
    assert given == [{**given[0], "op": "login", "site": "https://shop.example", "account": "itm_1", "record": record["seq"]}]
    no_secrets_in((running.keys.cfg.folder / "keys.log").read_text())


def test_a_record_counts_only_for_its_own_kind_site_and_approval(start_keys):
    running = start_keys()
    sentinel = start_keys.sentinel
    site = "https://shop.example/login"
    cases = {
        "for something else": approved(sentinel, "browser.checkout", "https://shop.example/pay", cost="5"),
        "for another site": approved(sentinel, "browser.signin", "https://other.example/login"),
        "no such record": {"seq": 99999},
    }
    asked = approved(sentinel, "browser.signin", site)
    if asked["approval"]:  # the gate asks the owner for a sign-in: without the OK it is no
        cases["the owner's OK"] = {**asked, "approval": ""}
    for why, record in cases.items():
        with pytest.raises(KeysError) as refused:
            running.client.password("itm_1", site, record)
        assert refused.value.status == 403, why
    denied = sentinel.check_now("browser.signin", site, "", tainted=True)
    if denied.denied:
        with pytest.raises(KeysError, match="did not allow"):
            running.client.password("itm_1", site, {"seq": denied.id, "approval": "prp_x"})


def test_a_record_that_was_tampered_with_is_refused(start_keys):
    running = start_keys()
    record = approved(start_keys.sentinel, "browser.signin", "https://other.example/login")
    log = start_keys.sentinel.audit_path
    lines = log.read_text().splitlines()
    entry = json.loads(lines[-1])
    entry["target"] = "https://shop.example/login"  # moved to another site after the gate checked it
    log.write_text("\n".join([*lines[:-1], json.dumps(entry, sort_keys=True, separators=(",", ":"))]) + "\n")
    with pytest.raises(KeysError, match="hash"):
        running.client.password("itm_1", "https://shop.example/login", record)


def test_a_record_older_than_a_day_is_refused(start_keys):
    start_keys()
    sentinel = start_keys.sentinel
    record = approved(sentinel, "browser.signin", "https://shop.example/login")
    assert Records(sentinel.audit_path, hours=24).check(record, "browser.signin", "https://shop.example")[0] == ""
    later = Records(sentinel.audit_path, hours=24, now=lambda: dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=25))
    assert later.check(record, "browser.signin", "https://shop.example") == ("The gate's record is too old.", "")


def test_a_login_only_goes_to_the_site_it_is_saved_for_and_only_https(start_keys):
    running = start_keys()
    record = approved(start_keys.sentinel, "browser.signin", "https://other.example/login")
    with pytest.raises(KeysError, match="isn't saved for this site"):
        running.client.password("itm_1", "https://other.example/login", record)
    with pytest.raises(KeysError, match="https"):
        running.client.password("itm_1", "http://shop.example/login", record)
    assert running.keys.ledger._data["used"] == {}  # a refusal does not use the record up


def test_without_the_audit_log_a_record_is_still_needed_and_used_once(start_keys):
    running = start_keys(audit=False)
    assert running.client.status()[0]["records"] == "unchecked"
    with pytest.raises(KeysError, match="no gate record"):
        running.client.password("itm_1", "https://shop.example/login", None)
    assert running.client.password("itm_1", "https://shop.example/login", {"seq": 4}) == SECRET
    with pytest.raises(KeysError, match="used already"):
        running.client.password("itm_1", "https://shop.example/login", {"seq": 4})


# --- a card, for a checkout the gate approved with both caps set ----------------------------------


@pytest.mark.parametrize("caps", [("", ""), ("100", ""), ("", "60")])
def test_a_card_without_both_caps_is_refused(start_keys, caps):
    running = start_keys(caps=caps)
    record = approved(start_keys.sentinel, "browser.checkout", "https://shop.example/pay", cost="20")
    with pytest.raises(KeysError, match="both spending caps"):
        running.client.card("card_1", "https://shop.example", "20", record)
    assert running.client.status()[0]["caps"] is False


def test_a_card_the_gate_approved_is_given_under_the_caps(start_keys):
    running = start_keys(caps=("100", "60"))
    sentinel = start_keys.sentinel
    first = approved(sentinel, "browser.checkout", "https://shop.example/pay", cost="50")
    details = running.client.card("card_1", "https://shop.example", "50", first)
    assert details["number"] == CARD_NUMBER and details["code"] == "123"
    with pytest.raises(KeysError, match="used already"):
        running.client.card("card_1", "https://shop.example", "50", first)
    with pytest.raises(KeysError, match="limit for one purchase"):
        running.client.card("card_1", "https://shop.example", "61", approved(sentinel, "browser.checkout", "https://shop.example/pay", cost="61"))
    with pytest.raises(KeysError, match="today's cap"):  # 50 already handed out today, of 100
        running.client.card("card_1", "https://shop.example", "55", approved(sentinel, "browser.checkout", "https://shop.example/pay", cost="55"))
    with pytest.raises(KeysError, match="another amount"):
        running.client.card("card_1", "https://shop.example", "5", approved(sentinel, "browser.checkout", "https://shop.example/pay", cost="9"))
    with pytest.raises(KeysError, match="another site"):
        running.client.card("card_1", "https://elsewhere.example", "5", approved(sentinel, "browser.checkout", "https://shop.example/pay", cost="5"))
    assert running.keys.ledger.spent_today() == Decimal("50")
    no_secrets_in((running.keys.cfg.folder / "keys.log").read_text())


def test_records_fit_what_core_sends_for_a_real_page_address(start_keys):
    """As state.py does it: the gate checks a sign-in with the page's origin and path and a checkout with
    the whole address; the log keeps no query or fragment, and Keys compares origins."""
    running = start_keys()
    sentinel = start_keys.sentinel
    page = "https://Shop.Example:443/login?next=%2Fcart&token=abc#top"
    site = origin_of(page) + urlsplit(page).path
    assert running.client.password("itm_1", site, approved(sentinel, "browser.signin", site)) == SECRET
    url = "https://shop.example:443/checkout?session=abc#pay"
    record = approved(sentinel, "browser.checkout", url, cost="20")
    assert json.loads(sentinel.audit_path.read_text().splitlines()[-1])["target"] == "https://shop.example:443/checkout"
    assert running.client.card("card_1", origin_of(url), "20", record)["number"] == CARD_NUMBER


def test_two_cards_asked_for_at_once_cannot_both_fit_under_one_cap(start_keys):
    running = start_keys(caps=("100", "60"))
    slow_card = running.keys.vault.card
    both_in = threading.Barrier(2, timeout=10)

    def card(item):  # both requests have their card from the vault before either is counted
        try:
            both_in.wait()
        except threading.BrokenBarrierError:
            pass
        return slow_card(item)

    running.keys.vault.card = card
    records = [approved(start_keys.sentinel, "browser.checkout", "https://shop.example/pay", cost="60") for _ in range(2)]
    results: list = []

    def ask(record):
        try:
            results.append(running.client.card("card_1", "https://shop.example", "60", record)["number"])
        except KeysError as no:
            results.append(str(no))

    threads = [threading.Thread(target=ask, args=(record,)) for record in records]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert sorted(results) == [CARD_NUMBER, "That would go past today's cap of 100."]
    assert running.keys.ledger.spent_today() == Decimal("60")


def test_a_card_is_counted_on_the_day_it_leaves_keys(start_keys):
    running = start_keys(caps=("100", "60"), audit=False)
    day = [dt.datetime(2026, 12, 2, 23, 59, 59, tzinfo=dt.timezone.utc)]
    running.keys.ledger._now = lambda: day[0]
    real = running.keys.vault.card

    def card(item):  # the vault lookup runs past midnight
        day[0] = dt.datetime(2026, 12, 3, 0, 0, 1, tzinfo=dt.timezone.utc)
        return real(item)

    running.keys.vault.card = card
    assert running.client.card("card_1", "https://shop.example", "60", {"seq": 1})["number"] == CARD_NUMBER
    assert running.keys.ledger.spent_today() == Decimal("60")  # on the day it left Keys
    with pytest.raises(KeysError, match="today's cap"):
        running.client.card("card_1", "https://shop.example", "60", {"seq": 2})
    assert running.keys.ledger._data["used"].keys() == {"seq:1"}  # the refused one can be asked for again


def test_a_card_that_could_not_be_handed_out_is_not_counted(start_keys):
    running = start_keys(caps=("100", "60"))

    def locked(item):
        raise PasswordsUnavailable("Bitwarden didn't answer. It may be locked again.")

    running.keys.vault.card = locked
    record = approved(start_keys.sentinel, "browser.checkout", "https://shop.example/pay", cost="60")
    with pytest.raises(KeysError, match="locked again"):
        running.client.card("card_1", "https://shop.example", "60", record)
    assert running.keys.ledger.spent_today() == Decimal("0") and running.keys.ledger._data["used"] == {}


# --- Core's vault through Keys ------------------------------------------------------------------


def test_core_asks_keys_with_the_calls_it_always_had(start_keys):
    running = start_keys()
    vault = KeysVault(running.client)
    accounts = vault.accounts("https://shop.example/login")
    assert [(a.id, a.username) for a in accounts] == [("itm_1", "sam.shopper")]
    assert [c.shown for c in vault.cards()] == ["Visa ending 1111"]
    no_secrets_in(repr(accounts) + repr(vault.cards()))
    with pytest.raises(PasswordsUnavailable, match="no gate record"):
        vault.password("itm_1")
    seq = approved(start_keys.sentinel, "browser.signin", "https://shop.example/login")
    assert vault.password("itm_1", GateRecord(seq["seq"], seq["approval"], "https://shop.example/login")) == SECRET
    pay = approved(start_keys.sentinel, "browser.checkout", "https://shop.example/pay", cost="12.50")
    assert vault.card("card_1", GateRecord(pay["seq"], pay["approval"], "https://shop.example", "12.50"))["number"] == CARD_NUMBER
    running.close()
    with pytest.raises(PasswordsUnavailable, match="don't answer"):
        vault.cards()


def test_keys_has_no_request_for_the_whole_vault(start_keys):
    running = start_keys()
    for route in ("/vault", "/items", "/export", "/list", "/secrets", "/session"):
        for method in ("GET", "POST"):
            status, answer, _ = wire.call(running.keys.cfg.socket, method, route, {} if method == "POST" else None)
            assert status == 404, route
            no_secrets_in(json.dumps(answer))


# --- an API key, put on one request in Keys --------------------------------------------------------


def test_keys_puts_the_key_on_the_request_and_core_never_has_it(start_keys, fake_claude):
    running = start_keys()
    port = int(fake_claude.url.rsplit(":", 1)[1])
    running.keys.upstream = lambda host: http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    status, body = running.client.forward(
        "anthropic", "POST", "/v1/messages", {"model": "claude-test", "max_tokens": 1, "messages": []},
        {"anthropic-version": "2023-06-01", "x-api-key": "core-has-no-key", "authorization": "Bearer nothing"},
    )
    assert status == 200 and b"message_stop" in body
    (call,) = fake_claude.calls
    assert call.path == "/v1/messages" and call.headers["x-api-key"] == API_KEY
    assert "authorization" not in call.headers and call.headers["anthropic-version"] == "2023-06-01"
    assert running.client.forward("anthropic", "POST", "/v1/files", {})[0] == 403  # not a request that key is for
    assert running.client.forward("github", "GET", "/user")[0] == 403  # no key by that name
    assert len(fake_claude.calls) == 1
    no_secrets_in((running.keys.cfg.folder / "keys.log").read_text())


def test_claude_through_keys_streams_like_before(start_keys, fake_claude, short):
    running = start_keys()
    port = int(fake_claude.url.rsplit(":", 1)[1])
    running.keys.upstream = lambda host: http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    config = short / "june.toml"
    config.write_text(f'[zones]\nkeys_socket = "{running.keys.cfg.socket}"\n')
    settings = Settings(source=config)
    key = claude_key(settings)
    assert isinstance(key, zones.HeldKey) and API_KEY not in key and key != FAKE_KEY
    fake_claude.replies.append("Hello from far away.")
    brain = ClaudeBrain(key, "claude-test")
    assert brain.eager_tools and brain.fallbacks  # Keys sends it to the official address
    said = asyncio.run(brain.complete([{"role": "user", "content": "Hi"}]))
    assert "Hello from far away." in said
    assert fake_claude.calls[-1].headers["x-api-key"] == API_KEY
    # june doctor asks Claude through Keys too, and says when Keys is the one saying no.
    check = doctor.Doctor(None, None, settings)
    assert check._claude_through_keys(key, "claude-test").state == "ok"
    (running.keys.cfg.secrets / "anthropic_key").unlink()
    line = check._claude_through_keys(key, "claude-test")
    assert (line.state, line.text) == ("fail", "Keys: Keys has no such key yet.")


# --- the Messages reader -----------------------------------------------------------------------


@pytest.fixture
def messages(short):
    db = ChatDb(short / "Messages" / "chat.db")
    now = clock.now().astimezone(dt.timezone.utc)
    db.say("c1", ["+15555550100"], "Your verification code is 482913. Don't share it.", now - dt.timedelta(days=2))
    db.say("c1", ["+15555550100"], f"Use my card {CARD_NUMBER[:4]} {CARD_NUMBER[4:8]} {CARD_NUMBER[8:12]} {CARD_NUMBER[12:]} for the tickets", now - dt.timedelta(days=1))
    db.say("c1", ["+15555550100"], "Dinner Saturday?", now - dt.timedelta(hours=5), mine=True)
    servers = []

    def start(allowed=None):
        server = reader.serve(short / f"m{len(servers)}.sock", db.path, {ME} if allowed is None else allowed)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return Path(server.path)

    start.now = now
    start.db = db
    yield start
    for server in servers:
        server.shutdown()
        server.server_close()
    db.db.close()


def test_the_reader_never_hands_over_a_code_or_a_card_number(messages):
    socket = messages()
    assert zones.is_reader(socket)
    found = chatdb.read(socket, messages.now - dt.timedelta(days=10))
    words = " ".join(text.text for text in found)
    assert "482913" not in words and CARD_NUMBER not in words.replace(" ", "")
    assert "Dinner Saturday?" in words and [t.me for t in found] == [False, False, True]
    assert found[0].others == ["+15555550100"] and found[0].at.tzinfo is not None
    # The same texts as reading the database here, but redacted.
    here = chatdb.read(messages.db.path, messages.now - dt.timedelta(days=10))
    assert [t.guid for t in here] == [t.guid for t in found] and "482913" in here[0].text
    assert chatdb.ids_between(socket, messages.now - dt.timedelta(days=10), None) == {t.guid for t in here}
    assert chatdb.oldest(socket) == chatdb.oldest(messages.db.path)
    assert chatdb.probe(socket) == "ok"
    assert chatdb.read(socket, messages.now - dt.timedelta(days=10), chat="nope") == []


def test_the_reader_refuses_another_user_id(messages):
    socket = messages(allowed={ME + 1})
    assert chatdb.probe(socket) == "missing"
    with pytest.raises(chatdb.ChatDbError):
        chatdb.read(socket, messages.now - dt.timedelta(days=10))


def test_the_reader_says_when_it_has_no_full_disk_access(messages, monkeypatch):
    socket = messages()

    def refused(path):
        raise chatdb.ChatDbError("no_access", "Full Disk Access is missing")

    monkeypatch.setattr(reader.chatdb, "oldest", refused)
    monkeypatch.setattr(reader.chatdb, "responsible_program", lambda: "/usr/local/libexec/june/reader-python")
    with pytest.raises(chatdb.ChatDbError) as problem:
        chatdb.oldest(socket)
    assert problem.value.kind == "no_access"
    assert chatdb.responsible_program() == "/usr/local/libexec/june/reader-python"  # the reader's program needs it, not Core


def test_no_reader_answering_reads_as_no_messages(short):
    assert chatdb.probe(short / "nobody.sock") == "missing"
    with pytest.raises(chatdb.ChatDbError) as problem:
        chatdb.read(short / "nobody.sock", clock.now() - dt.timedelta(days=1))
    assert problem.value.kind == "missing"


# --- nothing configured: everything as today ----------------------------------------------------


def test_with_nothing_configured_june_works_as_today(tmp_path, monkeypatch):
    settings = Settings(server=ServerSettings(data_dir=tmp_path / "data"))
    assert not zones.load(settings).on
    vault = open_vault(settings)
    assert isinstance(vault, Bitwarden) and vault.session_file == tmp_path / "data" / "secrets" / "bw_session"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-env-key")
    assert claude_key(settings) == "sk-test-env-key" and not isinstance(claude_key(settings), zones.HeldKey)
    config = tmp_path / "june.toml"
    config.write_text('[inbox]\nchat_db = "~/Library/Messages/chat.db"\n')
    assert not zones.load(dataclasses.replace(settings, source=config)).on
    assert hardening.check_zones(settings) == []


def test_the_doctor_says_the_split_is_off(tmp_path):
    settings = Settings(server=ServerSettings(data_dir=tmp_path))
    line = doctor.Doctor(None, None, settings).split()
    assert line.state == "skip" and line.what == "Zones" and line.text.startswith("off")


def test_the_doctor_and_hardening_when_the_split_is_on(start_keys, messages, short):
    running = start_keys()
    socket = messages()
    config = short / "june.toml"
    config.write_text(f'[zones]\nkeys_socket = "{running.keys.cfg.socket}"\n\n[inbox]\nchat_db = "{socket}"\n')
    data = short / "data"
    settings = Settings(server=ServerSettings(data_dir=data), source=config)
    split = zones.load(settings)
    assert split.keys_on and split.messages_on and isinstance(open_vault(settings), KeysVault)
    line = doctor.Doctor(None, None, settings).split()
    assert (line.state, line.text) == ("ok", "on: Keys holds the secrets and the reader has Messages")
    # Here Keys and the reader run as this test's own account: the check says that fences off nothing.
    found = hardening.check_zones(settings)
    assert [f.what for f in found if f.level == "fail"] == [
        "Keys runs as the server's own account, so it fences off nothing.",
        "Messages reader runs as the server's own account, so it fences off nothing.",
    ]
    # A copy of the vault's session left in the server's folder is found too.
    (data / "secrets").mkdir(parents=True)
    (data / "secrets" / "bw_session").write_text("left behind")
    assert any("a copy is still in the server's folder" in f.what for f in hardening.check_zones(settings))
    # While Keys hasn't been unlocked, the advice is to unlock it first, not to delete the only copy.
    (running.keys.cfg.secrets / "bw_session").unlink()
    (left,) = [f for f in hardening.check_zones(settings) if "server's folder" in f.what]
    assert left.what == "This secret is still in the server's folder, and Keys doesn't have it yet." and not left.fix.startswith("rm")
    running.close()
    line = doctor.Doctor(None, None, settings).split()
    assert line.state == "fail" and "Keys does not answer" in line.text


def test_hardening_passes_zones_that_run_as_their_own_account(start_keys, short, monkeypatch):
    running = start_keys()
    approved(start_keys.sentinel, "browser.signin", "https://shop.example/login")  # the audit log is there to read
    config = short / "june.toml"
    config.write_text(f'[zones]\nkeys_socket = "{running.keys.cfg.socket}"\nclaude_key = ""\n')
    settings = Settings(server=ServerSettings(data_dir=short / "data"), source=config)
    monkeypatch.setattr(zones.os, "getuid", lambda: ME + 1)  # as if Core were another account
    monkeypatch.setattr(hardening.os, "access", lambda path, mode: False)  # and could not write Keys' program
    found = hardening.check_zones(settings)
    assert [(f.level, f.what) for f in found] == [("ok", "Keys runs under an account of its own.")]


# --- set-up ------------------------------------------------------------------------------------


def test_the_set_up_script_is_valid_and_a_dry_run_by_default():
    script = SERVER / "deploy" / "dedicated-user.sh"
    subprocess.run(["sh", "-n", str(script)], check=True)
    text = script.read_text()
    assert 'APPLY=0' in text and "--apply" in text and "--zones" in text and "--undo-zones" in text
    for name in ("june-keys.example.plist", "june-reader.example.plist", "keys.example.toml"):
        assert (SERVER / "deploy" / name).is_file(), name


@pytest.mark.skipif(sys.platform != "darwin" or os.getuid() == 0, reason="the script is for a Mac, run as the owner")
def test_the_zones_dry_run_changes_nothing_and_asks_for_no_password(tmp_path):
    env = {**os.environ, "SUDO_ASKPASS": "/usr/bin/false", "JUNE_CORE_DATA": str(tmp_path / "data")}
    done = subprocess.run(["sh", str(SERVER / "deploy" / "dedicated-user.sh"), "--zones"], capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, timeout=60)
    assert done.returncode == 0, done.stderr
    assert "dry run" in done.stdout and "+ sudo" in done.stdout
    assert not (tmp_path / "data").exists()


# What importing a program loads, run the way the keys daemon and the Messages reader run (python -I): the
# modules its imports add, outside the standard library and its own packages. Counted from what is loaded before
# them, because an interpreter can load modules of its own at start-up (uv's venv shim `_virtualenv`, Homebrew's
# `sitecustomize`): those are the interpreter's, not the program's.
IMPORTS_ADDED = """
import importlib, json, sys
ours, names = sys.argv[1].split(","), sys.argv[2:]
before = set(sys.modules)
for name in names:
    importlib.import_module(name)
outside = lambda found: sorted({m.split(".")[0] for m in found} - set(sys.stdlib_module_names) - set(ours))
print(json.dumps({
    "added": outside(set(sys.modules) - before),
    "at_start": outside(before),
    "june_server": sorted(m for m in sys.modules if m.startswith("june_server")),
}))
"""


def imports_added(ours, names, flags=("-I",), **run) -> dict:
    done = subprocess.run([sys.executable, *flags, "-c", IMPORTS_ADDED, ",".join(ours), *names], capture_output=True, text=True, check=True, **run)
    return json.loads(done.stdout)


def test_keys_and_the_reader_need_nothing_but_the_standard_library():
    """They are installed with --no-deps, under accounts that hold secrets and Full Disk Access."""
    found = imports_added(("june_keys", "june_reader", "june_server"), ["june_keys.daemon", "june_reader.messages"])
    assert found["added"] == [], found["added"]
    assert set(found["june_server"]) <= {"june_server", "june_server.passwords", "june_server.redact", "june_server.redact_text"}


def test_the_import_check_leaves_out_what_the_interpreter_loads_at_start_up_and_catches_a_third_party_import(tmp_path):
    """#208: on a Homebrew Python in a uv venv, `sitecustomize` and `_virtualenv` are loaded before anything of ours."""
    (tmp_path / "startup_shim.py").write_text("")
    (tmp_path / "sitecustomize.py").write_text("import startup_shim\n")  # what Homebrew ships, and uv's .pth does
    (tmp_path / "some_package.py").write_text("")  # a third-party package
    (tmp_path / "standin.py").write_text("import json\n")  # a program that needs only the standard library
    (tmp_path / "standin_needs_more.py").write_text("import some_package\n")
    # Not -I here: it would leave out PYTHONPATH, and the throwaway start-up file has to be found.
    run = {"flags": (), "env": {**os.environ, "PYTHONPATH": str(tmp_path)}, "cwd": tmp_path}
    clean = imports_added(("standin",), ["standin"], **run)
    assert {"sitecustomize", "startup_shim"} <= set(clean["at_start"]) and clean["added"] == []
    assert imports_added(("standin_needs_more",), ["standin_needs_more"], **run)["added"] == ["some_package"]


# --- the set-up script's own pieces, run here without sudo --------------------------------------


def snippet(name: str) -> str:
    """A block the set-up script keeps in a variable, ``NAME='...'``."""
    text = (SERVER / "deploy" / "dedicated-user.sh").read_text()
    start = text.index(f"\n{name}='\n") + len(name) + 4
    return text[start : text.index("\n'\n", start)]


def test_the_hand_over_writes_a_new_private_file_and_leaves_others_alone(tmp_path):
    target = tmp_path / "claude.key"
    (tmp_path / "claude.key.new").write_text("a key waiting to be swapped in")
    done = subprocess.run(["sh", "-c", snippet("WRITE_PRIVATE"), "_", str(target)], input="sk-test-0000\n", text=True)
    assert done.returncode == 0 and target.read_text() == "sk-test-0000\n"
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert (tmp_path / "claude.key.new").read_text() == "a key waiting to be swapped in"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["claude.key", "claude.key.new"]
    # Nothing to hand over: the target stays as it was, and no file is left behind.
    done = subprocess.run(["sh", "-c", snippet("WRITE_PRIVATE"), "_", str(target)], input="", text=True)
    assert done.returncode == 1 and target.read_text() == "sk-test-0000\n"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["claude.key", "claude.key.new"]


@pytest.mark.parametrize(
    ("daily", "each", "out"),
    [('"100.00"', '"50.000"', "100 50"), ('"12.50"', "20", "12.5 20"), ('""', '"50\\naudit_log = \\"\\""', "- -"), ('"-5"', '"lots"', "- -")],
)
def test_the_caps_copied_into_keys_settings_are_plain_amounts(tmp_path, daily, each, out):
    config = tmp_path / "june.toml"
    config.write_text(f"[actions]\ndaily_spending_cap = {daily}\nper_purchase_cap = {each}\n")
    done = subprocess.run([sys.executable, "-I", "-c", snippet("CAPS_OF"), str(config)], capture_output=True, text=True, check=True)
    assert done.stdout.strip() == out


def test_the_settings_go_to_keys_and_back_with_the_old_chat_db(tmp_path):
    config = tmp_path / "june.toml"
    config.write_text('[claude]\napi_key_file = "claude.key"\n\n[inbox]\nchat_db = "/srv/export/chat.db"\n')
    run = lambda name, *args: subprocess.run([sys.executable, "-c", snippet(name), str(config), *args], capture_output=True, text=True, check=True).stdout.strip()  # noqa: E731
    assert run("KEY_FILE", "/data") == "/data/claude.key"
    for _ in range(2):  # running it again keeps what was there before the first run
        run("ZONES_ON", "/var/june/keys/keys.sock", "/var/june/readers/messages.sock")
        split = zones.Zones.load(config)
        assert split.keys_socket == Path("/var/june/keys/keys.sock") and split.messages_socket == Path("/var/june/readers/messages.sock")
    run("ZONES_OFF")
    assert not zones.Zones.load(config).on
    assert 'chat_db = "/srv/export/chat.db"' in config.read_text() and "zones" not in config.read_text()


# --- the browser profile and secrets stay out of backups ------------------------------------------


def test_the_browser_profile_and_secrets_in_a_backup_are_a_warning(tmp_path, monkeypatch):
    monkeypatch.setattr(hardening.platform, "system", lambda: "Darwin")
    tmp_path = tmp_path / "Home Data"  # a fix with a space in its path still works when pasted
    (tmp_path / "browser").mkdir(parents=True)
    (tmp_path / "secrets").mkdir()
    excluded: set[str] = set()

    def tmutil(argv, **kwargs):
        path = argv[-1]
        return subprocess.CompletedProcess(argv, 0, f"[{'Excluded' if path in excluded else 'Included'}]    {path}\n", "")

    found = hardening.check_backups(tmp_path, run=tmutil)
    assert [(f.level, f.what.split(".")[0]) for f in found] == [
        ("warn", "June's browser profile is in your Time Machine backups"),
        ("warn", "June's secrets folder is in your Time Machine backups"),
    ]
    assert found[0].fix == f"tmutil addexclusion '{tmp_path / 'browser'}'"
    pasted = subprocess.run(["sh", "-c", f"printf '%s|' {found[0].fix.removeprefix('tmutil addexclusion ')}"], capture_output=True, text=True)
    assert pasted.stdout == f"{tmp_path / 'browser'}|"  # one argument, as the shell reads it
    excluded |= {str(tmp_path / "browser"), str(tmp_path / "secrets")}
    assert [(f.level, f.what) for f in hardening.check_backups(tmp_path, run=tmutil)] == [("ok", "The browser profile and secrets are kept out of Time Machine.")]


def test_the_backup_check_says_nothing_it_cannot_know(tmp_path, monkeypatch):
    assert hardening.check_backups(tmp_path / "nothing-here") == []
    monkeypatch.setattr(hardening.platform, "system", lambda: "Linux")
    (tmp_path / "browser").mkdir()
    assert hardening.check_backups(tmp_path) == []
    monkeypatch.setattr(hardening.platform, "system", lambda: "Darwin")

    def missing(argv, **kwargs):
        raise OSError("no tmutil here")

    assert hardening.check_backups(tmp_path, run=missing) == []
