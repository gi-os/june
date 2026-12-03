"""Where a service sends you back after you sign in to it from Setup (a notes service, or a connector)."""

import logging
import re

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse

router = APIRouter()


class HideSignInCodes(logging.Filter):
    """The address a service sends you back to holds the sign-in code and state. They don't go in the access log.

    With the log redaction installed, the address is already in the message when the filter sees the
    line (``redact.install_log_redaction`` folds the arguments in); without it, it is one of the arguments.
    """

    _SECRET = re.compile(r"(?<=[?&])(code|state|error_description)=[^&\s\"]*")

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = self._hide(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(self._hide(arg) if isinstance(arg, str) else arg for arg in record.args)
        return True

    def _hide(self, text: str) -> str:
        return self._SECRET.sub(r"\1=…", text) if "/connectors/callback" in text else text


def hide_codes_in_logs() -> None:
    log = logging.getLogger("uvicorn.access")
    if not any(isinstance(known, HideSignInCodes) for known in log.filters):
        log.addFilter(HideSignInCodes())

PAGE = """<!doctype html><meta name="viewport" content="width=device-width"><title>June</title>
<body style="font: 17px -apple-system, sans-serif; margin: 3em 1.5em"><p>{}</p></body>"""
HEADERS = {"Cache-Control": "no-store", "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'"}


@router.get("/connectors/callback", include_in_schema=False, response_class=HTMLResponse)
def callback(
    request: Request,
    code: str = Query("", max_length=4096),
    state: str | None = Query(None, max_length=512),
    error: str = Query("", max_length=200),
) -> HTMLResponse:
    """No auth: the code is useless without the sign-in the server started (its ``state`` has to match)."""
    june = request.app.state.june
    if error:  # the service's page said no, or you did
        june.connectors.abandon(state)
        return HTMLResponse(PAGE.format("The sign-in was cancelled. You can start it again from June."), status_code=400, headers=HEADERS)
    if code and (june.services.finish_sign_in(code, state) or june.connectors.finish_sign_in(code, state)):
        return HTMLResponse(PAGE.format("Signed in. Go back to June."), headers=HEADERS)
    return HTMLResponse(PAGE.format("This sign-in has expired. Start again from Setup in June."), status_code=400, headers=HEADERS)
