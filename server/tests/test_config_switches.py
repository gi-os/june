"""The config's switches, numbers and choices are checked, and a typo is reported.

A switch is TOML's own true or false and nothing else: a quoted "false" is text, text is true in Python, so a
switch that accepted it would turn the thing on. These tests walk the settings classes themselves, so a switch
added later without the check, or a settings class nobody registered, fails here and not in a user's config.
"""

import dataclasses
import inspect
from pathlib import Path

import pytest

from fake_microsoft import CLIENT_ID
from june_server import cli, config, doctor
from june_server.checks import Tools
from june_server.config_types import CHECKED, ConfigError
from june_server.inbox.settings import InboxSettings
from june_server.outlook import ID as OUTLOOK_ID
from june_server.zones import Zones
from test_real_server import frozen, real_settings, start  # noqa: F401 (fixtures)

REPO = Path(__file__).resolve().parents[2]

# Field types that are not checked on the field: the list holds tables, and each table is its own class.
BUILT_ELSEWHERE = {"tuple[McpServerSettings, ...]", "tuple[ConnectorEntry, ...]", "tuple[MeetingServiceSettings, ...]"}

# What a class needs to be made at all, and the table lines that say the same in the config file.
REQUIRED = {
    "MeetingServiceSettings": ({"id": "svc_notes", "name": "Notes", "url": "https://notes.example.com/mcp"},
                               'id = "svc_notes"\nname = "Notes"\nurl = "https://notes.example.com/mcp"\n'),
    "McpServerSettings": ({"name": "files", "command": "files-tool"}, 'name = "files"\ncommand = "files-tool"\n'),
    "Entry": ({"id": "con_x", "name": "X", "does": "Reads pages", "url": "https://mcp.example.com/mcp"},
                       'id = "con_x"\nname = "X"\ndoes = "Reads pages"\nurl = "https://mcp.example.com/mcp"\n'),
}


def classes() -> dict[str, type]:
    """Every settings class: the dataclasses in config.py and the connector entry, except Settings itself."""
    return {
        name: value
        for name, value in vars(config).items()
        if inspect.isclass(value) and dataclasses.is_dataclass(value) and value is not config.Settings
        and value.__module__ in ("june_server.config", "june_server.connector_catalog")
    }


def header(cls) -> str:
    """The line that opens this class's table in the config file."""
    for name, table in config.SECTIONS.items():
        if table is cls:
            return f"[{name}]"
    for name, table in config.TABLE_LISTS.items():
        if table is cls:
            return f"[[{name}]]"
    return {"ConnectorSettings": "[connectors]", "McpSettings": "[mcp]"}[cls.__name__]


def fields_of(kind: str):
    """(class, field) for every field of this type, with ids that name them."""
    return [
        pytest.param(cls, field, id=f"{label}.{field.name}")
        for label, cls in classes().items()
        for field in dataclasses.fields(cls)
        if config_kind(field) == kind
    ]


def config_kind(field) -> str:
    return field.type if isinstance(field.type, str) else str(field.type)


def build(cls, **values):
    return cls(**{**REQUIRED.get(cls.__name__, ({}, ""))[0], **values})


def write(tmp_path, text: str, name="june.toml") -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


# --- no settings class or field type is left without a check ----------------------------------------


def test_every_settings_class_checks_what_it_is_given():
    unchecked = [name for name, cls in classes().items() if not hasattr(cls, "__config_label__")]
    assert not unchecked, f"{unchecked} need @typed(...) above @dataclass: without it a wrong type goes through"


def test_every_field_type_has_a_check_or_is_built_by_its_own_class():
    unknown = [
        f"{name}.{field.name}: {config_kind(field)}"
        for name, cls in classes().items()
        for field in dataclasses.fields(cls)
        if config_kind(field) not in CHECKED and config_kind(field) not in BUILT_ELSEWHERE
    ]
    assert not unknown, f"no check for these field types (write one in config_types.check_value): {unknown}"


def test_every_settings_class_can_be_reached_from_the_config_file():
    for cls in classes().values():
        assert header(cls)  # a class without a table in the file would be a setting nobody can set, or one set elsewhere


def test_the_tables_read_outside_settings_name_the_keys_their_readers_take():
    assert set(config.INBOX_KEYS) == set(InboxSettings.__dataclass_fields__)
    assert set(config.ZONES_KEYS) <= set(Zones.__dataclass_fields__)


# --- a switch is true or false, in code and in the file ---------------------------------------------


@pytest.mark.parametrize("cls,field", fields_of("bool"))
@pytest.mark.parametrize("wrong", ["false", "true", "no", 0, 1, [], "x"])
def test_a_switch_that_is_not_true_or_false_is_refused_in_code(cls, field, wrong):
    with pytest.raises(ConfigError) as refused:
        build(cls, **{field.name: wrong})
    assert f"{cls.__config_label__} {field.name} accepts only true or false" in str(refused.value)


@pytest.mark.parametrize("cls,field", fields_of("bool"))
def test_a_real_true_or_false_is_taken(cls, field):
    for value in (True, False):
        assert getattr(build(cls, **{field.name: value}), field.name) is value


@pytest.mark.parametrize("cls,field", fields_of("bool"))
@pytest.mark.parametrize("wrong", ['"false"', '"true"', "0", "1"])
def test_a_quoted_or_numeric_switch_is_refused_in_the_config_file(tmp_path, cls, field, wrong):
    path = write(tmp_path, f"{header(cls)}\n{REQUIRED.get(cls.__name__, ({}, ''))[1]}{field.name} = {wrong}\n")
    with pytest.raises(ConfigError) as refused:
        config.load_settings(path)
    assert f"{cls.__config_label__} {field.name} accepts only true or false" in str(refused.value)
    assert "\n" not in str(refused.value)  # one line


@pytest.mark.parametrize(
    "table,key",
    [("privacy", "mail"), ("privacy", "messages"), ("privacy", "work_accounts"), ("privacy", "calendar"), ("privacy", "notes"),
     ("privacy", "photos_metadata"), ("checkins", "enabled"), ("worker", "enabled"), ("server", "docs"),
     ("actions", "pay_with_saved_card"), ("connectors", "suggest"), ("connectors", "metadata_documents")],
)
def test_the_switches_the_testers_found_are_refused_when_quoted(tmp_path, table, key):
    path = write(tmp_path, f'[{table}]\n{key} = "false"\n')
    with pytest.raises(ConfigError, match=rf"\[{table}\] {key} accepts only true or false, without quotes"):
        config.load_settings(path)


def test_work_accounts_quoted_false_does_not_turn_work_accounts_on(tmp_path):
    path = write(tmp_path, '[privacy]\nwork_accounts = "false"\n')
    with pytest.raises(ConfigError):
        config.load_settings(path)
    on = config.load_settings(write(tmp_path, "[privacy]\nwork_accounts = true\n", "on.toml"))
    off = config.load_settings(write(tmp_path, "[privacy]\nwork_accounts = false\n", "off.toml"))
    assert on.privacy.work_accounts is True and off.privacy.work_accounts is False


def test_an_unchanged_switch_keeps_its_default(tmp_path):
    settings = config.load_settings(write(tmp_path, "[privacy]\nmail = false\n"))
    assert settings.privacy.mail is False and settings.privacy.work_accounts is False and settings.privacy.messages is True


def test_a_settings_class_copied_with_a_wrong_switch_is_refused():
    with pytest.raises(ConfigError, match=r"\[privacy\] mail accepts only true or false"):
        dataclasses.replace(config.PrivacySettings(), mail="false")


# --- numbers, text and lists -------------------------------------------------------------------------


@pytest.mark.parametrize("cls,field", fields_of("int"))
@pytest.mark.parametrize("wrong", ["5", True, 1.5, [], "five"])
def test_a_number_that_is_not_a_whole_number_is_refused(cls, field, wrong):
    with pytest.raises(ConfigError) as refused:
        build(cls, **{field.name: wrong})
    assert f"{cls.__config_label__} {field.name} accepts only a whole number" in str(refused.value)


@pytest.mark.parametrize("cls,field", fields_of("int"))
def test_a_quoted_number_is_refused_in_the_config_file(tmp_path, cls, field):
    path = write(tmp_path, f'{header(cls)}\n{REQUIRED.get(cls.__name__, ({}, ""))[1]}{field.name} = "5"\n')
    with pytest.raises(ConfigError, match=rf"{field.name} accepts only a whole number"):
        config.load_settings(path)


@pytest.mark.parametrize("cls,field", fields_of("float"))
@pytest.mark.parametrize("wrong", ["5", True, float("nan"), float("inf"), [], "five"])
def test_a_number_that_is_not_a_finite_number_is_refused(cls, field, wrong):
    with pytest.raises(ConfigError) as refused:
        build(cls, **{field.name: wrong})
    assert f"{cls.__config_label__} {field.name} accepts only a number" in str(refused.value)


@pytest.mark.parametrize("cls,field", fields_of("str") + fields_of("Path"))
@pytest.mark.parametrize("wrong", [5, True, ["a"]])
def test_text_that_is_not_text_is_refused(cls, field, wrong):
    with pytest.raises(ConfigError, match=rf"{field.name} accepts only (text|a path as text)"):
        build(cls, **{field.name: wrong})


@pytest.mark.parametrize("cls,field", fields_of("tuple[str, ...]") + fields_of("tuple[str, str]"))
@pytest.mark.parametrize("wrong", ["ab", 5, [1, 2]])
def test_a_list_that_is_not_a_list_of_text_is_refused(cls, field, wrong):
    with pytest.raises(ConfigError, match=rf"{field.name} accepts only a list of text"):
        build(cls, **{field.name: wrong})


@pytest.mark.parametrize(
    "text,words",
    [
        ("[server]\nport = 0\n", "[server] port accepts a whole number from 1 to 65535"),
        ("[server]\nport = 70000\n", "[server] port accepts a whole number from 1 to 65535"),
        ('[server]\nport = "8787"\n', "[server] port accepts only a whole number"),
        ('[checkins]\nevery_minutes = "30"\n', "[checkins] every_minutes accepts only a whole number"),
        ("[checkins]\nmost_per_day = -1\n", "[checkins] most_per_day accepts a whole number of 0 or more"),
        ("[mcp]\nmost_tools = 0\n", "[mcp] most_tools accepts a whole number of 1 or more"),
        ("[budgets]\nchat_daily_tokens = -5\n", "[budgets] chat_daily_tokens accepts a whole number of 0 or more"),
        ("[worker]\ncloud_daily_tokens = true\n", "[worker] cloud_daily_tokens accepts only a whole number"),
        ('[browser]\nwait_for_you_hours = "12"\n', "[browser] wait_for_you_hours accepts only a number"),
        ("[browser]\nwait_for_you_hours = nan\n", "[browser] wait_for_you_hours accepts only a number"),
        ("[browser]\nwait_for_you_hours = 0\n", "[browser] wait_for_you_hours accepts a number more than 0"),
        ("[inbox]\nrecent_days = \"90\"\n", "[inbox] recent_days accepts only a whole number"),
        ("[inbox]\nchat_db = 5\n", "[inbox] chat_db accepts only text"),
        ("[zones]\nkeys_socket = 5\n", "[zones] keys_socket accepts only text"),
        ("[machines.gpu]\nbase_url = false\n", "[machines.gpu] base_url accepts only text"),
        ('[actions]\ndaily_spending_cap = 50\n', "[actions] daily_spending_cap accepts only text"),
        ('[research]\npages = "100"\n', "[research] pages accepts only a whole number"),
        ('[[mcp.servers]]\nname = "files"\ncommand = "x"\nargs = "--read-only"\n', "[[mcp.servers]] args accepts only a list of text"),
    ],
)
def test_numbers_and_text_in_the_config_file_are_checked(tmp_path, text, words):
    with pytest.raises(ConfigError) as refused:
        config.load_settings(write(tmp_path, text))
    assert words in str(refused.value)
    assert "\n" not in str(refused.value)


@pytest.mark.parametrize(
    "text",
    ['[brain]\nprovider = "claud"\n', '[workroom]\nuse = "sometimes"\n', '[cards]\nissuer = "other"\n',
     '[[mcp.servers]]\nname = "files"\ncommand = "x"\napprove = "some"\n', '[actions]\ncurrency = "dollars"\n',
     '[checkins]\nstart = "8am"\n', '[worker]\nquiet_hours = "late"\n', '[server]\ngit_commit_email = "june"\n'],
)
def test_a_choice_that_is_not_one_of_the_choices_is_refused(tmp_path, text):
    with pytest.raises(ValueError):
        config.load_settings(write(tmp_path, text))


@pytest.mark.parametrize("name", ["privacy", "checkins", "worker", "server", "mcp", "connectors", "inbox", "zones", "machines"])
def test_a_section_that_is_not_a_table_is_refused(tmp_path, name):
    with pytest.raises(ConfigError, match=rf"\[{name}\] has to be a table"):
        config.load_settings(write(tmp_path, f'{name} = "false"\n'))


# --- a file that can't be read is said so, in one line ----------------------------------------------


def test_a_byte_order_mark_is_refused_in_one_line(tmp_path):
    path = tmp_path / "june.toml"
    path.write_bytes(b"\xef\xbb\xbf[server]\nport = 9000\n")
    with pytest.raises(ConfigError, match="starts with a byte-order mark. Save it again as UTF-8 without one") as refused:
        config.load_settings(path)
    assert "\n" not in str(refused.value)


def test_a_file_that_is_not_utf8_is_refused(tmp_path):
    path = tmp_path / "june.toml"
    path.write_bytes("[you]\nname = \"Zoë\"\n".encode("latin-1"))
    with pytest.raises(ConfigError, match="isn't UTF-8 text"):
        config.load_settings(path)


def test_broken_toml_is_refused_with_the_place(tmp_path):
    with pytest.raises(ConfigError, match=r"is not valid TOML: .*line 2"):
        config.load_settings(write(tmp_path, "[server]\nport = = 9\n"))


def test_a_file_that_is_not_there_is_refused(tmp_path):
    with pytest.raises(ConfigError, match="There is no config file at"):
        config.load_settings(tmp_path / "nothing.toml")


def test_the_server_stops_with_one_line_and_no_traceback(tmp_path, capsys):
    path = write(tmp_path, '[privacy]\nwork_accounts = "false"\n')
    with pytest.raises(SystemExit) as stopped:
        cli.main(["--config", str(path)])
    assert str(stopped.value) == "june-server: [privacy] work_accounts accepts only true or false, without quotes. Found 'false'."
    assert "Traceback" not in capsys.readouterr().err


def test_the_server_stops_on_a_byte_order_mark_too(tmp_path):
    path = tmp_path / "june.toml"
    path.write_bytes(b"\xef\xbb\xbf[server]\nport = 9000\n")
    with pytest.raises(SystemExit, match="byte-order mark"):
        cli.main(["--config", str(path)])


# --- a typo stops the server where it would leave something on, and is reported elsewhere -----------


def test_the_example_config_has_nothing_unknown_in_it():
    assert config.load_settings(REPO / "config" / "june.example.toml").warnings == ()


def test_a_misspelled_privacy_key_stops_the_server(tmp_path):
    with pytest.raises(ConfigError) as refused:
        config.load_settings(write(tmp_path, "[privacy]\nmial = false\n"))
    assert str(refused.value) == "Unknown setting [privacy] mial. Did you mean mail? Fix the spelling or take the line out."


def test_a_misspelled_section_stops_the_server_with_the_nearest_name(tmp_path):
    with pytest.raises(ConfigError, match=r"Unknown section \[privcy\] looks like \[privacy\]. Fix the spelling or take it out."):
        config.load_settings(write(tmp_path, "[privcy]\nmail = false\n"))
    with pytest.raises(ConfigError, match=r"Unknown section \[machines.gpuu\] looks like \[gpu\]"):
        config.load_settings(write(tmp_path, "[machines.gpuu]\nbase_url = \"http://gpu-box:9931/v1\"\n"))


@pytest.mark.parametrize("section", sorted(config.STRICT_SECTIONS))
def test_a_misspelled_key_stops_the_server_in_every_strict_section(tmp_path, section):
    keys = {
        "privacy": "mail", "zones": "keys_socket", "actions": "pay_with_saved_card", "outlook": "client_id",
        "push": "key_file", "checkins": "enabled", "worker": "enabled", "server": "docs",
    }
    typo = keys[section][:-1]
    with pytest.raises(ConfigError, match=rf"Unknown setting \[{section}\] {typo}. Did you mean {keys[section]}\?"):
        config.load_settings(write(tmp_path, f"[{section}]\n{typo} = true\n"))


def test_the_strict_sections_are_the_ones_with_a_switch_whose_default_is_the_open_side():
    assert {"privacy", "zones", "actions", "outlook", "push"} <= config.STRICT_SECTIONS


@pytest.mark.parametrize("cls,field", fields_of("bool"))
def test_every_switch_misspelled_is_caught(tmp_path, cls, field):
    """In a strict section it stops the server; elsewhere it is reported. Either way the switch is not left unsaid."""
    typo = field.name[:-1]
    section = header(cls).strip("[]")
    text = f"{header(cls)}\n{REQUIRED.get(cls.__name__, ({}, ''))[1]}{typo} = true\n"
    if section in config.STRICT_SECTIONS:
        with pytest.raises(ConfigError, match=rf"Unknown setting {cls.__config_label__.replace('[', chr(92) + '[')} {typo}. Did you mean {field.name}\?"):
            config.load_settings(write(tmp_path, text))
    else:
        warnings = config.load_settings(write(tmp_path, text)).warnings
        assert warnings == (f"Unknown setting {cls.__config_label__} {typo} is ignored. Did you mean {field.name}?",)


def test_unknown_things_elsewhere_are_reported_and_ignored(tmp_path):
    settings = config.load_settings(write(tmp_path, (
        "[whatever]\nx = 1\n"
        "[machines.gpu]\nmain_modle = \"x\"\n"
        "[mcp]\nmost_tool = 3\n"
        "[[mcp.servers]]\nname = \"files\"\ncommand = \"x\"\nrun_at_onc = [\"a\"]\n"
        "[connectors]\nsugest = true\n"
        "[[meeting_services]]\nid = \"svc_notes\"\nname = \"N\"\nurl = \"https://notes.example.com/mcp\"\nspce = \"work\"\n"
        "[inbox]\nrecent_day = 5\n"
        "[research]\npagez = 5\n"
    )))
    assert set(settings.warnings) == {
        "Unknown section [whatever] is ignored.",
        "Unknown setting [machines.gpu] main_modle is ignored. Did you mean main_model?",
        "Unknown setting [mcp] most_tool is ignored. Did you mean most_tools?",
        "Unknown setting [[mcp.servers]] run_at_onc is ignored. Did you mean run_at_once?",
        "Unknown setting [connectors] sugest is ignored. Did you mean suggest?",
        "Unknown setting [[meeting_services]] spce is ignored. Did you mean space?",
        "Unknown setting [inbox] recent_day is ignored. Did you mean recent_days?",
        "Unknown setting [research] pagez is ignored. Did you mean pages?",
    }
    assert settings.research.pages == 100  # nothing was read from the misspelled key


def test_more_than_one_typo_says_so_in_the_same_line(tmp_path):
    with pytest.raises(ConfigError, match=r"Unknown setting \[privacy\] mial. Did you mean mail\?.*\(1 more like it.\)"):
        config.load_settings(write(tmp_path, "[privacy]\nmial = false\nmesages = false\n"))


def test_the_check_command_prints_the_warnings_without_starting_the_server(tmp_path, capsys):
    path = write(tmp_path, f'[server]\ndata_dir = "{tmp_path / "data"}"\n[research]\npagez = 5\n')
    try:
        cli.check(["--config", str(path)])
    except SystemExit:  # it stops with a failure when SOUL.md is missing; the lines are what is looked at
        pass
    assert "warning: Unknown setting [research] pagez is ignored. Did you mean pages?" in capsys.readouterr().out


def test_the_check_command_stops_on_a_typo_in_a_privacy_setting(tmp_path):
    path = write(tmp_path, "[privacy]\nmial = false\n")
    with pytest.raises(SystemExit, match=r"cannot read the config: Unknown setting \[privacy\] mial. Did you mean mail\?"):
        cli.check(["--config", str(path)])


def doctor_says(path, monkeypatch) -> tuple[int, str]:
    monkeypatch.setattr(doctor.Doctor, "lines", lambda self: [])  # the machines are not what is looked at here
    said: list[str] = []
    code = doctor.run(["--config", str(path)], Tools(say=said.append))
    return code, "\n".join(said)


def test_the_doctor_shows_the_warnings(tmp_path, monkeypatch):
    path = write(tmp_path, f'[server]\ndata_dir = "{tmp_path / "data"}"\n[research]\npagez = 5\n')
    code, text = doctor_says(path, monkeypatch)
    assert code == 0
    assert "Unknown setting [research] pagez is ignored. Did you mean pages?" in text


def test_the_doctor_shows_a_refusal_as_one_line_to_fix(tmp_path, monkeypatch):
    path = write(tmp_path, '[privacy]\nwork_accounts = "false"\n')
    code, text = doctor_says(path, monkeypatch)
    assert code == 1
    assert "[privacy] work_accounts accepts only true or false, without quotes. Found 'false'." in text
    assert "Traceback" not in text


def test_the_doctor_shows_a_typo_in_a_privacy_setting_as_something_to_fix(tmp_path, monkeypatch):
    code, text = doctor_says(write(tmp_path, "[privacy]\nmial = false\n"), monkeypatch)
    assert code == 1
    assert "Unknown setting [privacy] mial. Did you mean mail?" in text


def test_the_doctor_names_a_byte_order_mark(tmp_path, monkeypatch):
    path = tmp_path / "june.toml"
    path.write_bytes(b"\xef\xbb\xbf[server]\nport = 9000\n")
    code, text = doctor_says(path, monkeypatch)
    assert code == 1 and "byte-order mark" in text


# --- the whole thing, as the tester ran it (issue 476) -----------------------------------------------


def privacy_and_outlook(tmp_path, written: str, name="june.toml") -> Path:
    return write(
        tmp_path,
        f"[privacy]\nmail = {written}\nmessages = {written}\nwork_accounts = {written}\n[outlook]\nclient_id = \"{CLIENT_ID}\"\n",
        name,
    )


def test_with_the_switches_written_as_false_connecting_is_turned_off(real_settings, tmp_path):
    loaded = config.load_settings(privacy_and_outlook(tmp_path, "false"))
    client = start(dataclasses.replace(real_settings, privacy=loaded.privacy, outlook=loaded.outlook))
    try:
        for source in ("mail", "messages", OUTLOOK_ID):
            refused = client.post(f"/v1/sources/{source}/connect", json={})
            assert refused.status_code == 409, (source, refused.text)
            assert "off in the server's config" in refused.text, (source, refused.text)  # "turned off", or "Work accounts are off"
    finally:
        client.__exit__(None, None, None)


def test_with_the_switches_written_as_quoted_false_the_server_never_starts_so_nothing_connects(tmp_path):
    with pytest.raises(ConfigError, match=r"\[privacy\] mail accepts only true or false"):
        config.load_settings(privacy_and_outlook(tmp_path, '"false"'))
    for key in ("messages", "work_accounts"):  # each one alone is enough
        path = write(tmp_path, f'[privacy]\n{key} = "false"\n', f"{key}.toml")
        with pytest.raises(ConfigError, match=rf"\[privacy\] {key} accepts only true or false"):
            config.load_settings(path)
    for table, key in (("checkins", "enabled"), ("worker", "enabled"), ("server", "docs")):  # the same slip left these on
        with pytest.raises(ConfigError, match=rf"\[{table}\] {key} accepts only true or false"):
            config.load_settings(write(tmp_path, f'[{table}]\n{key} = "false"\n', f"{table}.toml"))
