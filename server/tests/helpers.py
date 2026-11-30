"""Small assertions the tests share."""

import contract


def ok(response, spec):
    """Assert a 200 JSON response that matches ``spec``; return the body."""
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/json")
    body = response.json()
    contract.check(body, spec)
    return body


def fails(response, status: int, code: str):
    """Assert an error response in the contract's error shape."""
    assert response.status_code == status, response.text
    body = response.json()
    contract.check(body, contract.ERROR)
    assert body["error"]["code"] == code
    return body


def empty(response):
    """Assert a 204 with no body."""
    assert response.status_code == 204, response.text
    assert response.content == b""
