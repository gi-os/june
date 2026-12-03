"""A work Microsoft 365 account (Outlook mail, calendar and contacts), read only. The design is issue 391.

``microsoft`` is Microsoft's sign-in, ``vault`` where the tokens are kept, ``service`` the ``con_outlook`` connector.
Reading comes in later pieces.
"""

from .service import ID, Outlook, SignedOut, Unavailable

__all__ = ["ID", "Outlook", "SignedOut", "Unavailable"]
