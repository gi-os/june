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


# Documented in 0.9, and served by another pull request that is open (Apps and the connector list). Take each one
# out of this list when its pull request lands, so the test holds the whole contract again.
ARRIVING_IN_OTHER_PULL_REQUESTS = {
    ("GET", "/apps"),
    ("GET", "/apps/{}"),
    ("POST", "/apps/{}/refresh"),
    ("POST", "/apps/{}/actions/{}"),
    ("DELETE", "/apps/{}"),
    ("GET", "/setup/connectors"),
}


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


def test_every_documented_endpoint_is_served(anon):
    documented = contract.documented_endpoints()
    assert len(documented) >= 48, "could not read the endpoint tables in docs/api.md"
    assert documented - served(anon.app) - ARRIVING_IN_OTHER_PULL_REQUESTS == set()


# Served for contract 0.11 (PR 139), which is not merged yet. Take each one out when docs/api.md has it.
AHEAD_OF_THE_DOC = {
    ("POST", "/meetings"),
    ("GET", "/meetings/{}/transcript"),
    ("POST", "/meetings/{}/uploads"),
    ("GET", "/meetings/{}/uploads/{}"),
    ("PUT", "/meetings/{}/uploads/{}/parts/{}"),
    ("POST", "/meetings/{}/uploads/{}/done"),
    ("DELETE", "/meetings/{}/uploads/{}"),
    ("POST", "/meetings/{}/recording/retry"),
}


def test_nothing_undocumented_is_served(anon):
    assert served(anon.app) - contract.documented_endpoints() - contract.AHEAD_OF_DOC - AHEAD_OF_THE_DOC == set()


def test_the_documented_sockets_are_the_call_and_the_browser():
    assert contract.documented_sockets() == {"/call", "/browser/live"}
