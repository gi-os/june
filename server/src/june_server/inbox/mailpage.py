"""The page where you sign in to a mail account.

``POST /v1/sources/mail/connect`` (from the paired phone) answers with a link to this page, on
the home server, like the pairing page. Three things protect it:

- the link carries a one-time token, in the part after ``#`` so it never reaches a log, good
  for 15 minutes and replaced each time it is used;
- the account is only taken over a private connection: https, this machine, or Tailscale;
- the form's request must carry that token in a header, which another website can't set.

The account is an IMAP account with an app password, over TLS only. June signs in once to
check it, then keeps it in ``<data_dir>/secrets/mail.json`` (mode 600). The password is never
logged and never shown again.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
from urllib.parse import urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse

from .accounts import PRESETS, Account
from .imap import MailError

log = logging.getLogger("june.mail")

_HOST = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$")

_SCRIPT = """
(function () {
  var token = null;
  (location.hash.replace(/^#/, "").split("&")).forEach(function (part) {
    var pair = part.split("=");
    if (pair.length === 2 && pair[0] === "t") token = pair[1];
  });
  history.replaceState(null, "", location.pathname);
  var presets = __PRESETS__;
  var $ = function (id) { return document.getElementById(id); };
  if (!token) { $("missing").hidden = false; return; }
  $("form").hidden = false;
  var provider = $("provider");
  presets.forEach(function (p) {
    var option = document.createElement("option");
    option.value = p.id; option.textContent = p.name; provider.appendChild(option);
  });
  var other = document.createElement("option");
  other.value = "other"; other.textContent = "Other"; provider.appendChild(other);
  function show() {
    var chosen = presets.filter(function (p) { return p.id === provider.value; })[0];
    $("host").value = chosen ? chosen.host : "";
    $("hostrow").hidden = !!chosen;
    $("hint").textContent = chosen ? chosen.hint : "Use an app password if your provider offers them.";
  }
  provider.addEventListener("change", show);
  show();
  $("save").addEventListener("click", function () {
    var status = $("status");
    status.className = "note"; status.textContent = "Signing in\\u2026";
    $("save").disabled = true;
    fetch(location.pathname, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Connect-Token": token },
      body: JSON.stringify({ host: $("host").value.trim(), port: 993, user: $("user").value.trim(), password: $("password").value, label: provider.value === "other" ? "" : provider.options[provider.selectedIndex].textContent })
    }).then(function (r) { return r.json().then(function (b) { return { ok: r.ok, body: b }; }); })
      .then(function (r) {
        $("save").disabled = false;
        if (r.ok) {
          token = r.body.next; $("password").value = ""; $("user").value = "";
          status.className = "note good";
          status.textContent = "Connected. June is reading your mail now. You can add another account, or close this page.";
        } else {
          status.className = "note bad";
          status.textContent = (r.body.error && r.body.error.message) || "Could not connect.";
          if (r.body.error && r.body.error.code === "unauthorized") $("form").hidden = true;
        }
      }).catch(function () {
        $("save").disabled = false; status.className = "note bad"; status.textContent = "Could not reach June.";
      });
  });
})();
"""

_PRESET_HINTS = {
    "gmail": "Use an app password from your Google account. It needs 2-step verification.",
    "icloud": "Use an app-specific password from your Apple account.",
    "fastmail": "Use an app password from Settings, Privacy and Security.",
}


def _page_script() -> str:
    presets = [{"id": key, "name": name, "host": host, "hint": _PRESET_HINTS[key]} for key, (name, host, _) in PRESETS.items()]
    return _SCRIPT.replace("__PRESETS__", json.dumps(presets))


SCRIPT = _page_script()
_SCRIPT_HASH = base64.b64encode(hashlib.sha256(SCRIPT.encode()).digest()).decode()

PAGE = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<meta name="robots" content="noindex">
<title>Connect mail</title>
<style>
  :root {{ color-scheme: light; }}
  body {{ margin: 0; min-height: 100vh; display: flex; align-items: center; justify-content: center;
         background: #F5EFE6; color: #2A2420; font: 17px/1.45 -apple-system, system-ui, sans-serif; }}
  main {{ width: min(420px, 100% - 32px); padding: 28px 24px; background: #FFFCF7;
         border: 1px solid #E8DFD3; border-radius: 22px; box-shadow: 0 10px 26px rgba(20, 20, 30, .14); }}
  h1 {{ margin: 0 0 6px; font: 400 34px/1.1 "New York", ui-serif, Georgia, serif; }}
  p {{ margin: 0 0 16px; color: #645A51; font-size: 15px; }}
  label {{ display: block; margin: 0 0 6px; color: #645A51; font-size: 13px; font-weight: 600; }}
  input, select {{ box-sizing: border-box; width: 100%; margin: 0 0 16px; padding: 12px; font: inherit; color: inherit;
                  background: #fff; border: 1px solid #D9CFC1; border-radius: 12px; }}
  button {{ width: 100%; padding: 14px; border: 0; border-radius: 14px; background: #B8613F; color: #fff;
           font: inherit; font-weight: 600; }}
  button:disabled {{ opacity: .6; }}
  .note {{ margin: 14px 0 0; min-height: 1.4em; }}
  .good {{ color: #3E6B4A; }} .bad {{ color: #A33A2A; }}
</style>
</head>
<body>
<main>
  <h1>Connect mail</h1>
  <p>June reads your mail to know who is waiting on you and what is coming up. She can save a draft in your Drafts folder and delete her own drafts, and nothing else in your mailbox. Your app password has to allow that.</p>
  <div id="form" hidden>
    <label for="provider">Provider</label>
    <select id="provider"></select>
    <div id="hostrow"><label for="host">Server</label><input id="host" autocomplete="off" autocapitalize="off" spellcheck="false"></div>
    <label for="user">Username</label>
    <input id="user" autocomplete="off" autocapitalize="off" spellcheck="false">
    <label for="password">App password</label>
    <input id="password" type="password" autocomplete="off">
    <p id="hint"></p>
    <button id="save" type="button">Connect</button>
    <p class="note" id="status" role="status"></p>
  </div>
  <p id="missing" hidden>This link has no sign-in code. Open mail again from June.</p>
  <noscript><p>Turn on JavaScript to connect mail.</p></noscript>
</main>
<script>{SCRIPT}</script>
</body>
</html>
"""

HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; "
        f"script-src 'sha256-{_SCRIPT_HASH}'; connect-src 'self'; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
}


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status, headers={"Cache-Control": "no-store"})


def make_router(inbox) -> APIRouter:
    router = APIRouter()

    @router.get("/connect/mail", include_in_schema=False, response_class=HTMLResponse)
    def page() -> HTMLResponse:
        """The page. No auth: it holds nothing, and the token stays in the browser."""
        return HTMLResponse(PAGE, headers=HEADERS)

    @router.post("/connect/mail", include_in_schema=False)
    async def sign_in(request: Request) -> JSONResponse:
        from ..routes.proposals import came_privately  # late: that module imports the whole app

        token = request.headers.get("x-connect-token", "")
        if not inbox.links.valid(token):
            return _error(401, "unauthorized", "This link has run out. Open mail again from June.")
        origin = request.headers.get("origin")
        if origin and urlsplit(origin).netloc != request.url.netloc:
            return _error(403, "forbidden", "That request came from another site.")
        if not came_privately(request):
            return _error(403, "forbidden", "Sign in over Tailscale or https, so the password stays private.")
        size = request.headers.get("content-length", "")
        if size.isdigit() and int(size) > 4096:
            return _error(413, "invalid_request", "That is too much to send.")
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return _error(422, "invalid_request", "Fill in the form.")
        host, user, password = str(body.get("host", "")).strip().lower(), str(body.get("user", "")).strip(), body.get("password")
        label = str(body.get("label", "")).strip()[:30]
        if not isinstance(password, str) or not host or not user or not password:
            return _error(422, "invalid_request", "Fill in the server, username and app password.")
        if not _HOST.match(host) or len(user) > 254 or len(password) > 256:
            return _error(422, "invalid_request", "That server name doesn't look right.")
        if label not in {name for name, _, _ in PRESETS.values()}:
            label = ""
        try:
            port = int(body.get("port", 993))
        except (TypeError, ValueError):
            port = 0
        if not 1 <= port <= 65535:
            return _error(422, "invalid_request", "That port doesn't look right.")
        account = Account(host=host, port=port, user=user, password=password, label=label)
        try:
            fresh = await inbox.check_and_add(account, token)
        except MailError as problem:
            if problem.kind == "link":  # the link was taken back while the account was being checked
                return _error(401, "unauthorized", str(problem))
            inbox.links.failed(token)
            log.info("Mail sign-in did not work (%s)", problem.kind)  # never the account or the password
            return _error(422, "invalid_request", str(problem))
        return JSONResponse({"ok": True, "next": fresh}, headers={"Cache-Control": "no-store"})

    return router
