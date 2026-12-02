"""June's own web browser (contract 0.5).

A Chromium on the home server, driven with Playwright. June uses it through
tools (open, read, scroll, back, sign in, ask for help); you watch
it live from the app and can take it over at any time:

- the page is read as text, with a short reference ("e12") on every link,
  button and field, so a model that can't see images can still use it;
- frames stream to the app over ``/browser/live`` only while someone watches;
- any input from you makes the browser ``yours``: June's tools wait until you
  hand it back, or until two minutes pass with no input from you;
- when June is stuck on something it mustn't do alone (a captcha, a one-time
  code), it asks for help: the state is ``needs_you`` and you take over;
- the browser starts when first needed and stops after 15 idle minutes.

The browser itself sits behind ``Backend`` so the tests can use a fake one.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

log = logging.getLogger("june.browser")

VIEWPORT = (1280, 800)
YOURS_FOR = 120.0  # seconds without input from you before June may use it again
IDLE_STOP = 15 * 60.0
WORKING_FOR = 5.0  # June still counts as working this long after a tool, so a turn doesn't flicker
HELP_TIMEOUT = 15 * 60.0
MOST_TEXT = 6000  # characters of a page's text June reads at once
MOST_ELEMENTS = 120
KEYS = {"Enter", "Tab", "Backspace", "Escape", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"}

# Read only rendered, non-editable text from the current viewport.
_READ_PAGE = """
() => {
  const seen = [];
  let n = 0;
  const privateSelector = 'input, textarea, select, [contenteditable]:not([contenteditable=false])';
  const onscreen = r => r.right > 0 && r.bottom > 0 && r.left < innerWidth && r.top < innerHeight;
  const visible = el => getComputedStyle(el).visibility === 'visible';
  const name = el => (el.getAttribute('aria-label') ||
    (!el.closest(privateSelector) && !el.querySelector(privateSelector) ? el.innerText : '') || el.placeholder ||
    el.getAttribute('title') || el.getAttribute('alt') || el.name || '').replace(/\\s+/g, ' ').trim().slice(0, 80);
  const query = 'a[href], button, input, select, textarea, [role=button], [role=link], [role=checkbox], [role=tab], [contenteditable=true]';
  for (const el of document.querySelectorAll(query)) {
    if (!visible(el) || !Array.from(el.getClientRects()).some(onscreen) || el.disabled || el.type === 'hidden') continue;
    if (n >= LIMIT) break;
    const ref = 'e' + (++n);
    const tag = el.tagName.toLowerCase();
    let kind = el.getAttribute('role') || (tag === 'a' ? 'link' : tag === 'input' ? 'field:' + (el.type || 'text') : tag);
    if (tag === 'textarea') kind = 'field:text';
    seen.push({ref, kind, name: name(el)});
  }
  const lines = [];
  let length = 0;
  if (document.body) {
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    const range = document.createRange();
    for (let node; (node = walker.nextNode()) && length < TEXT_LIMIT;) {
      const parent = node.parentElement;
      const text = node.textContent.trim();
      if (!text || !visible(parent) || parent.closest(privateSelector + ', script, style, noscript')) continue;
      range.selectNodeContents(node);
      if (Array.from(range.getClientRects()).some(onscreen)) {
        lines.push(text.slice(0, TEXT_LIMIT - length));
        length += text.length + 1;
      }
    }
  }
  const text = lines.join('\\n');
  return {title: document.title, url: location.href, text, elements: seen};
}
"""

# Where a sign-in form keeps the user name, best guess first.
_USER_FIELDS = (
    "input[autocomplete=username]:visible",
    "input[type=email]:visible",
    "input[name*=email i]:visible",
    "input[name*=user i]:visible",
    "input[name*=login i]:visible",
    "input[id*=email i]:visible",
    "input[id*=user i]:visible",
    "input[id*=login i]:visible",
)
_PASSWORD_FIELD = "input[type=password]:not([autocomplete=new-password]):visible"
_SAME_FORM = """(field, {form, url, action}) =>
    field.isConnected && field.ownerDocument === document && location.href === url &&
    field.type === 'password' && field.form === form && form.action === action &&
    !field.disabled && !field.readOnly && field.getClientRects().length > 0
"""


@dataclass(frozen=True)
class LoginTarget:
    page: Any
    url: str
    form: Any
    action: str
    password: Any
    username: Any


class BrowserBusy(Exception):
    """You have the browser right now."""


class Backend:
    """What June's browser needs from a real browser. ``PlaywrightBackend`` is the real one."""

    url = ""

    async def start(self, on_frame: Callable[[str, int, int], None], on_page: Callable[[], None]) -> None: ...
    async def stop(self) -> None: ...
    async def watch(self, on: bool) -> None: ...
    async def page_title(self) -> str: ...
    async def goto(self, url: str) -> None: ...
    async def back(self) -> None: ...
    async def settle(self) -> None: ...
    async def read(self) -> dict: ...
    async def scroll(self, dx: float, dy: float, x: float | None = None, y: float | None = None) -> None: ...
    async def tap(self, x: float, y: float) -> None: ...
    async def type_text(self, text: str) -> None: ...
    async def press(self, key: str) -> None: ...
    async def login_target(self) -> LoginTarget | None: ...
    async def login_is_current(self, target: LoginTarget) -> bool: ...
    async def fill_login(self, target: LoginTarget, username: str, password: str, allowed: Callable[[], bool]) -> bool: ...


class PlaywrightBackend(Backend):
    """Chromium through Playwright, with a profile of its own so sign-ins last."""

    def __init__(self, profile: Path) -> None:
        self.profile = profile
        self._playwright = None
        self._context = None
        self._page = None
        self._cdp = None
        self._watching = False
        self._on_frame = None
        self._on_page = None
        self._private_pages = set()
        self._observed_pages = set()
        self._switching = asyncio.Lock()

    @property
    def url(self) -> str:
        return self._page.url if self._page else ""

    async def page_title(self) -> str:
        return await self._page.title() if self._page else ""

    async def start(self, on_frame, on_page) -> None:
        from playwright.async_api import async_playwright

        self._on_frame, self._on_page = on_frame, on_page
        self._playwright = await async_playwright().start()
        self.profile.mkdir(parents=True, exist_ok=True)
        try:
            self._context = await self._playwright.chromium.launch_persistent_context(
                str(self.profile), headless=True, viewport={"width": VIEWPORT[0], "height": VIEWPORT[1]}
            )
        except Exception:
            await self._playwright.stop()
            self._playwright = None
            raise
        self._context.on("page", lambda page: asyncio.ensure_future(self._use(page)))
        await self._use(self._context.pages[0] if self._context.pages else await self._context.new_page())

    async def _use(self, page, replacing=None) -> None:
        """Follow the newest page (a link that opens a new tab, say)."""
        async with self._switching:
            if self._context is None or page.is_closed() or self._page is page:
                return
            if replacing is not None and self._page is not replacing:
                return
            self._page = page
            if page not in self._observed_pages:
                self._observed_pages.add(page)
                page.on("close", lambda *_: asyncio.ensure_future(self._page_closed(page)))
                page.on("domcontentloaded", lambda *_: self._private_pages.discard(page))
                page.on("framenavigated", lambda frame: (
                    self._page is page and frame == page.main_frame and self._on_page and self._on_page()
                ))
            if self._watching:
                await self._screencast(True)
            if self._on_page:
                self._on_page()

    async def _page_closed(self, page) -> None:
        self._private_pages.discard(page)
        self._observed_pages.discard(page)
        context = self._context
        if context is None or self._page is not page:
            return
        with contextlib.suppress(Exception):
            opener = await page.opener()
            if self._context is not context or self._page is not page:
                return
            replacement = opener if opener and not opener.is_closed() else next(iter(context.pages), None)
            await self._use(replacement or await context.new_page(), replacing=page)

    async def _screencast(self, on: bool) -> None:
        if self._cdp is not None:
            with contextlib.suppress(Exception):
                await self._cdp.send("Page.stopScreencast")
                await self._cdp.detach()
            self._cdp = None
        if not on or self._page is None:
            return
        self._cdp = cdp = await self._context.new_cdp_session(self._page)

        def frame(event) -> None:
            if self._cdp is not cdp:
                return
            asyncio.ensure_future(ack(event["sessionId"]))
            meta = event.get("metadata") or {}
            if self._on_frame:
                width = int(meta.get("deviceWidth") or VIEWPORT[0])
                height = int(meta.get("deviceHeight") or VIEWPORT[1])
                self._on_frame(event["data"], width, height)

        async def ack(session_id) -> None:
            with contextlib.suppress(Exception):
                await cdp.send("Page.screencastFrameAck", {"sessionId": session_id})

        cdp.on("Page.screencastFrame", frame)
        await cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 60, "maxWidth": VIEWPORT[0], "maxHeight": VIEWPORT[1]})
        page = self._page
        with contextlib.suppress(Exception):
            initial = await page.screenshot(type="jpeg", quality=60, timeout=2_000)
            if self._on_frame and self._cdp is cdp:
                self._on_frame(base64.b64encode(initial).decode("ascii"), *VIEWPORT)

    async def watch(self, on: bool) -> None:
        async with self._switching:
            self._watching = on
            await self._screencast(on)

    async def stop(self) -> None:
        async with self._switching:
            context, self._context = self._context, None
            await self._screencast(False)
        if context:
            await context.close()
        if self._playwright:
            await self._playwright.stop()
        self._context = self._page = self._playwright = None
        self._private_pages.clear()
        self._observed_pages.clear()

    async def goto(self, url: str) -> None:
        await self._page.goto(url, wait_until="domcontentloaded", timeout=30_000)
        await self.settle()

    async def back(self) -> None:
        await self._page.go_back(wait_until="domcontentloaded", timeout=15_000)

    async def settle(self) -> None:
        """Give a page a moment to load what a click or a submit started."""
        await asyncio.sleep(0.5)
        with contextlib.suppress(Exception):
            await self._page.wait_for_load_state("domcontentloaded", timeout=8_000)
        with contextlib.suppress(Exception):
            await self._page.wait_for_load_state("networkidle", timeout=3_000)

    async def read(self) -> dict:
        page = self._page
        if page not in self._private_pages:
            result = await page.evaluate(_READ_PAGE.replace("TEXT_LIMIT", str(MOST_TEXT)).replace("LIMIT", str(MOST_ELEMENTS)))
            if page not in self._private_pages:
                return result
        return {"text": "The sign-in page is private. Ask the owner to finish and navigate away."}

    async def scroll(self, dx, dy, x=None, y=None) -> None:
        if x is None or y is None:
            await self._page.evaluate("(delta) => window.scrollBy({...delta, behavior: 'instant'})", {"left": dx, "top": dy})
            return
        await self._page.mouse.move(float(x), float(y))
        await self._page.mouse.wheel(dx, dy)

    async def tap(self, x, y) -> None:
        await self._page.mouse.click(x, y)

    async def type_text(self, text: str) -> None:
        await self._page.keyboard.insert_text(text)

    async def press(self, key: str) -> None:
        await self._page.keyboard.press(key)

    async def _first(self, root, selectors):
        for selector in selectors:
            field = await root.query_selector(selector + ":not([type=password])")
            if field is not None:
                return field
        return None

    async def login_target(self) -> LoginTarget | None:
        page = self._page
        if not page or not https_origin(page.url):
            return None
        url = page.url
        await page.wait_for_load_state("domcontentloaded", timeout=2_000)
        document = await page.query_selector("html")
        if document is None:
            return None
        fields = await document.query_selector_all(_PASSWORD_FIELD)
        if len(fields) != 1:
            return None
        form = await fields[0].query_selector("xpath=ancestor::form[1]")
        if form is None:
            return None
        action = await form.evaluate("form => form.action")
        if not action or https_origin(action) != https_origin(url):
            return None
        target = LoginTarget(page, url, form, action, fields[0], await self._first(form, _USER_FIELDS))
        return target if await self.login_is_current(target) else None

    async def login_is_current(self, target: LoginTarget) -> bool:
        page = target.page
        if self._page is not page or page.is_closed() or page.url != target.url:
            return False
        try:
            return await target.password.evaluate(_SAME_FORM, self._form_guard(target))
        except Exception:
            return False

    @staticmethod
    def _form_guard(target: LoginTarget) -> dict:
        return {"form": target.form, "url": target.url, "action": target.action}

    async def fill_login(self, target: LoginTarget, username: str, password: str, allowed: Callable[[], bool]) -> bool:
        if not await self.login_is_current(target) or not allowed():
            return False
        self._private_pages.add(target.page)
        try:
            if target.username is not None and username:
                if not await target.username.evaluate("(field, form) => field.form === form", target.form):
                    return False
                await target.username.fill(username, timeout=2_000)
            if not await self.login_is_current(target) or not allowed():
                return False
            # Check and fill in one DOM operation; waiting for a locator can outlive the approval.
            return await target.password.evaluate(
                f"""(field, args) => {{
                    if (!({_SAME_FORM})(field, args)) return false;
                    const setValue = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
                    setValue.call(field, args.password);
                    field.dispatchEvent(new InputEvent('input', {{bubbles: true}}));
                    field.dispatchEvent(new Event('change', {{bubbles: true}}));
                    return true;
                }}""",
                {**self._form_guard(target), "password": password},
            )
        except Exception:
            return False  # Playwright errors can include supplied values.


def domain_of(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    return host.removeprefix("www.")


def https_origin(url: str) -> tuple[str, int] | None:
    try:
        parts = urlsplit(url)
        if parts.scheme == "https" and parts.hostname and parts.username is None and parts.password is None:
            return parts.hostname, 443 if parts.port is None else parts.port
    except ValueError:
        pass
    return None


def web_address(url: str) -> str | None:
    """An address typed by a person or a model, as a full http(s) URL, or None."""
    url = url.strip()
    if url and "://" not in url:
        if re.match(r"[a-zA-Z][\w+.-]*:(?!\d)", url):
            return None  # javascript:, data:, mailto: and the like
        url = "https://" + url
    parts = urlsplit(url)
    try:
        parts.port  # noqa: B018 - raises on a port that isn't a number
    except ValueError:
        return None
    return url if parts.scheme in ("http", "https") and parts.hostname else None


class JuneBrowser:
    def __init__(self, make_backend: Callable[[], Backend]) -> None:
        self._make = make_backend
        self._backend: Backend | None = None
        self._starting = asyncio.Lock()
        self.state = "idle"
        self.note: str | None = None
        self.title = ""
        self._last_used = 0.0
        self._viewers: set[asyncio.Queue] = set()
        self._frame: dict | None = None
        self._stopper: asyncio.Task | None = None
        self._idle_later: asyncio.TimerHandle | None = None
        self._takeover_later: asyncio.TimerHandle | None = None
        self._handoff: asyncio.Event | None = None
        self.on_change: Callable[[str, str | None], None] | None = None  # Today card and chat message

    # --- who has it ---

    def status(self) -> dict:
        status = {"state": self.state}
        url = self._backend.url if self._backend else ""
        if url and url != "about:blank":
            status["url"] = url
            if self.title:
                status["title"] = self.title
        if self.note:
            status["note"] = self.note
        return status

    def _set(self, state: str, note: str | None = None) -> None:
        if (state, note) == (self.state, self.note):
            return
        self.state, self.note = state, note
        self._publish({"type": "state", "state": state, **({"note": note} if note else {})})
        if self.on_change:
            self.on_change(state, note)

    def _give_back(self) -> None:
        if self._takeover_later:
            self._takeover_later.cancel()
            self._takeover_later = None
        if self.state == "yours":
            self._set("idle")
            if self._handoff is not None:
                self._handoff.set()

    # --- running the browser ---

    async def _ready(self) -> Backend:
        async with self._starting:
            if self._backend is None:
                backend = self._make()
                await backend.start(self._got_frame, self._page_changed)
                self._backend = backend
                if self._viewers:
                    await backend.watch(True)
        self._last_used = time.monotonic()
        self._schedule_stop()
        return self._backend

    def _schedule_stop(self) -> None:
        if self._stopper and not self._stopper.done():
            return

        async def later() -> None:
            while self._backend is not None:
                await asyncio.sleep(60)
                idle = time.monotonic() - self._last_used
                if idle >= IDLE_STOP and not self._viewers and self.state == "idle":
                    await self.close()

        self._stopper = asyncio.get_running_loop().create_task(later())

    async def close(self) -> None:
        backend, self._backend, self._frame = self._backend, None, None
        if backend:
            try:
                await backend.stop()
            except Exception as problem:
                log.warning("Couldn't stop the browser cleanly: %s", problem)

    async def stop(self) -> None:
        if self._stopper:
            self._stopper.cancel()
        if self._idle_later:
            self._idle_later.cancel()
        if self._takeover_later:
            self._takeover_later.cancel()
        await self.close()

    def _got_frame(self, image: str, width: int, height: int) -> None:
        self._frame = {"type": "frame", "image": image, "width": width, "height": height}
        self._publish(self._frame)

    def _page_changed(self) -> None:
        backend = self._backend
        if backend is None:
            return

        async def tell() -> None:
            try:
                self.title = await backend.page_title()
            except Exception:
                self.title = ""
            self._publish({"type": "page", "url": backend.url, "title": self.title})

        asyncio.ensure_future(tell())

    def _publish(self, message: dict) -> None:
        for queue in list(self._viewers):
            if message.get("type") == "frame" and queue.qsize() > 4:
                continue  # a slow viewer misses frames, never a change of state or page
            queue.put_nowait(message)

    # --- the live view ---

    async def watch(self) -> asyncio.Queue:
        """Start watching: the state, the page and the last frame, then every change."""
        queue: asyncio.Queue = asyncio.Queue()
        backend = await self._ready()
        queue.put_nowait({"type": "state", "state": self.state, **({"note": self.note} if self.note else {})})
        if backend.url and backend.url != "about:blank":
            queue.put_nowait({"type": "page", "url": backend.url, "title": self.title})
        if self._frame:
            queue.put_nowait(self._frame)
        self._viewers.add(queue)
        if len(self._viewers) == 1:
            try:
                await backend.watch(True)
            except Exception:
                self._viewers.discard(queue)
                raise
        return queue

    async def unwatch(self, queue: asyncio.Queue) -> None:
        self._viewers.discard(queue)
        if not self._viewers and self._backend:
            with contextlib.suppress(Exception):
                await self._backend.watch(False)

    async def your_input(self, message: dict, allowed: Callable[[], bool] | None = None) -> None:
        """Input from you in the live view. It makes the browser yours until you hand it back."""
        if allowed is not None and not allowed():
            return
        kind = message.get("type")
        if kind == "hand_back":
            self._give_back()
            return
        if kind not in ("tap", "scroll", "text", "key", "go", "back"):
            return
        backend = await self._ready()
        if allowed is not None and not allowed():
            return
        self._set("yours")
        if self._takeover_later:
            self._takeover_later.cancel()
        self._takeover_later = asyncio.get_running_loop().call_later(YOURS_FOR, self._give_back)
        try:
            if kind == "tap":
                await backend.tap(float(message["x"]), float(message["y"]))
            elif kind == "scroll":
                x, y = message.get("x"), message.get("y")
                await backend.scroll(
                    float(message.get("dx", 0)),
                    float(message.get("dy", 0)),
                    float(x) if x is not None else None,
                    float(y) if y is not None else None,
                )
            elif kind == "text":
                await backend.type_text(str(message.get("text", ""))[:2000])
            elif kind == "key" and message.get("key") in KEYS:
                await backend.press(str(message["key"]))
            elif kind == "go":
                if url := web_address(str(message.get("url", ""))):
                    await backend.goto(url)
            elif kind == "back":
                await backend.back()
        except (KeyError, ValueError, TypeError):
            return
        except Exception:  # Browser errors may contain the owner's text or private URL.
            log.info("Browser input %s didn't go through", kind)

    # --- June's tools ---

    async def use(self) -> Backend:
        """The browser for June, unless you have it."""
        if self.state in ("yours", "needs_you"):
            raise BrowserBusy
        if self._idle_later:
            self._idle_later.cancel()
            self._idle_later = None
        backend = await self._ready()
        if self.state in ("yours", "needs_you"):
            raise BrowserBusy
        self._set("working")
        return backend

    def can_fill(self, backend: Backend) -> bool:
        return self._backend is backend and self.state not in ("yours", "needs_you")

    def done(self) -> None:
        """June finished a step. It goes idle a moment later, unless another step comes first."""
        if self.state != "working":
            return
        if self._idle_later:
            self._idle_later.cancel()

        def idle() -> None:
            self._idle_later = None
            if self.state == "working":
                self._set("idle")

        self._idle_later = asyncio.get_running_loop().call_later(WORKING_FOR, idle)

    def ask_for_help(self, note: str) -> str:
        note = " ".join(note.split())[:140] or "Take a look at the browser"
        if self._idle_later:
            self._idle_later.cancel()
            self._idle_later = None
        if self._handoff is None or self._handoff.is_set():
            self._handoff = asyncio.Event()
        if self.state != "yours":
            self._set("needs_you", note)
        return note

    async def wait_for_hand_back(self) -> bool:
        if self._handoff is None:
            return True
        try:
            await asyncio.wait_for(self._handoff.wait(), HELP_TIMEOUT)
        except TimeoutError:
            if self.state == "needs_you":
                self._set("idle")
            return False
        return True


def describe_page(page: dict) -> str:
    """A page as June reads it: where it is, its text, then its links, buttons and fields with references."""
    text = (page.get("text") or "").strip()
    if len(text) > MOST_TEXT:
        text = text[:MOST_TEXT] + "\n… (more below: scroll and read again)"
    lines = [f"Page: {page.get('title') or '(no title)'}", f"Address: {page.get('url', '')}", "", text or "(no text)", ""]
    elements = page.get("elements") or []
    if elements:
        lines.append("Things visible on this page:")
        for element in elements:
            lines.append(f"- {element['ref']} {element['kind']} {element.get('name') or '(no name)'!r}")
    return "\n".join(lines)
