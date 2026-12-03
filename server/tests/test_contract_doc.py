"""The server against docs/api.md itself: version and list of endpoints."""

import contract
from june_server import CONTRACT_VERSION


def served(app) -> set[tuple[str, str]]:
    return {
        (method.upper(), contract.normal_path(path.removeprefix("/v1")))
        for path, operations in app.openapi()["paths"].items()
        if path.startswith("/v1/")
        for method in operations
    }


def test_server_and_tests_follow_the_documented_version():
    # If this fails, docs/api.md moved on: update the server, then
    # tests/contract.py, then the two version constants.
    assert contract.documented_version() == contract.VERSION
    assert CONTRACT_VERSION == contract.VERSION


# Documented in 0.9, and served by another pull request that is open. Take each one out of this list when its pull
# request lands, so the test holds the whole contract again. Empty now: Apps and the connector list are both served.
ARRIVING_IN_OTHER_PULL_REQUESTS: set[tuple[str, str]] = set()


# Documented in 0.10 (PR 124), and not in the schema yet. Take each one out when its route is in the schema.
ARRIVING_IN_OTHER_PULL_REQUESTS |= {
    # Grants (PR 150): served, and left out of the schema until this text is on main. Drop include_in_schema=False.
    ("GET", "/grants"),
    ("DELETE", "/grants/{}"),
    # Autonomy settings (PR 189).
    ("GET", "/settings/autonomy"),
    ("PATCH", "/settings/autonomy"),
    # The gate's own routes: pause, resume and the log (no pull request yet).
    ("GET", "/gate"),
    ("POST", "/gate/pause"),
    ("POST", "/gate/resume"),
    ("GET", "/gate/audit"),
    # Outside apps over MCP: narrowing what one may do (no pull request yet).
    ("PATCH", "/devices/{}"),
    # Private notifications: the app fetches the words (no pull request yet).
    ("GET", "/notifications/{}"),
}


# Documented in 0.11 (PR 139), and not in the schema yet. Take each one out when its route is in the schema.
ARRIVING_IN_OTHER_PULL_REQUESTS |= {
    # Connectors: accounts, read only and sign-in (PR 241).
    ("POST", "/sources/{}/accounts"),
    ("PATCH", "/sources/{}/accounts/{}"),
    ("DELETE", "/sources/{}/accounts/{}"),
    ("PATCH", "/sources/{}"),
    ("POST", "/oauth/callback"),
    # Threads, queue and steer (PR 166).
    ("GET", "/chat/threads"),
    ("POST", "/chat/threads"),
    ("PATCH", "/chat/threads/{}"),
    ("GET", "/chat/queue"),
    ("DELETE", "/chat/queue/{}"),
    ("GET", "/chat/messages/{}/reply"),
    ("POST", "/chat/steer"),
    ("POST", "/tasks/{}/steer"),
    # Profile and instructions (PR 183): served, and left out of the schema until this text is on main.
    # Drop include_in_schema=False.
    ("GET", "/settings/pinned"),
    ("PATCH", "/settings/pinned"),
    # Web client (PR 187): served, and left out of the schema until this text is on main. Drop include_in_schema=False.
    ("POST", "/web/passkey/options"),
    ("POST", "/web/passkey"),
    ("POST", "/web/session/options"),
    ("POST", "/web/session"),
    ("DELETE", "/web/session"),
    # Stopping a Desk task (no pull request yet).
    ("POST", "/tasks/{}/stop"),
    # Connectors: accounts, read only and sign-in (no pull request yet).
    ("PATCH", "/sources/{}"),
    ("POST", "/sources/{}/accounts"),
    ("PATCH", "/sources/{}/accounts/{}"),
    ("DELETE", "/sources/{}/accounts/{}"),
    ("POST", "/oauth/callback"),
    # Drafts folder (PR 212).
    ("POST", "/drafts/{}/save"),
    # App packages: the catalog and installing (PR 214).
    ("GET", "/apps/catalog"),
    ("POST", "/apps/install"),
    # App packages: settings and accounts (PR 199).
    ("PATCH", "/apps/{}"),
    ("POST", "/apps/{}/accounts"),
    ("PATCH", "/apps/{}/accounts/{}"),
    ("DELETE", "/apps/{}/accounts/{}"),
    ("PUT", "/apps/{}/accounts/{}/key"),
    # App packages: notes and links (PR 223).
    ("GET", "/apps/{}/notes"),
    ("GET", "/apps/{}/links"),
    ("POST", "/apps/{}/links"),
    ("DELETE", "/apps/{}/links/{}"),
    # A package proposal's files (no pull request yet).
    ("GET", "/proposals/{}/files"),
    ("GET", "/proposals/{}/files/{}"),
    # Jobs (PR 209).
    ("GET", "/jobs"),
    ("GET", "/jobs/{}"),
    ("PATCH", "/jobs/{}"),
    ("DELETE", "/jobs/{}"),
    ("POST", "/jobs/{}/run"),
    ("GET", "/jobs/{}/runs"),
    # Siri, widgets and Live Activities (no pull request yet).
    ("GET", "/glance"),
    ("PUT", "/live/{}"),
    ("DELETE", "/live/{}"),
}


def test_every_documented_endpoint_is_served(anon):
    documented = contract.documented_endpoints()
    assert len(documented) >= 48, "could not read the endpoint tables in docs/api.md"
    assert documented - served(anon.app) - ARRIVING_IN_OTHER_PULL_REQUESTS == set()


def test_nothing_undocumented_is_served(anon):
    assert served(anon.app) - contract.documented_endpoints() - contract.AHEAD_OF_DOC == set()


def test_the_documented_sockets_are_the_call_and_the_browser():
    assert contract.documented_sockets() == {"/call", "/browser/live"}
