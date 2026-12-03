"""The live view while you have June's browser (issue 410): your finger pressed, moved and let go, and frames paced
for a phone. Slider and drag puzzles need press, move and release; the frames needed a cap."""

import asyncio
import glob
import os
import time

import pytest

from helpers import until
from june_server import browser as browser_module
from june_server.browser import FRAME_GAP_PRESSED, PlaywrightBackend, Viewer
from test_browser import FakeBackend, tool


class Finger(FakeBackend):
    """The fake browser, with your finger and the frame settings."""

    def __init__(self) -> None:
        super().__init__()
        self.paced: list[bool] = []
        self.sharp: list[bool] = []

    async def pointer(self, phase, x, y) -> None:
        self.inputs.append(("pointer", phase, x, y))

    def pace(self, pressed) -> None:
        self.paced.append(pressed)

    async def sharpen(self, on) -> None:
        self.sharp.append(on)


@pytest.fixture
def live(client, monkeypatch):
    monkeypatch.setattr(browser_module, "WAIT_STEP", 0.02)
    june = client.app.state.june
    fake = Finger()
    june.browser._make = lambda: fake
    return client, june, fake


def pointer(phase, x, y):
    return {"type": "pointer", "phase": phase, "x": x, "y": y}


def fingers(fake):
    return [step for step in fake.inputs if step[0] in ("pointer", "tap")]


def test_a_drag_goes_through_as_down_moves_and_up(live, monkeypatch):
    client, june, fake = live
    monkeypatch.setattr(browser_module, "MOVE_GAP", 0.0)
    with client.websocket_connect("/v1/browser/live") as socket:
        assert socket.receive_json() == {"type": "state", "state": "idle"}
        socket.receive_json()  # the first frame
        socket.send_json(pointer("down", 640, 400))
        assert socket.receive_json() == {"type": "state", "state": "yours"}
        for x in (660, 680):
            socket.send_json(pointer("move", x, 400))
        socket.send_json(pointer("up", 700, 401))
        until(lambda: ("pointer", "up", 700.0, 401.0) in fake.inputs)
    assert fingers(fake) == [
        ("pointer", "down", 640.0, 400.0), ("pointer", "move", 660.0, 400.0), ("pointer", "move", 680.0, 400.0),
        ("pointer", "up", 700.0, 401.0),
    ]  # fmt: skip
    assert fake.paced == [True, False]  # faster frames only while the finger is down


def test_moves_faster_than_a_screen_are_dropped_but_never_a_down_or_an_up(live, monkeypatch):
    client, june, fake = live
    monkeypatch.setattr(browser_module, "MOVE_GAP", 60.0)
    for message in (pointer("down", 10, 10), pointer("move", 20, 10), pointer("move", 30, 10), pointer("up", 40, 10)):
        client.portal.call(june.browser.your_input, message)
    assert fingers(fake) == [("pointer", "down", 10.0, 10.0), ("pointer", "move", 20.0, 10.0), ("pointer", "up", 40.0, 10.0)]


def test_an_up_with_no_down_only_moves_and_nonsense_is_ignored(live):
    client, june, fake = live
    client.portal.call(june.browser.your_input, pointer("up", 5, 6))
    for nonsense in ({"type": "pointer", "phase": "drag", "x": 1, "y": 1}, {"type": "pointer", "phase": "down"}, pointer("down", "left", 1)):
        client.portal.call(june.browser.your_input, nonsense)
    assert fingers(fake) == [("pointer", "move", 5.0, 6.0)]


def test_a_finger_left_down_is_let_go_on_hand_back(live):
    client, june, fake = live
    client.portal.call(june.browser.your_input, pointer("down", 10, 10))
    client.portal.call(june.browser.your_input, pointer("move", 50, 12))
    client.portal.call(june.browser.your_input, {"type": "hand_back"})
    assert fingers(fake)[-1] == ("pointer", "up", 50.0, 12.0) and june.browser.state == "idle"


def test_a_finger_left_down_is_let_go_when_the_view_closes(live):
    client, june, fake = live
    with client.websocket_connect("/v1/browser/live") as socket:
        socket.receive_json()
        socket.receive_json()
        socket.send_json(pointer("down", 10, 10))
        assert socket.receive_json()["state"] == "yours"
    until(lambda: fingers(fake)[-1:] == [("pointer", "up", 10.0, 10.0)])


def test_a_finger_that_goes_quiet_is_let_go(live, monkeypatch):
    client, june, fake = live
    monkeypatch.setattr(browser_module, "LET_GO_AFTER", 0.05)
    client.portal.call(june.browser.your_input, pointer("down", 10, 10))
    until(lambda: fingers(fake)[-1:] == [("pointer", "up", 10.0, 10.0)])


def test_a_tap_or_a_second_press_lets_go_first(live):
    client, june, fake = live
    client.portal.call(june.browser.your_input, pointer("down", 10, 10))
    client.portal.call(june.browser.your_input, {"type": "tap", "x": 30, "y": 30})
    client.portal.call(june.browser.your_input, pointer("down", 40, 40))
    client.portal.call(june.browser.your_input, pointer("down", 50, 50))
    assert fingers(fake) == [
        ("pointer", "down", 10.0, 10.0), ("pointer", "up", 10.0, 10.0), ("tap", 30.0, 30.0),
        ("pointer", "down", 40.0, 40.0), ("pointer", "up", 40.0, 40.0), ("pointer", "down", 50.0, 50.0),
    ]  # fmt: skip


def test_frames_are_sharper_while_june_needs_you_or_you_have_it(live):
    client, june, fake = live
    tool(client, june, "browser_open", url="https://shop.example/")
    tool(client, june, "browser_ask_for_help", note="Tick the box")
    until(lambda: fake.sharp == [True])
    client.portal.call(june.browser.your_input, {"type": "tap", "x": 1, "y": 1})  # yours: still sharp
    client.portal.call(june.browser.your_input, {"type": "hand_back"})
    until(lambda: fake.sharp == [True, False])


def test_a_slow_viewer_gets_every_change_and_only_the_newest_frame():
    async def scenario():
        viewer = Viewer()
        for message in ({"type": "frame", "image": "1"}, {"type": "state", "state": "yours"}, {"type": "frame", "image": "2"},
                        {"type": "page", "url": "https://shop.example/", "title": "Shop"}, {"type": "frame", "image": "3"}):
            viewer.put_nowait(message)
        got = [await viewer.get() for _ in range(3)]
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(viewer.get(), 0.05)
        viewer.put_nowait({"type": "frame", "image": "4"})  # nothing is lost to a get that timed out
        return got, await asyncio.wait_for(viewer.get(), 1)

    got, last = asyncio.run(scenario())
    assert [message.get("image") or message["type"] for message in got] == ["state", "page", "3"]
    assert last["image"] == "4"


# --- frames from a real screencast's point of view: paced acknowledgements ---


class FakeCdp:
    def __init__(self) -> None:
        self.sent: list[tuple[str, dict | None, float]] = []
        self.handlers: dict = {}

    def on(self, name, handler) -> None:
        self.handlers[name] = handler

    async def send(self, method, params=None) -> None:
        self.sent.append((method, params, time.monotonic()))

    async def detach(self) -> None:
        pass


class FakeContext:
    def __init__(self, cdp) -> None:
        self.cdp = cdp

    async def new_cdp_session(self, page):
        return self.cdp


def test_frames_are_paced_by_when_each_is_acknowledged(tmp_path, monkeypatch):
    monkeypatch.setattr(browser_module, "FRAME_GAP", 0.1)

    async def scenario():
        cdp = FakeCdp()
        backend = PlaywrightBackend(tmp_path)
        backend._context, backend._page, frames = FakeContext(cdp), object(), []
        backend._on_frame = lambda image, width, height: frames.append(image)
        backend.pace(False)
        await backend.watch(True)
        start = time.monotonic()
        for number in range(4):  # a burst: each acknowledgement must wait its turn
            cdp.handlers["Page.screencastFrame"]({"sessionId": number, "data": f"f{number}", "metadata": {}})
        await asyncio.sleep(0.05)
        early = [sent for sent in cdp.sent if sent[0] == "Page.screencastFrameAck"]
        await asyncio.sleep(0.4)
        acks = [when - start for method, _, when in cdp.sent if method == "Page.screencastFrameAck"]
        await backend.sharpen(True)
        return frames, len(early), acks, cdp.sent

    frames, early, acks, sent = asyncio.run(scenario())
    assert frames == ["f0", "f1", "f2", "f3"]  # every frame goes to the viewers at once
    assert early == 1 and len(acks) == 4
    assert all(later - earlier >= 0.08 for earlier, later in zip(acks, acks[1:]))  # about ten a second
    starts = [params["quality"] for method, params, _ in sent if method == "Page.startScreencast"]
    assert starts == [60, 80]  # sharper once June needs you or you have it: the screencast starts again


def _chromium() -> bool:
    homes = [os.environ.get("PLAYWRIGHT_BROWSERS_PATH", ""), os.path.expanduser("~/Library/Caches/ms-playwright"), os.path.expanduser("~/.cache/ms-playwright")]
    return any(glob.glob(os.path.join(home, "chromium_headless_shell-*")) for home in filter(None, homes))


SLIDER = """<!doctype html><title>Slide</title>
<style>#knob{position:absolute;left:100px;top:100px;width:40px;height:40px;background:#36c}
#spin{position:absolute;left:400px;top:100px;width:40px;height:40px;border:6px solid #ccc;border-top-color:#36c;
border-radius:50%;animation:s .8s linear infinite}@keyframes s{to{transform:rotate(360deg)}}</style>
<div id="knob"></div><div id="spin"></div>
<script>let down=false,start=0;const knob=document.getElementById('knob');
knob.addEventListener('mousedown',e=>{down=true;start=e.clientX-knob.offsetLeft});
addEventListener('mousemove',e=>{if(down)knob.style.left=(e.clientX-start)+'px'});
addEventListener('mouseup',()=>{down=false;document.title='released'});</script>"""


@pytest.mark.skipif(not _chromium(), reason="Needs Playwright's headless Chromium on this machine")
@pytest.mark.timeout(120)
def test_a_real_screencast_is_capped_and_a_real_drag_moves_a_slider(tmp_path):
    async def scenario():
        from playwright.async_api import async_playwright

        async with async_playwright() as playwright:
            chromium = await playwright.chromium.launch(headless=True)
            try:
                context = await chromium.new_context(viewport={"width": 1280, "height": 800})
                tab = await context.new_page()
                await tab.set_content(SLIDER)
                backend = PlaywrightBackend(tmp_path)
                backend._context, backend._page = context, tab
                frames: list[float] = []
                backend._on_frame = lambda image, width, height: frames.append(time.monotonic())
                await backend.watch(True)  # a spinner alone sends about sixty frames a second
                await asyncio.sleep(2.0)
                still, frames[:] = len(frames), []
                await backend.pointer("down", 120, 120)
                backend.pace(True)
                for step in range(1, 41):  # two seconds of finger at twenty moves a second
                    await backend.pointer("move", 120 + step * 5, 121)
                    await asyncio.sleep(0.05)
                await backend.pointer("up", 320, 121)
                backend.pace(False)
                pressed = len(frames)
                await backend.watch(False)
                left = await tab.evaluate("document.getElementById('knob').offsetLeft")
                return still, pressed, left, await tab.title()
            finally:
                await chromium.close()

    still, pressed, left, title = asyncio.run(scenario())
    assert 5 <= still <= 2.0 / browser_module.FRAME_GAP + 3  # about ten a second, not sixty
    assert still < pressed <= 2.6 / FRAME_GAP_PRESSED + 3  # about twenty while the finger is down
    assert left == 300 and title == "released"  # the page got a real press, moves and release
