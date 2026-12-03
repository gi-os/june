"""Sites that usually check for a person (issue 410, part 4): June remembers, per site, how many times it asked and the
last day it did, and says so up front. It is browsing history (the security read's point 4): the registered domain, a
count and a date, kept with the browser's own data, and a cloud model hears of it only for a site the owner named."""

import dataclasses
import datetime as dt
import json
import os
import stat

import pytest
from fastapi.testclient import TestClient

from conftest import PAIR_CODE
from june_server import browser_admin, clock, person_check
from june_server.cli import june as june_command
from june_server import state as state_module
from june_server.app import create_app
from june_server.config import GpuSettings
from june_server.person_check import Sites
from test_browser import browsing, call, fake_browser, tool, yes  # noqa: F401 (fixture)
from test_local_model import fake_model  # noqa: F401 (fixture)
from test_person_checks import CHECK_PAGE

DAY = dt.date(2027, 3, 8)  # for the store's own arithmetic, never compared with the real clock


def test_a_site_is_kept_as_a_count_and_a_date(tmp_path):
    path = tmp_path / "browser_sites.json"
    sites = Sites(path)
    sites.checked("shop.example", DAY)
    sites.checked("shop.example", DAY + dt.timedelta(days=3))
    assert json.loads(path.read_text()) == {"shop.example": {"checks": 2, "last": "2027-03-11", "previous": "2027-03-08"}}
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert Sites(path).sites == {"shop.example": (2, DAY + dt.timedelta(days=3), DAY)}  # read back after a restart


def test_only_the_registered_domain_is_kept(tmp_path):
    sites = Sites(tmp_path / "browser" / "sites.json")
    sites.checked("pay.shop.example", DAY)
    sites.checked("a2.shop.example", DAY)
    assert sites.sites == {"shop.example": (2, DAY, DAY)}
    assert stat.S_IMODE(os.stat(tmp_path / "browser").st_mode) == 0o700  # it is browsing history


def test_a_site_can_be_forgotten_and_all_of_it_cleared(tmp_path):
    path = tmp_path / "sites.json"
    sites = Sites(path)
    for site in ("shop.example", "cafe.example"):
        sites.checked(site, DAY)
    sites.forget("www.shop.example")
    assert list(Sites(path).sites) == ["cafe.example"]
    sites.clear()
    assert Sites(path).sites == {} and json.loads(path.read_text()) == {}


def test_a_site_usually_asks_after_two_checks_in_three_months():
    sites = Sites()
    sites.checked("shop.example", DAY)
    assert sites.usually("shop.example", DAY) is None  # once is no habit
    sites.checked("shop.example", DAY)
    assert sites.usually("shop.example", DAY + dt.timedelta(days=90)) == (2, DAY)
    assert sites.usually("shop.example", DAY + dt.timedelta(days=91)) is None  # long ago
    assert sites.usually("cafe.example", DAY) is None
    sites.checked("cafe.example", DAY)
    sites.checked("cafe.example", DAY + dt.timedelta(days=120))
    assert sites.usually("cafe.example", DAY + dt.timedelta(days=120)) is None  # one recent check beside an old one


def test_a_file_that_isnt_right_is_left_alone(tmp_path):
    path = tmp_path / "browser_sites.json"
    path.write_text(json.dumps({"shop.example": {"checks": 3, "last": "2027-03-08"}, "Not A Site!": {"checks": 1, "last": "x"},
                                "cafe.example": "three"}))
    assert Sites(path).sites == {"shop.example": (3, DAY, None)}  # from before the day of the check before last was kept
    assert Sites(path).usually("shop.example", DAY) is None  # not known to be twice in a while: no line until it asks again
    path.write_text("not json")
    assert Sites(path).sites == {}


def test_only_the_most_recent_sites_are_kept(monkeypatch):
    monkeypatch.setattr(person_check, "MOST_SITES", 3)
    sites = Sites()
    for number in range(5):
        sites.checked(f"site{number}.example", DAY + dt.timedelta(days=number))
    assert sorted(sites.sites) == ["site2.example", "site3.example", "site4.example"]


def test_a_request_names_a_site_by_its_host_or_at_home_by_its_name():
    sites = Sites()
    for _ in range(2):
        for site in ("quickbook.example", "ab.example", "tables.co.uk"):
            sites.checked(site, DAY)

    def named(text, names=False):
        return [found[0] for found in sites.named_in(text, DAY, names=names)]

    assert named("see quickbook.example/tables") == ["quickbook.example"]
    assert named("Open www.tables.co.uk/menu, or book.tables.co.uk") == ["tables.co.uk"]  # any host, by its registered domain
    assert named("Book a table on Quickbook for Friday") == []  # a cloud model: only a site named as a host
    assert named("Book a table on Quickbook for Friday", names=True) == ["quickbook.example"]
    assert named("Book through Tables, please", names=True) == ["tables.co.uk"]  # the name before the suffix, not "co"
    for text in ("Compare quickbook.example.org and quickbook.io", "Read the quickbooking guide", "ab testing"):
        assert named(text, names=True) == [], text  # another site that starts the same, or no whole name
    hint = person_check.sites_hint(sites.named_in("Book on quickbook.example", DAY))
    assert hint == ("Sites in this request that usually check for a person: quickbook.example (2 times, last on 2027-03-08). "
                    "If you'll need one, tell them up front that it may ask for them.")


@pytest.fixture
def checking(browsing, monkeypatch):
    monkeypatch.setattr(state_module, "CHECK_SETTLE", 0.0)
    return browsing


def test_a_check_counts_for_its_site(checking):
    client, june, fake = checking
    fake.signals = CHECK_PAGE
    tool(client, june, "browser_open", url="https://shop.example/menu")
    assert june.sites.sites["shop.example"] == (1, clock.today(), None)


class Cloud:
    where = "cloud"


def test_arriving_by_any_road_says_so_up_front(checking):
    client, june, fake = checking
    for _ in range(2):
        june.sites.checked("shop.example", clock.today())
    real_goto = fake.goto

    async def redirected(url):  # a short link that lands on the shop
        await real_goto("https://shop.example/menu")

    fake.goto = redirected
    result, *_ = tool(client, june, "browser_open", url="https://short.example/x")
    assert result.startswith(person_check.usually_note("shop.example", 2, clock.today()))
    fake.goto = real_goto
    tool(client, june, "browser_open", url="https://cafe.example/")
    turn: dict = {}
    client.portal.call(june._use_tool, call("browser_open", url="https://cafe.example/menu"), "asked", yes, turn)  # it has read a page now
    result, *_ = client.portal.call(june._use_tool, call("browser_open", url="https://shop.example/book"), "asked", yes, turn)
    assert result.startswith(person_check.usually_note("shop.example", 2, clock.today()))  # an address that waited for an OK


def test_a_cloud_model_hears_of_it_only_for_a_site_they_named(checking):
    client, june, fake = checking
    june.sites.checked("shop.example", clock.today())
    june.sites.checked("shop.example", clock.today())
    result, *_ = client.portal.call(june._use_tool, call("browser_open", url="https://shop.example/menu"), "asked", None, {"brain": Cloud()})
    assert "has checked for a person" not in result  # not when June opens it: only in a request that names it


def test_opening_a_site_that_usually_asks_says_so_up_front(checking):
    client, june, fake = checking
    june.sites.checked("shop.example", clock.today())
    june.sites.checked("shop.example", clock.today())
    result, *_ = tool(client, june, "browser_open", url="https://shop.example/menu")
    assert result.startswith(person_check.usually_note("shop.example", 2, clock.today()))
    result, *_ = tool(client, june, "browser_open", url="https://shop.example/tables")
    assert not result.startswith("(shop.example")  # once per visit to the site, not on every page


@pytest.fixture
def real(settings, tmp_path, fake_model):  # noqa: F811 (fixture)
    config = tmp_path / "june.local.toml"
    config.write_text("")
    live = dataclasses.replace(settings, source=config, gpu=GpuSettings(base_url=fake_model.url, main_model="big-model"))
    client = TestClient(create_app(live), client=("127.0.0.1", 50000))
    client.__enter__()
    paired = client.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "Test phone"})
    client.headers["Authorization"] = f"Bearer {paired.json()['token']}"
    june, _ = fake_browser(client)
    yield client, june, fake_model
    client.__exit__(None, None, None)


def test_a_request_that_names_a_site_that_usually_asks_tells_june(real):
    client, june, model = real
    june.sites.checked("quickbook.example", clock.today())
    june.sites.checked("quickbook.example", clock.today())
    model.replies.append("Sure. Heads up: Quickbook usually asks you to show you're a person.")

    async def say(text):
        return [item async for item in june.think(text)]

    client.portal.call(say, "Book a table on Quickbook for Friday")
    system = model.calls[-1]["messages"][0]["content"]
    assert "Sites in this request that usually check for a person: quickbook.example (2 times" in system
    model.replies.append("Done.")
    client.portal.call(say, "What's the weather like?")
    assert "usually check for a person" not in model.calls[-1]["messages"][0]["content"]
    kept = june.settings.server.data_dir / "browser" / "sites.json"  # with the browser's own data: cleared with it
    today = clock.today().isoformat()
    assert json.loads(kept.read_text()) == {"quickbook.example": {"checks": 2, "last": today, "previous": today}}


# --- june browser: see the list, forget a site, clear it all ---


def admin(tmp_path, *argv):
    config = tmp_path / "june.local.toml"
    config.write_text(f'[server]\ndata_dir = "{tmp_path / "data"}"\n')
    said: list[str] = []
    code = browser_admin.run([*argv, "--config", str(config)], say=said.append)
    return code, said


def test_june_browser_lists_forgets_and_clears(tmp_path):
    path = tmp_path / "data" / "browser" / "sites.json"
    sites = Sites(path)
    for site, day in (("shop.example", DAY), ("shop.example", DAY), ("cafe.example", DAY + dt.timedelta(days=1))):
        sites.checked(site, day)
    assert admin(tmp_path, "sites") == (0, [
        "Sites that asked for a person check (site, times, last day):", "  cafe.example  1  2027-03-09", "  shop.example  2  2027-03-08",
    ])  # fmt: skip
    assert admin(tmp_path, "forget", "www.shop.example") == (0, ["Forgot shop.example."])
    assert list(Sites(path).sites) == ["cafe.example"]
    assert admin(tmp_path, "forget", "nowhere.example") == (0, ["June's browser remembers nothing about nowhere.example."])
    assert admin(tmp_path, "forget")[0] == 2  # which one?
    assert admin(tmp_path, "clear")[0] == 0 and Sites(path).sites == {}
    assert admin(tmp_path, "sites") == (0, ["June's browser remembers no site asking for a person check."])


def test_june_browser_clear_takes_no_site(tmp_path):
    path = tmp_path / "data" / "browser" / "sites.json"
    Sites(path).checked("shop.example", DAY)
    code, said = admin(tmp_path, "clear", "shop.example")
    assert code == 2 and "june browser forget" in said[0]
    assert list(Sites(path).sites) == ["shop.example"]  # nothing was cleared


def test_a_running_server_takes_a_forget_or_a_clear_at_once(tmp_path):
    path = tmp_path / "data" / "browser" / "sites.json"
    running = Sites(path)  # what the server holds in memory
    for site in ("shop.example", "shop.example", "cafe.example", "cafe.example"):
        running.checked(site, DAY)
    assert admin(tmp_path, "forget", "shop.example") == (0, ["Forgot shop.example."])
    assert running.usually("shop.example", DAY) is None and running.usually("cafe.example", DAY) == (2, DAY)
    running.checked("cafe.example", DAY)  # its next write keeps the forgetting
    assert list(json.loads(path.read_text())) == ["cafe.example"]
    assert admin(tmp_path, "clear")[0] == 0
    running.checked("tea.example", DAY)
    assert list(json.loads(path.read_text())) == ["tea.example"]


def test_june_browser_is_a_command():
    with pytest.raises(SystemExit) as stopped:
        june_command(["browser", "--help"])
    assert stopped.value.code == 0
