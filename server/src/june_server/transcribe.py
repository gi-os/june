"""Turning a recording into words, at home.

One small interface, ``Transcriber``, and two back ends:

- ``OpenAITranscriber`` asks an OpenAI-compatible ``/audio/transcriptions`` address that the owner set in
  ``[meetings] transcribe_url`` (LM Studio, llama.cpp's server and whisper.cpp's server all offer one).
- ``FakeTranscriber`` gives back words it was told to, for tests and for the sample server.

There is no cloud back end. Recordings are always on the never-send list (see ``privacy.py``), so an address
outside the owner's own network is refused: the name is looked up (``home_addresses``) and every address must be
a home one, the request (http or https) goes to the addresses that were checked, uses no proxy and follows no redirect. The audio is
sent from the file, a piece at a time, so a long recording is never held in memory.
"""

from __future__ import annotations

import asyncio
import http.client
import ipaddress
import json
import secrets
import socket
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from .config import MeetingSettings
from .models import TranscriptSegment

CHUNK = 1024 * 1024
CALL_LIMIT = 4 * 60 * 60  # seconds: a long recording on a slow box takes a while


class TranscribeError(Exception):
    """Turning the audio into words failed. ``permanent`` is true when trying again can't help (the audio
    isn't readable), false when it might (the box is off, the address isn't set yet)."""

    def __init__(self, message: str, *, permanent: bool = False) -> None:
        super().__init__(message)
        self.permanent = permanent


class Transcriber(Protocol):
    async def transcribe(
        self, audio: Path, content_type: str, on_progress: Callable[[int], None] | None = None
    ) -> list[TranscriptSegment]:
        """The words in ``audio``, in order. ``on_progress`` hears a percentage now and then."""
        ...


# --- only at home -------------------------------------------------------------------------------


# The ranges a home network uses, written as a number and a prefix length: 10/8, 172.16/12, 192.168/16, and 100.64/10
# (the one Tailscale uses), then the private IPv6 range. ``ipaddress``'s own ``is_private`` is wider (it takes in the
# documentation and test ranges, which are no one's home), so it isn't used.
_HOME = [ipaddress.ip_network(((first << 24) | (second << 16), prefix)) for first, second, prefix in ((10, 0, 8), (172, 16, 12), (192, 168, 16), (100, 64, 10))]
_HOME.append(ipaddress.ip_network("fc00::/7"))


def _is_home_ip(text: str) -> bool:
    try:
        address = ipaddress.ip_address(text.split("%")[0])  # an IPv6 address may carry a zone: fe80::1%en0
    except ValueError:
        return False
    if address.version == 6 and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return address.is_loopback or address.is_link_local or any(address in network for network in _HOME if network.version == address.version)


def _checked(url: str) -> list[tuple[int, tuple]]:
    """What ``url``'s host resolves to, as (address family, socket address) pairs with everything a connection needs
    (an IPv6 link-local address carries the network interface it is on), when every one is on the owner's own network
    (this machine, a private or Tailscale address). Empty when any is not, or the name doesn't resolve. The name is
    looked up, so a name that merely ends like a home name (or whose DNS someone else controls) can't send a recording
    anywhere else."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return []
    try:
        found = {(item[0], item[4]) for item in socket.getaddrinfo(parts.hostname, parts.port or (443 if parts.scheme == "https" else 80), type=socket.SOCK_STREAM)}
    except (OSError, UnicodeError, ValueError):
        return []
    if not found or not all(_is_home_ip(sockaddr[0]) for _, sockaddr in found):
        return []
    return sorted(found, key=repr)


def home_addresses(url: str) -> list[str]:
    """The IP addresses ``url`` really points at, if all are home ones (see ``_checked``), else none."""
    return sorted({sockaddr[0] for _, sockaddr in _checked(url)})


def is_home_address(url: str) -> bool:
    return bool(_checked(url))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A recording is sent to the address in the config and nowhere else: an answer that points elsewhere is an error."""

    def redirect_request(self, *args, **kwargs):  # noqa: ANN002
        return None


def _dial(connection, addresses: list[tuple[int, tuple]]) -> socket.socket:
    """A socket to the first of ``addresses`` that answers, by its whole socket address (so an IPv6 link-local address
    keeps its interface). The name is not looked up again."""
    last: OSError | None = None
    for family, sockaddr in addresses:
        sock = None
        try:
            sock = socket.socket(family, socket.SOCK_STREAM)  # a machine with no IPv6 can't make this one: go on to the next
            if connection.timeout is not socket._GLOBAL_DEFAULT_TIMEOUT:
                sock.settimeout(connection.timeout)
            sock.connect(sockaddr)
            return sock
        except OSError as problem:
            if sock is not None:
                sock.close()
            last = problem
    raise last or OSError("no address")


def _opener(addresses: list[tuple[int, tuple]]) -> urllib.request.OpenerDirector:
    """An opener that connects only to ``addresses`` (the ones that were checked), over http or https, keeping the
    name for the Host header and the certificate. No proxy from the environment, and no redirects."""

    class Plain(http.client.HTTPConnection):
        def connect(self) -> None:
            self.sock = _dial(self, addresses)

    class Secure(http.client.HTTPSConnection):
        def connect(self) -> None:
            self.sock = self._context.wrap_socket(_dial(self, addresses), server_hostname=self.host)

    class HTTP(urllib.request.HTTPHandler):
        def http_open(self, req):
            return self.do_open(Plain, req)

    class HTTPS(urllib.request.HTTPSHandler):
        def https_open(self, req):
            return self.do_open(Secure, req, context=self._context)

    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect, HTTP, HTTPS)


# --- the OpenAI-compatible back end ---------------------------------------------------------------


class _Body:
    """A multipart body that reads the audio from its file as the request is sent, and counts what went."""

    def __init__(self, head: bytes, audio: Path, tail: bytes, on_progress: Callable[[int], None] | None) -> None:
        self._head, self._tail = head, tail
        self._file = audio.open("rb")
        self._size = audio.stat().st_size
        self._step = 0  # 0 head, 1 file, 2 tail, 3 done
        self._sent = 0
        self._on_progress = on_progress
        self.length = len(head) + self._size + len(tail)

    def read(self, amount: int = -1) -> bytes:
        if self._step == 0:
            self._step = 1
            return self._head
        if self._step == 1:
            piece = self._file.read(CHUNK if amount is None or amount < 0 else min(amount, CHUNK))
            if piece:
                self._sent += len(piece)
                if self._on_progress and self._size:
                    self._on_progress(min(95, self._sent * 95 // self._size))  # the box keeps working after the last byte
                return piece
            self._step = 2
        if self._step == 2:
            self._step = 3
            return self._tail
        return b""

    def close(self) -> None:
        self._file.close()


class OpenAITranscriber:
    """``POST <base>/audio/transcriptions`` with the audio as a file and ``response_format=verbose_json``."""

    def __init__(self, base_url: str, model: str, *, timeout: float = CALL_LIMIT) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout

    async def transcribe(
        self, audio: Path, content_type: str, on_progress: Callable[[int], None] | None = None
    ) -> list[TranscriptSegment]:
        return await asyncio.to_thread(self._send, audio, content_type, on_progress)

    def _send(self, audio: Path, content_type: str, on_progress: Callable[[int], None] | None) -> list[TranscriptSegment]:
        addresses = _checked(self.base_url)
        if not addresses:
            raise TranscribeError("Recordings stay at home: the transcription address must be on your own network")
        boundary = "june" + secrets.token_hex(16)
        fields = b"".join(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
            for name, value in (("model", self.model), ("response_format", "verbose_json"))
        )
        head = fields + f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="meeting.m4a"\r\nContent-Type: {content_type}\r\n\r\n'.encode()
        body = _Body(head, audio, f"\r\n--{boundary}--\r\n".encode(), on_progress)
        request = urllib.request.Request(
            f"{self.base_url}/audio/transcriptions",
            data=body,  # type: ignore[arg-type]  # a file-like body, with its length below
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}", "Content-Length": str(body.length), "Accept": "application/json"},
            method="POST",
        )
        try:
            with _opener(addresses).open(request, timeout=self.timeout) as response:
                answer = response.read(50_000_000)
        except urllib.error.HTTPError as problem:
            # Whatever the box said (too big, can't read it, busy), the recording is kept for a day: a change in the box's
            # settings or a retry can still fix it, and a recording can't be made again.
            size = " (is the recording more than it accepts?)" if problem.code == 413 else ""
            raise TranscribeError(f"The transcription server said {problem.code}{size}") from None
        except (urllib.error.URLError, OSError, TimeoutError) as problem:
            raise TranscribeError(f"Could not reach the transcription server: {problem}") from None
        finally:
            body.close()
        if on_progress:
            on_progress(100)
        return parse(answer)


def parse(answer: bytes) -> list[TranscriptSegment]:
    """The segments in a ``verbose_json`` answer, or the plain ``text`` as one segment when there are none."""
    try:
        data = json.loads(answer)
        if not isinstance(data, dict):
            raise ValueError("not an object")
        found = data.get("segments")
        segments: list[TranscriptSegment] = []
        for segment in found if isinstance(found, list) else []:
            text = str(segment.get("text", "")).strip()
            if text:
                start = max(0, int(float(segment.get("start", 0))))
                segments.append(
                    TranscriptSegment(at_s=start, until_s=max(start, int(float(segment.get("end", start)) + 0.5)), text=text)
                )
        if segments:
            return segments
        text = str(data.get("text", "")).strip()
        return [TranscriptSegment(at_s=0, until_s=int(float(data.get("duration", 0) or 0)), text=text)] if text else []
    except (ValueError, TypeError, AttributeError) as problem:
        raise TranscribeError(f"The transcription server sent something unreadable: {problem}") from None


def from_settings(settings: MeetingSettings) -> Transcriber | None:
    """The back end the config names, or None when no address is set."""
    if not settings.transcribe_url.strip():
        return None
    return OpenAITranscriber(settings.transcribe_url, settings.transcribe_model)


# --- the fake -------------------------------------------------------------------------------------

SAMPLE_WORDS = [
    TranscriptSegment(at_s=0, until_s=9, who="Speaker 1", text="Thanks for coming. Let's settle the plan for the trip."),
    TranscriptSegment(at_s=9, until_s=21, who="Speaker 2", text="The second weekend of the month works best for me."),
    TranscriptSegment(at_s=21, until_s=33, who="Speaker 1", text="Good. We leave on Friday after work, then."),
    TranscriptSegment(at_s=33, until_s=47, who="Speaker 2", text="I'll book the train tonight. Can you send the photos from last time?"),
    TranscriptSegment(at_s=47, until_s=58, who="Speaker 1", text="Yes, I'll send them tomorrow morning."),
]


@dataclass
class FakeTranscriber:
    """Gives back ``segments`` (or fails with ``error``) and remembers what it was asked. For tests and the sample server."""

    segments: list[TranscriptSegment] | None = None
    error: TranscribeError | None = None
    delay: float = 0.0

    def __post_init__(self) -> None:
        self.calls: list[tuple[Path, str, bytes]] = []  # the file, its type and what it held when asked

    async def transcribe(
        self, audio: Path, content_type: str, on_progress: Callable[[int], None] | None = None
    ) -> list[TranscriptSegment]:
        self.calls.append((audio, content_type, audio.read_bytes()[:64]))
        if on_progress:
            on_progress(50)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        return [segment.model_copy() for segment in (SAMPLE_WORDS if self.segments is None else self.segments)]
