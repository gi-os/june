"""Issue 476: a quoted "false" in the config counts as true, and a wrong value prints a Python traceback.

Every on/off setting is `true` or `false`. A string such as "false" must never switch a setting on, and a config the
server can't use should stop it with one plain line that names the setting (as `pay_with_saved_card` already does).
"""

from __future__ import annotations

import pytest

from helpers import fails

from .harness.flows import known_defect
from .harness.server import JuneServer

# One of each kind (the issue lists eleven; each `june check` costs a Python start). The unit test that loads every switch
# with "false" is the one that goes through them all.
SWITCHES = [("privacy", "mail"), ("privacy", "work_accounts"), ("checkins", "enabled"), ("server", "docs")]
OUTLOOK = {"client_id": "11111111-2222-3333-4444-555555555555"}  # a made-up id, so Outlook can be asked to connect


def test_a_switch_written_as_a_real_false_turns_the_source_off(make_server):
    server = make_server(config={"privacy": {"mail": False, "messages": False, "work_accounts": False}, "outlook": OUTLOOK})
    phone = server.pair("iPhone")
    for source, said in (("mail", "Mail is turned off in the server's config"), ("messages", "Messages is turned off in the server's config"),
                         ("con_outlook", "Work accounts are off in the server's config")):
        refused = phone.post(f"/sources/{source}/connect")
        fails(refused, 409, "conflict")
        assert said in refused.json()["error"]["message"], source


@known_defect(476, "a quoted false counts as true: the config is accepted and the setting does the opposite of what was written")
@pytest.mark.parametrize(("section", "key"), SWITCHES, ids=[f"{s}.{k}" for s, k in SWITCHES])
def test_june_check_turns_down_a_switch_written_as_the_word_false_and_names_it(tmp_path, section, key):
    server = JuneServer(tmp_path, config={section: {key: "false"}})
    checked = server.june("check", "--config", str(server.config_path), timeout=120)
    said = checked.stdout + checked.stderr
    assert checked.returncode != 0 and "cannot read the config" in said, said[-600:]
    assert key in said and "Traceback" not in said, said[-600:]


@known_defect(476, "the server starts with a quoted false, and with another wrong value it prints a Python traceback")
@pytest.mark.parametrize("section, key, value", [("privacy", "mail", "false"), ("brain", "provider", "gpt")], ids=["quoted-false", "wrong-provider"])
def test_the_server_stops_at_start_with_one_plain_line_for_a_config_it_cannot_use(tmp_path, section, key, value):
    server = JuneServer(tmp_path, config={section: {key: value}})
    status, said = server.start_expecting_exit(timeout=60)
    assert status not in (None, 0), "the server started with a setting it cannot use"
    assert key in said and "Traceback" not in said, said[-600:]
