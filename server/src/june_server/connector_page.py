"""Where a notes service sends you back after you sign in to it from Setup."""

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

router = APIRouter()

PAGE = """<!doctype html><meta name="viewport" content="width=device-width"><title>June</title>
<body style="font: 17px -apple-system, sans-serif; margin: 3em 1.5em"><p>{}</p></body>"""
HEADERS = {"Cache-Control": "no-store", "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'"}


@router.get("/connectors/callback", include_in_schema=False, response_class=HTMLResponse)
def callback(request: Request, code: str = "", state: str | None = None) -> HTMLResponse:
    """No auth: the code is useless without the sign-in the server started."""
    services = request.app.state.june.services
    if code and services.finish_sign_in(code, state):
        return HTMLResponse(PAGE.format("Signed in. Go back to June."), headers=HEADERS)
    return HTMLResponse(PAGE.format("This sign-in has expired. Start again from Setup in June."), status_code=400, headers=HEADERS)
