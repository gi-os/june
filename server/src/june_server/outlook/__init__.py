"""A work Microsoft 365 account (Outlook mail, calendar and contacts), read only. The design is issue 391.

``microsoft`` is Microsoft's sign-in, ``vault`` where the tokens are kept, ``service`` the ``con_outlook`` connector.
``mail`` reads its mail (part 2), kept apart and never learned from. Calendar and contacts come later.
"""

from .service import ID, Outlook, SignedOut, Unavailable

__all__ = ["ID", "Outlook", "SignedOut", "Unavailable"]
