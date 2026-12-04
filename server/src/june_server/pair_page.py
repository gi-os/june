"""The pairing link (contract 0.3.2).

The server prints a link next to its pairing code. Opened on the iPhone, the
link pairs June without typing the address or the code:

- With ``[server] public_url`` (the https address the phone uses, for example
  behind ``tailscale serve``): ``<public_url>/pair#code=<code>``. That is a
  small page served here; it shows the code and opens the app.
- Without it, when the server listens on a specific address beyond loopback:
  ``june://pair?server=<http://host:port>&code=<code>``, which opens the app
  directly.

The code sits after ``#``, so a browser never sends it to the server and it
never reaches a log. The page reads it in the browser.
"""

from __future__ import annotations

import base64
import hashlib
import ipaddress
from urllib.parse import quote, urlsplit

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

LOOPBACK = {"127.0.0.1", "localhost", "::1"}
WILDCARD = {"", "0.0.0.0", "::"}

# What `june setup` and `june doctor` say when a phone can only reach June over plain http: the server refuses a
# pairing and an approval that come that way (routes/pairing.py and routes/proposals.py).
PLAIN_HTTP_NOTE = "Your phone can't pair or approve here, only this machine can use June. Use Tailscale or https."


def private_address(name: str) -> bool:
    """Whether a request from this address counts as private to the server: this machine or Tailscale."""
    from .routes.proposals import TAILSCALE  # late: that module imports the whole app

    try:
        address = ipaddress.ip_address(name)
    except ValueError:
        return False
    return address.is_loopback or any(address in network for network in TAILSCALE)


def plain_http_only(public_url: str, host: str, container: bool = False, home_ready: bool = False) -> bool:
    """Whether a phone reaches June only over plain http, from a network that is not Tailscale.

    The server refuses a pairing and an approval that come that way: they must come over https, from this machine or
    over Tailscale (``came_privately`` in routes/proposals.py). A phone paired before can still read.

    The phone uses ``public_url`` when there is one, else the home network at ``host``. In a container the
    config's host says nothing, because compose publishes the port.

    ``home_ready`` is home Wi-Fi with the server's own key in place (``home_tls.ready``): the phone pairs over https with
    that key pinned, so this is not plain http. It is the one place `june setup`, `june pair` and `june doctor` ask."""
    if home_ready and not public_url and not container:
        return False
    if public_url:
        address = urlsplit(public_url)
        name = address.hostname or ""
        # A name under ts.net is a machine on the tailnet: the phone arrives from a Tailscale address.
        return address.scheme == "http" and not (private_address(name) or name.endswith(".ts.net"))
    if container or host in WILDCARD:
        return True
    return host not in LOOPBACK and not private_address(host)


def base_address(public_url: str) -> str:
    """``public_url`` the way the app stores a server: no trailing slash, no ``/v1``."""
    base = public_url.strip().rstrip("/")
    if base.endswith("/v1"):
        base = base[: -len("/v1")].rstrip("/")
    return base


def pairing_link(code: str, public_url: str = "", host: str = "", port: int = 8787, home=None) -> str | None:
    """The link to print for ``code``, or None when there is no address a phone could use. ``home`` is the server's own
    key (``home_tls.HomeKey``) when it serves https on home Wi-Fi: the link is then the app link, with the neutral name
    and ``pin``, and never the web link (that listener serves no browser)."""
    if home is not None and not public_url:
        server = quote(home.base(port), safe="")
        return f"june://pair?server={server}&code={quote(code, safe='')}&pin={home.pin}"
    if public_url:
        return f"{base_address(public_url)}/pair#code={quote(code, safe='')}"
    if host in LOOPBACK or host in WILDCARD:
        return None
    name = f"[{host}]" if ":" in host else host
    server = quote(f"http://{name}:{port}", safe="")
    return f"june://pair?server={server}&code={quote(code, safe='')}"


_SCRIPT = """
(function () {
  var path = location.pathname.replace(/\\/pair\\/?$/, "");
  var base = location.origin + path;
  document.getElementById("server").textContent = location.host + path;
  var hash = location.hash.replace(/^#/, ""), code = null;
  hash.split("&").forEach(function (part) {
    var pair = part.split("=");
    if (pair.length === 2 && pair[0] === "code") {
      try { code = decodeURIComponent(pair[1]); } catch (e) { code = null; }
    }
  });
  if (code === null && hash && hash.indexOf("=") < 0) code = hash;
  if (!code || !/^[A-Za-z0-9-]{1,64}$/.test(code)) {
    document.getElementById("missing").hidden = false;
    return;
  }
  document.getElementById("code").textContent = code;
  document.getElementById("open").href =
    "june://pair?server=" + encodeURIComponent(base) + "&code=" + encodeURIComponent(code);
  document.getElementById("web").href = base + "/web/#code=" + encodeURIComponent(code);
  document.getElementById("found").hidden = false;
})();
"""

_SCRIPT_HASH = base64.b64encode(hashlib.sha256(_SCRIPT.encode()).digest()).decode()

PAGE = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>Pair June</title>
<style>
  :root {{ color-scheme: light; }}
  body {{ margin: 0; min-height: 100vh; display: flex; align-items: center; justify-content: center;
         background: #F5EFE6; color: #2A2420; font: 17px/1.45 -apple-system, system-ui, sans-serif; }}
  main {{ width: min(420px, 100% - 32px); padding: 28px 24px; background: #FFFCF7;
         border: 1px solid #E8DFD3; border-radius: 22px; box-shadow: 0 10px 26px rgba(20, 20, 30, .14); }}
  h1 {{ margin: 0 0 4px; font: 400 34px/1.1 "New York", ui-serif, Georgia, serif; }}
  .server {{ margin: 0 0 22px; color: #645A51; font-size: 15px; overflow-wrap: anywhere; }}
  .label {{ margin: 0; color: #645A51; font-size: 13px; font-weight: 600; text-transform: uppercase; letter-spacing: .04em; }}
  .code {{ margin: 2px 0 22px; font: 600 40px/1.1 ui-monospace, SFMono-Regular, Menlo, monospace; letter-spacing: .08em; }}
  a.button {{ display: block; padding: 14px; border-radius: 14px; background: #B8613F; color: #fff;
             text-align: center; text-decoration: none; font-weight: 600; }}
  a.button.second {{ margin-top: 10px; background: transparent; color: #B8613F; border: 1px solid #E8DFD3; }}
  .note {{ margin: 16px 0 0; color: #645A51; font-size: 15px; }}
</style>
</head>
<body>
<main>
  <h1>Pair June</h1>
  <p class="server" id="server"></p>
  <div id="found" hidden>
    <p class="label">Code</p>
    <p class="code" id="code"></p>
    <a class="button" id="open" href="#">Open in June</a>
    <a class="button second" id="web" href="#">Use June in this browser</a>
    <p class="note">Or open June, go to Settings, and paste this page's address into the server field.</p>
  </div>
  <p id="missing" hidden>This link has no pairing code. Open the link the server printed.</p>
  <noscript><p>Turn on JavaScript to see the code.</p></noscript>
</main>
<script>{_SCRIPT}</script>
</body>
</html>
"""

HEADERS = {
    # The page never changes, but a copy of it should never be kept either.
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; "
        f"script-src 'sha256-{_SCRIPT_HASH}'; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
}

router = APIRouter()


@router.get("/pair", include_in_schema=False, response_class=HTMLResponse)
def pair_page() -> HTMLResponse:
    """The page a pairing link opens. No auth: it holds nothing, and the code stays in the browser."""
    return HTMLResponse(PAGE, headers=HEADERS)
