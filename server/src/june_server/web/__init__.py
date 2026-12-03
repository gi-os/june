"""The web client (contract 0.11): a browser on Windows, Linux, Android or a Mac as a device of its own.

- ``webauthn.py``: the passkey checks, on ``cryptography``.
- ``sessions.py``: the sign-in cookie and the challenges.
- ``access.py``: the web client's origin, the cookie, and refusing requests from other sites.
- ``approve.py``: approving a proposal with a passkey.
- ``client.py`` and ``static/``: the client itself, served at ``<base>/web/``.

The routes are in ``routes/web.py``; pairing a browser is ``POST /pair`` with ``client: web``.
"""
