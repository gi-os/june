"""Start from an empty folder, pair a phone the way a phone pairs, and have a chat turn answered.

These are the first things anyone does with June, run against a real server process (see README.md).
"""

from __future__ import annotations

import hashlib
import re

import httpx2 as httpx

import contract
from helpers import fails, ok
from june_server import CONTRACT_VERSION, __version__

from .harness.client import Api
from .harness.model import system, user


def test_an_empty_folder_starts_to_a_server_that_asks_for_the_code(make_server, model):
    server = make_server()
    assert httpx.get(f"{server.base}/healthz").json() == {"ok": True}
    log = server.log()
    assert f"June server {__version__}" in log and f"contract v{CONTRACT_VERSION}" in log
    assert "Pairing is closed unless you open it" in log

    stranger = Api(server)  # nothing is given to someone who has not paired
    fails(stranger.get("/status"), 401, "unauthorized")
    fails(stranger.get("/today"), 401, "unauthorized")
    closed = stranger.post("/pair", {"code": "000000", "device_name": "iPhone"})
    fails(closed, 401, "invalid_code")
    assert "closed" in closed.json()["error"]["message"].lower()

    phone = server.pair("iPhone")  # the owner opens the window, the phone sends the code
    status = ok(phone.get("/status"), contract.STATUS)
    assert (status["version"], status["contract"]) == (__version__, CONTRACT_VERSION)
    assert status["brain"]["where"] == "local"
    assert next(m for m in status["machines"] if m["role"] == "gpu")["online"] is True  # the scripted model answered

    today = ok(phone.get("/today"), contract.TODAY)
    assert today["greeting"].endswith(", Sam.") and today["cards"] == []
    for path in ("/proposals", "/tasks", "/chat/messages", "/wiki/pages", "/meetings"):
        assert phone.get(path).json() == [], path  # a real server has nothing made up in it
    assert model.requests == []  # and nothing asked the model on its own


def test_the_pairing_code_is_checked_works_once_and_is_never_logged(june):
    stranger = Api(june)
    code = june.open_pairing()
    wrong = "000000" if code != "000000" else "111111"
    fails(stranger.post("/pair", {"code": wrong, "device_name": "iPhone"}), 401, "invalid_code")

    phone = june.pair("iPhone", code=code)  # one wrong try does not spoil the window
    contract.check(phone.paired, contract.PAIR)
    assert phone.paired["scope"] == "app"
    fails(stranger.post("/pair", {"code": code, "device_name": "Another"}), 401, "invalid_code")  # one code, one device

    assert not re.search(rf"(?<!\d){code}(?!\d)", june.log()), "the pairing code is in the server's log"


def test_a_token_is_kept_only_as_a_hash_and_a_phone_can_forget_itself(june):
    phone = june.pair("Forgetful")
    saved = (june.data / "devices.json").read_text()
    assert phone.token not in saved
    assert hashlib.sha256(phone.token.encode()).hexdigest() in saved
    assert phone.delete("/pair").status_code == 204
    fails(phone.get("/status"), 401, "unauthorized")  # at once


def test_the_owner_lists_and_removes_a_phone_from_a_terminal(june):
    phone = june.pair("Lost phone")
    listed = june.june("devices", "--config", str(june.config_path))
    assert listed.returncode == 0 and "Lost phone" in listed.stdout and phone.id in listed.stdout
    removed = june.june("devices", "revoke", phone.id, "--config", str(june.config_path))
    assert removed.returncode == 0 and "Lost phone" in removed.stdout
    fails(phone.get("/status"), 401, "unauthorized")  # the server was running the whole time


def test_june_pair_shows_a_code_and_a_phone_pairs_with_it(june):
    terminal = june.pairing_terminal()
    try:
        code = terminal.code()
        phone = june.pair("Camera phone", code=code)
        said = terminal.finish()
    finally:
        terminal.close()
    assert "Paired: Camera phone" in said and "closed again" in said
    assert ok(phone.get("/status"), contract.STATUS)


def test_a_chat_turn_is_answered_and_kept(june, phone, model):
    model.script("Nothing on today, Sam.")
    reply = phone.chat("What's on today?")
    for name, data in reply.events:
        contract.check(data, contract.CHAT_EVENTS[name], f"$<{name}>")
    assert reply.error is None
    assert reply.text == "Nothing on today, Sam." and reply.done["role"] == "june" and reply.done["where"] == "local"

    history = ok(phone.get("/chat/messages"), [contract.MESSAGE])
    assert [(m["role"], m["text"]) for m in history[-2:]] == [("you", "What's on today?"), ("june", reply.done["text"])]
    assert "Nothing on today, Sam" in reply.done["text"]  # (June's own style may drop the last full stop)

    asked = model.turns()[-1]  # what the model at home was given
    assert user(asked) == "What's on today?"
    assert system(asked).startswith("# SOUL.md")  # her personality comes first
    assert "run_command" in [tool["function"]["name"] for tool in asked["tools"]]


def test_a_conversation_and_a_paired_phone_outlast_a_restart(make_server, model):
    server = make_server()
    phone = server.pair("iPhone")
    model.script("Noted, Sam.")
    phone.chat("Remember that the cable is in the blue drawer.")
    before = phone.messages()

    server.restart()
    assert phone.messages() == before  # the same token still works, and nothing was lost
    ok(phone.get("/today"), contract.TODAY)
    assert server.log().count("--- start") == 2
