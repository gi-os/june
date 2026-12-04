"""A service June can sign in to, for end-to-end tests: "Acme", invented, with its own OAuth sign-in and MCP server.

It is the repository's own stand-in (``fake_oauth_mcp``: discovery, dynamic client registration, PKCE, a bearer-checked
``/mcp``, and a record of every call made), started on a free port in this process. The server is told about it with
``entry(acme)``, laid into its config as ``connectors.add``. ``sign_in`` does the phone's part of connecting: open the
service's page, follow where it sends the browser, and approve the ``mcp.connect`` card (a new connector needs the
owner's signed OK).
"""

from __future__ import annotations

from fake_oauth_mcp import INJECTION, Running, query_of  # noqa: F401  (re-exported)

from .client import Device, until

ID = "con_acme"


def entry(acme: Running, **more) -> dict:
    """The ``[[connectors.add]]`` table that makes the server know Acme."""
    return {"id": ID, "name": "Acme", "does": "Read and add pages", "url": acme.url, "domains": ["acme.example"], "words": ["Acme"], **more}


def source(device: Device, source_id: str = ID) -> dict:
    found = next((s for s in device.get("/setup/connectors").json() if s["id"] == source_id), None)
    assert found is not None, f"the server does not know {source_id}"
    return found


def sign_in(device: Device, acme: Running, *, allow_changes: bool = False, approve: bool = True) -> dict:
    """Connect Acme from ``device``. Returns the connector's source once it is on (or waiting for the OK, if ``approve`` is False)."""
    answer = device.post(f"/sources/{ID}/connect", {"allow_changes": allow_changes})
    assert answer.status_code == 200, answer.text
    back = acme.page(answer.json()["url"])  # the service signs the owner in and sends the browser back to the server
    callback = device.get("/connectors/callback", root=True, params=query_of(back))
    assert callback.status_code == 200, callback.text
    until(lambda: source(device)["status"] == "on" or source(device).get("detail") == "Waiting for your OK", what="the sign-in to finish")
    if approve and source(device)["status"] != "on":
        card = until(
            lambda: next((p for p in device.waiting() if p["title"].startswith("Connect ")), None), what="the card that asks to connect"
        )
        assert device.approve(card["id"]).status_code == 200
        until(lambda: source(device)["status"] == "on", what="the connector to turn on")
    return source(device)
