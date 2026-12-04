"""Issue 447: every HTTP request writes a "Logging error" traceback to the server log.

The log redaction sets `record.args = None` on every record, and uvicorn's access formatter unpacks `record.args`, so each
access line fails to format: about 8.5 KB of traceback a request. Nothing leaks (the message is redacted); it is noise and
size, and it hides the real errors. One plain access line per request, or none, and no traceback. Fixed in #498; this test
failed on the code before it.
"""

from __future__ import annotations


def test_a_request_leaves_no_traceback_in_the_server_log(make_server):
    server = make_server()
    phone = server.pair("iPhone")
    for _ in range(3):
        assert phone.get("/status").status_code == 200
    log = server.log()
    assert "Logging error" not in log and "Traceback" not in log, log[-1500:]
    assert len(log) < 20_000  # a few requests are a few lines, not a megabyte
