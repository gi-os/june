"""The mail redactor lives in ``june_server/redact_text.py``, which the Messages reader and the meeting notes use too: one set of rules.
These are its names, where the inbox has always imported them from."""

from ..redact_text import CODE, LINK, PASSWORD, redact, redact_all

__all__ = ["CODE", "LINK", "PASSWORD", "redact", "redact_all"]
