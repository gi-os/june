"""June on Claude: the brain's interface, through the Anthropic API.

``ClaudeBrain`` answers to the same calls as ``brain.LocalModel`` (``turn``, ``call``,
``stream``, ``complete``, ``rewrite`` and ``.model``), so chat, Desk tasks, calls and
check-ins run on either one unchanged. June keeps her messages and tools in the OpenAI
shape the local model speaks. This module turns them into Anthropic's on the way out
(system prompt, content blocks, ``tool_use`` and ``tool_result``) and back on the way in.

What it follows from the API:

* The official ``anthropic`` SDK, streaming, with adaptive thinking where the model
  has it. Thinking blocks go back unchanged inside a tool round, as the API wants.
* Tools stream their input as it is written (``eager_input_streaming``). Then the API no
  longer checks the input, so each tool input is checked against its schema here before
  it can run, and a turn cut short in the middle of a tool call never runs it.
* A refusal asks the API for a server-side fallback.

The key is held by the SDK client and nowhere else. It is never logged, and it is
removed from every error text before one leaves this module. With Keys on (``server/docs/zones.md``)
this process never has it: the key is a ``HeldKey``, the requests go to Keys on its socket, and Keys
puts the key on them on their way to the API.
"""

from __future__ import annotations

import base64
import io
import json
import logging
import re
from collections.abc import AsyncIterator

import anthropic
import httpx2
from PIL import Image, ImageOps

from .brain import ModelError
from .budgets import PURPOSE, tokens_in
from .voice import Hit, explain
from .zones import HeldKey

log = logging.getLogger("june.claude")

RAW = "_claude_blocks"  # a Claude reply's own content, kept on June's message so thinking survives a tool round
FALLBACK_BETA = "server-side-fallback-2026-07-01"
THINK_ROOM = 8000  # tokens added to max_tokens when the model thinks: thinking spends from the same budget
OFFICIAL_HOST = "api.anthropic.com"

_JSON_TYPES = {
    "string": str,
    "boolean": bool,
    "integer": int,
    "number": (int, float),
    "array": list,
    "object": dict,
    "null": type(None),
}


# --- messages and tools, in both directions ----------------------------------------------


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    return "".join(part.get("text", "") for part in content or [] if isinstance(part, dict) and part.get("type") == "text")


def _image_block(part: dict) -> dict | None:
    """An OpenAI-style ``image_url`` part holding a data address, as a Claude image block."""
    url = (part.get("image_url") or {}).get("url", "")
    match = re.fullmatch(r"data:(image/(?:jpeg|png|gif|webp));base64,([A-Za-z0-9+/=]+)", url)
    if match is None:
        return None
    return {"type": "image", "source": {"type": "base64", "media_type": match.group(1), "data": match.group(2)}}


def _user_blocks(content) -> list[dict]:
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content.strip() else []
    images, texts = [], []
    for part in content or []:
        if not isinstance(part, dict):
            continue
        if part.get("type") == "image_url":
            if block := _image_block(part):
                images.append(block)
        elif part.get("type") == "text" and str(part.get("text", "")).strip():
            texts.append({"type": "text", "text": part["text"]})
    return images + texts  # images before the words about them


def _assistant_blocks(message: dict) -> list[dict]:
    raw = message.get(RAW)
    if raw:
        return raw
    blocks = []
    if _text_of(message.get("content")).strip():
        blocks.append({"type": "text", "text": _text_of(message["content"])})
    for call in message.get("tool_calls") or []:
        function = call.get("function") or {}
        try:
            arguments = json.loads(function.get("arguments") or "{}")
        except ValueError:
            arguments = {}
        blocks.append(
            {
                "type": "tool_use",
                "id": call.get("id", ""),
                "name": function.get("name", ""),
                "input": arguments if isinstance(arguments, dict) else {},
            }
        )
    return blocks


def _push(turns: list[dict], role: str, blocks: list[dict]) -> None:
    """Add a turn. Two in a row from the same side become one, which the API allows."""
    if turns and turns[-1]["role"] == role:
        turns[-1]["content"] = [*turns[-1]["content"], *blocks]
    else:
        turns.append({"role": role, "content": list(blocks)})


def to_claude(messages: list[dict]) -> tuple[str, list[dict]]:
    """June's messages as ``(system prompt, Claude messages)``.

    Tool results from one round share one user turn, and come first in it. A reply with
    nothing in it is left out (the API refuses empty text). A chat can open with June's own
    message (a check-in): the first turn must be the user's, so a short note stands in for it."""
    system: list[str] = []
    turns: list[dict] = []
    for message in messages:
        role = message.get("role")
        if role == "system":
            if text := _text_of(message.get("content")).strip():
                system.append(text)
        elif role == "user":
            if blocks := _user_blocks(message.get("content")):
                _push(turns, "user", blocks)
        elif role == "assistant":
            if blocks := _assistant_blocks(message):
                _push(turns, "assistant", blocks)
        elif role == "tool":
            result = {
                "type": "tool_result",
                "tool_use_id": message.get("tool_call_id", ""),
                "content": _text_of(message.get("content")) or "(no output)",
            }
            if turns and turns[-1]["role"] == "user" and all(b["type"] == "tool_result" for b in turns[-1]["content"]):
                turns[-1]["content"].append(result)
            else:
                turns.append({"role": "user", "content": [result]})
    if turns and turns[0]["role"] != "user":
        turns.insert(0, {"role": "user", "content": [{"type": "text", "text": "(You wrote the next message to them first, on your own.)"}]})
    return "\n\n".join(system), turns


def to_claude_tools(tools: list[dict] | None, eager: bool = False) -> list[dict]:
    """June's OpenAI-style tools as Claude tools. ``eager`` streams each input as it is written."""
    converted = []
    for tool in tools or []:
        function = tool.get("function") or tool
        schema = dict(function.get("parameters") or {})
        schema.setdefault("type", "object")
        schema.setdefault("properties", {})
        entry = {"name": function["name"], "description": function.get("description", ""), "input_schema": schema}
        if eager:
            entry["eager_input_streaming"] = True
        converted.append(entry)
    return converted


def _pointer(root: dict, ref: str):
    """What a local reference (``#/$defs/Name``) points at (a schema: an object or true/false), or None."""
    if ref == "#":
        return root
    if not ref.startswith("#/"):
        return None
    found = root
    for part in ref[2:].split("/"):
        part = part.replace("~1", "/").replace("~0", "~")
        if not isinstance(found, dict) or part not in found:
            return None
        found = found[part]
    return found if isinstance(found, (dict, bool)) else None


def fits(schema, value, root: dict | None = None, depth: int = 0) -> bool:
    """Whether ``value`` fits a tool's JSON schema: the type, the required keys, the enums, the nested parts,
    local ``$ref``s, ``anyOf`` / ``allOf``, ``oneOf`` (exactly one), and the schemas ``true`` and ``false``.

    A small check for the shapes tools use. It is what stands in for the API's own check
    while tool inputs stream, so it is strict: anything it can't be sure of is a no.
    """
    if schema is True:
        return True
    if schema is False or not isinstance(schema, dict):
        return False
    root = schema if root is None else root
    if depth > 24:
        return False  # too deep, or a reference that loops
    if "$ref" in schema:
        target = _pointer(root, str(schema["$ref"]))
        if target is None or not fits(target, value, root, depth + 1):
            return False  # a reference that can't be followed is a no (one to ``false`` is a no too)
    if any(not fits(part, value, root, depth + 1) for part in schema.get("allOf") or []):
        return False
    if schema.get("anyOf") and not any(fits(part, value, root, depth + 1) for part in schema["anyOf"]):
        return False
    if schema.get("oneOf") and sum(fits(part, value, root, depth + 1) for part in schema["oneOf"]) != 1:
        return False
    if "const" in schema and value != schema["const"]:
        return False
    kind = schema.get("type")
    if kind is not None:
        allowed = kind if isinstance(kind, list) else [kind]
        if not any(_is(value, name) for name in allowed):
            return False
    if "enum" in schema and value not in schema["enum"]:
        return False
    if isinstance(value, dict):
        properties = schema.get("properties") or {}
        if any(key not in value for key in schema.get("required") or []):
            return False
        extra = schema.get("additionalProperties")
        if isinstance(extra, (bool, dict)) and any(not fits(extra, item, root, depth + 1) for key, item in value.items() if key not in properties):
            return False
        return all(fits(properties[key], item, root, depth + 1) for key, item in value.items() if key in properties)
    if isinstance(value, list) and isinstance(schema.get("items"), (bool, dict)):
        return all(fits(schema["items"], item, root, depth + 1) for item in value)
    return True


def _is(value, name: str) -> bool:
    expected = _JSON_TYPES.get(name)
    if expected is None:
        return False
    if isinstance(value, bool):  # a JSON true is not a number
        return name == "boolean"
    return isinstance(value, expected)


def replay_blocks(content: list) -> list[dict]:
    """A reply's blocks as the API wants them back in the history.

    Text and tool calls are rebuilt from their parts. Thinking goes back exactly as it came:
    the API checks it. After a fallback (a refusal that another model took over), what the
    declined model thought and asked for before the switch is left out and the switch itself
    stays where it was.
    """
    last_switch = max((i for i, block in enumerate(content) if block.type == "fallback"), default=-1)
    blocks = []
    for i, block in enumerate(content):
        if block.type == "text":
            if block.text.strip():
                blocks.append({"type": "text", "text": block.text})
        elif i < last_switch and block.type in ("thinking", "redacted_thinking", "tool_use"):
            continue
        elif block.type == "tool_use":
            blocks.append({"type": "tool_use", "id": block.id, "name": block.name, "input": block.input})
        elif block.type in ("thinking", "redacted_thinking", "fallback"):
            blocks.append(block.model_dump(by_alias=True, exclude_none=True))
    return blocks


# --- what a model takes ------------------------------------------------------------------


def request_options(model: str, think: bool, effort: str) -> dict:
    """The thinking and effort settings this model takes, so the same call works on each of them.

    The newest Opus and the Fable models always think, so quiet means low effort. Sonnet 5.5 and
    Haiku 5.5 can have thinking turned off. Another model gets neither setting and uses its own."""
    adaptive = {"thinking": {"type": "adaptive"}, "output_config": {"effort": effort}}
    if model.startswith(("claude-opus-5-5", "claude-fable-5", "claude-mythos-5")):
        return adaptive if think else {"thinking": {"type": "adaptive"}, "output_config": {"effort": "low"}}
    if model.startswith("claude-sonnet-5-5"):
        return adaptive if think else {"thinking": {"type": "between_tools"}, "output_config": {"effort": "low"}}
    if model.startswith("claude-haiku-5-5"):
        return adaptive if think else {"thinking": {"type": "disabled"}, "output_config": {"effort": "low"}}
    return {}


class ClaudeBrain:
    """June's brain on Claude. ``where`` is ``"cloud"``: everything sent here leaves home."""

    where = "cloud"

    def __init__(
        self,
        api_key: str,
        model: str,
        *,
        effort: str = "medium",
        think: bool = True,
        base_url: str | None = None,
        timeout: float = 120.0,
        eager_tools: bool | None = None,
        fallbacks: bool | None = None,
    ) -> None:
        self.model = model
        self.effort = effort  # a call or a check-in is "low", a hard task "high"
        self.think = think
        self._key = api_key
        if isinstance(api_key, HeldKey):
            # Keys holds the key: the requests go to Keys on its socket, and it sends them on to the API.
            through = httpx2.AsyncClient(transport=httpx2.AsyncHTTPTransport(uds=str(api_key.socket)), timeout=timeout)
            self._client = anthropic.AsyncAnthropic(api_key=str(api_key), base_url=api_key.base_url, http_client=through, timeout=timeout, max_retries=2)
            official = base_url is None
        else:
            self._client = anthropic.AsyncAnthropic(api_key=api_key, base_url=base_url, timeout=timeout, max_retries=2)
            # A proxy or another server in front of the API may refuse the newer fields: only the
            # official address gets them unless a caller says so.
            official = self._client.base_url.host == OFFICIAL_HOST
        # Counts what chat, tasks and calls use against their daily budgets (budgets.py). The server attaches it only
        # when it runs on Claude; without one nothing is counted or refused.
        self.meter = None
        self.eager_tools = official if eager_tools is None else eager_tools
        self.fallbacks = official if fallbacks is None else fallbacks

    def __repr__(self) -> str:
        return f"ClaudeBrain({self.model})"  # never the key

    def uses_key(self, key: str) -> bool:
        return key == self._key

    # --- the request ---

    def _request(self, messages: list[dict], tools: list[dict] | None, choice: str, max_tokens: int) -> dict:
        system, turns = to_claude(messages)
        options = request_options(self.model, self.think, self.effort)
        room = THINK_ROOM if (options.get("thinking") or {}).get("type") == "adaptive" else 0
        body: dict = {"model": self.model, "max_tokens": max_tokens + room, "messages": turns, **options}
        if system:
            body["system"] = system
        if tools:
            body["tools"] = to_claude_tools(tools, self.eager_tools)
            if choice == "none":
                body["tool_choice"] = {"type": "none"}  # the final words: tools stay defined for the rounds before
            body["cache_control"] = {"type": "ephemeral"}  # a tool loop sends the same start again and again
        if self.fallbacks:
            body["betas"] = [FALLBACK_BETA]
            body["fallbacks"] = "default"
        return body

    def _open(self, body: dict):
        return (self._client.beta if self.fallbacks else self._client).messages.stream(**body)

    # --- the daily budgets (budgets.py) ---

    def _within_budget(self) -> str | None:
        """Refuse the call, with when it resets, when the budget for what this is for (chat, a task, a call) is used up.
        Returns what it is for, to be counted against when the call ends: asked now, because a reply cut off from outside
        can be closed after the turn that started it has already finished."""
        purpose = PURPOSE.get()
        if self.meter is not None:
            self.meter.check(purpose)
        return purpose

    def _count(self, final, purpose: str | None) -> None:
        if self.meter is not None:
            self.meter.spend(purpose, tokens_in(getattr(final, "usage", None)))

    # --- the answer ---

    async def turn(
        self, messages: list[dict], tools: list[dict] | None = None, *, choice: str = "auto", max_tokens: int = 1500
    ) -> AsyncIterator[tuple[str, object]]:
        """One turn, streamed: ``("text", piece)`` as Claude writes, then ``("message", {...})``
        with the whole text and any tool calls."""
        body = self._request(messages, tools, choice, max_tokens)
        purpose = self._within_budget()
        stopped, opened, counted = False, None, False
        try:
            async with self._open(body) as stream:
                opened = stream
                async for event in stream:
                    if event.type == "text" and event.text:
                        yield "text", event.text
                    elif event.type == "message_stop":
                        stopped = True
                final = await stream.get_final_message()
                self._count(final, purpose)
                counted = True
        except (anthropic.AnthropicError, ValueError) as problem:
            raise self._problem(problem) from None
        finally:
            if not counted:  # an interrupted reply (a call the owner talked over) still used what it used so far
                self._count(getattr(opened, "current_message_snapshot", None), purpose)
        if not stopped:
            raise ModelError("Claude's answer was cut off.")  # a tool input that stopped halfway can still look complete
        yield "message", self._assemble(final, tools)

    async def call(
        self, messages: list[dict], tools: list[dict] | None = None, *, choice: str = "auto", max_tokens: int = 1500
    ) -> dict:
        """One turn, not shown as it goes: Claude's message, which may ask for tools."""
        body = self._request(messages, tools, choice, max_tokens)
        purpose = self._within_budget()
        stopped, opened, counted = False, None, False
        try:
            async with self._open(body) as stream:
                opened = stream
                async for event in stream:
                    if event.type == "message_stop":
                        stopped = True
                final = await stream.get_final_message()
                self._count(final, purpose)
                counted = True
        except (anthropic.AnthropicError, ValueError) as problem:
            raise self._problem(problem) from None
        finally:
            if not counted:
                self._count(getattr(opened, "current_message_snapshot", None), purpose)
        if not stopped:
            raise ModelError("Claude's answer was cut off.")
        return self._assemble(final, tools)

    async def stream(self, messages: list[dict], *, max_tokens: int = 1200) -> AsyncIterator[str]:
        """The reply's text as Claude writes it."""
        async for kind, value in self.turn(messages, None, max_tokens=max_tokens):
            if kind == "text":
                yield value

    async def complete(self, messages: list[dict], **options) -> str:
        return "".join([piece async for piece in self.stream(messages, **options)]).strip()

    async def rewrite(self, messages: list[dict], draft: str, hits: list[Hit]) -> str:
        """The same reply, once more, without the bot habits that were found in it."""
        plain = [m for m in messages if m.get("role") != "tool" and not m.get("tool_calls")]
        again = [
            *plain,
            {"role": "assistant", "content": draft},
            {"role": "user", "content": explain(hits) + " Send only the new text, nothing before or after it."},
        ]
        return ((await self.call(again)).get("content") or "").strip() or draft

    # --- the pieces ---

    def _assemble(self, final, tools: list[dict] | None) -> dict:
        """June's message from Claude's. Raises ``ModelError`` for a turn that can't be used."""
        if final.stop_reason == "refusal":
            raise ModelError("Claude declined to answer that.")
        switched = max((i for i, block in enumerate(final.content) if block.type == "fallback"), default=-1)
        uses = [block for i, block in enumerate(final.content) if block.type == "tool_use" and i > switched]
        if uses and final.stop_reason == "max_tokens":
            # A tool input cut short can still parse as a smaller, valid-looking one. Never run it.
            raise ModelError("Claude ran out of room in the middle of a tool call.")
        schemas = {(t.get("function") or t)["name"]: (t.get("function") or t).get("parameters") or {} for t in tools or []}
        calls = []
        for use in uses:
            call = {"id": use.id, "type": "function", "function": {"name": use.name, "arguments": json.dumps(use.input)}}
            if use.name in schemas:
                try:
                    valid = fits(schemas[use.name], use.input)
                except Exception:  # a schema shape it can't read is a no, never a turn that ends without a reply
                    valid = False
                if not valid:
                    call["invalid"] = True  # the caller answers with an error instead of running it
            calls.append(call)
        text = "".join(block.text for block in final.content if block.type == "text")
        message: dict = {"role": "assistant", "content": text, RAW: replay_blocks(final.content)}
        if calls:
            message["tool_calls"] = calls
        return message

    def _clean(self, text: str) -> str:
        return text.replace(self._key, "…") if self._key else text

    def _problem(self, problem: Exception) -> ModelError:
        """A short, plain ``ModelError`` for what went wrong, without the key and without the request."""
        status = getattr(problem, "status_code", None)
        log.warning("Claude: %s%s", type(problem).__name__, f" ({status})" if status else "")
        if isinstance(problem, anthropic.AuthenticationError):
            words = "Claude didn't accept the API key."
        elif isinstance(problem, anthropic.PermissionDeniedError):
            words = f"The API key can't use {self.model}."
        elif isinstance(problem, anthropic.NotFoundError):
            words = f"Claude has no model called {self.model}."
        elif isinstance(problem, anthropic.RateLimitError):
            words = "Claude is busy right now. Try again soon."
        elif isinstance(problem, anthropic.APITimeoutError):
            words = "Claude took too long to answer."
        elif isinstance(problem, anthropic.APIConnectionError):
            words = "Could not reach Claude."
        elif isinstance(problem, anthropic.BadRequestError):
            words = "Claude refused that request: " + " ".join(str(getattr(problem, "message", "")).split())[:160]
        elif isinstance(problem, anthropic.APIStatusError):
            words = "Claude had a problem on its side."
        elif isinstance(problem, ValueError):
            words = "Claude sent something June couldn't read."
        else:
            words = "Claude had a problem."
        return ModelError(self._clean(words))


# --- pictures you picked -----------------------------------------------------------------

MOST_IMAGE_SIDE = 1568  # larger than this, Claude shrinks it anyway


def prepared_image(data: bytes) -> dict:
    """A picked image as a part Claude can read: shrunk, upright, and JPEG or PNG (never HEIC).

    Returns an OpenAI-style ``image_url`` part with a data address, the shape June's messages use;
    ``ClaudeBrain`` turns it into an image block."""
    with Image.open(io.BytesIO(data)) as image:
        keep_png = image.format == "PNG"
        upright = ImageOps.exif_transpose(image)
        upright.thumbnail((MOST_IMAGE_SIDE, MOST_IMAGE_SIDE))
        out = io.BytesIO()
        if keep_png:
            upright.save(out, "PNG", optimize=True)
            kind = "image/png"
        else:
            upright.convert("RGB").save(out, "JPEG", quality=85)
            kind = "image/jpeg"
    return {"type": "image_url", "image_url": {"url": f"data:{kind};base64,{base64.b64encode(out.getvalue()).decode()}"}}
