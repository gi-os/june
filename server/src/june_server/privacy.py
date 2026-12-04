"""Privacy settings, and the choice between the local model and a cloud one.

The rule the rest follows: nothing leaves home unless you allowed it. With
``agent: "auto"`` the server answers locally unless a message needs something
only a cloud agent can do, and even then only if your settings allow it, or
you say yes when asked. What you marked never-send always stays home.

The "does this need the cloud" test here is a stand-in (a few words in the
message). The real one comes with the real models.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import clock
from .connector_catalog import CONNECTOR_ID
from .errors import ApiError, not_found
from .models import Privacy, PrivacyPatch, Remembered, Space
from .saving import NotSaved, Saver

# What you can forbid from ever leaving home: the source ids, and money. A connector's id (con_notion) can go
# in there too: ``PrivacyStore.categories`` adds the ones this server knows.
CATEGORIES = ("mail", "calendar", "contacts", "photos", "health", "location", "reminders", "messages", "notes", "meetings", "money")
# What a new setup keeps home. Mail joined the list in 0.11: a server that had saved privacy settings, or was set up
# before it (it already has paired devices), keeps what it had (``LEGACY_NEVER_SEND``), and only a new setup gets this.
# Meetings joined it later (issue 763), and a server set up before that gets them too, with a card that says so
# (``PrivacyStore._keep_meetings_home``).
DEFAULT_NEVER_SEND = ["mail", "messages", "meetings", "health", "money", "location"]
LEGACY_NEVER_SEND = ["messages", "health", "money", "location"]
# The one-time card about meetings: "due" until it is on Today, "shown" from then until it is answered, "answered" after.
# "none" on a new setup, which starts with meetings in the list. A file saved before has no such key.
MEETINGS_CARD = ("none", "due", "shown", "answered")
CLOUD_AGENT = "claude"
# A category in the owner's words (a connector's or an app's id is named by the server: ``PrivacyStore.label_of``).
CATEGORY_WORDS = {
    "mail": "Mail", "calendar": "Calendar", "contacts": "Contacts", "photos": "Photos", "health": "Health",
    "location": "Location", "reminders": "Reminders", "messages": "Messages", "notes": "Notes",
    "meetings": "Meeting notes and transcripts", "money": "Money",
}
# What taking a category out of never_send lets happen, where "no longer kept at home" would say less: the key signs
# these words, so an approval to send meetings names their transcripts (issue 763).
LET_OUT_WORDS = {"meetings": "may be sent to Claude"}

log = logging.getLogger("june.privacy")

# What a message must mention for it to be about a space (its content stays home when the space does).
_SPACE_WORDS = {"work": re.compile(r"\b(work|meeting|meetings|colleague|colleagues|office)\b", re.IGNORECASE)}

# Stand-in tests. A message "needs the cloud" when it asks for the web.
_NEEDS_WEB = re.compile(r"\b(search|look up|latest|news|online|the web)\b|https?://", re.IGNORECASE)
_TOUCHES = {
    "money": re.compile(r"\b(money|bank|balance|account|spend|spent|pay|paid)\b", re.IGNORECASE),
    "health": re.compile(r"\b(health|sleep|heart|workout|weight)\b", re.IGNORECASE),
    "messages": re.compile(r"\b(message|messages|texted)\b", re.IGNORECASE),
    "location": re.compile(r"\b(where am i|location|where i was)\b", re.IGNORECASE),
    "mail": re.compile(r"\b(mail|email|inbox)\b", re.IGNORECASE),
    "photos": re.compile(r"\b(photo|photos|picture)\b", re.IGNORECASE),
    "calendar": re.compile(r"\b(calendar|meeting|appointment)\b", re.IGNORECASE),
    "contacts": re.compile(r"\b(contact|contacts|phone number)\b", re.IGNORECASE),
    "reminders": re.compile(r"\b(reminder|reminders)\b", re.IGNORECASE),
    "notes": re.compile(r"\b(my notes)\b", re.IGNORECASE),
    # What a meeting holds, not the word itself: "Team meeting at 3" is a calendar event and follows ``calendar``.
    "meetings": re.compile(r"\b(meeting notes|notes from (?:the|my|our|that) meeting|transcripts?|recordings?)\b", re.IGNORECASE),
}


def _is_connector(category) -> bool:
    return isinstance(category, str) and bool(CONNECTOR_ID.fullmatch(category))


@dataclass
class Route:
    where: str  # "local", "cloud", or "ask" (cloud, if you say yes)
    reason: str = ""
    shares: list[str] = field(default_factory=list)


class PrivacyStore:
    def __init__(
        self,
        consent_seconds: float,
        on_claude: bool = False,
        path: Path | None = None,
        spaces_file: Path | None = None,
        connector_ids: tuple[str, ...] = (),
        set_up_before: bool = False,
    ) -> None:
        """``set_up_before``: the server was already in use before mail joined the default never-send list, so with no
        saved settings it starts from the older default. The choice is saved at once, so it stays what it was."""
        # A server that runs on Claude has no model at home: the cloud is always allowed, and
        # never_send is what keeps things home. There is nothing to ask and nowhere else to go.
        self.on_claude = on_claude
        self.connector_ids = tuple(connector_ids)  # the connectors this server knows: more than the fixed list can go in never_send
        self.connector_named: Callable[[str], list[str]] = lambda text: []  # the connector ids a message names
        self.label_of: Callable[[str], str] = lambda category: CATEGORY_WORDS.get(category, category)  # a category in the owner's words
        self.settings = Privacy(cloud="allowed" if on_claude else "ask", never_send=list(DEFAULT_NEVER_SEND), remembered=[])
        self.consent_seconds = consent_seconds
        self._spaces_file = spaces_file  # the spaces' rules, kept across restarts
        self.on_change: Callable[[], None] = lambda: None
        self._asked: dict[str, tuple[asyncio.Future, list[str]]] = {}
        self._path = path  # where the settings are kept, so a restart doesn't reset them
        self.meetings_card = "none"
        self._saved_before_meetings = False  # the file was saved before meetings joined the list
        # What an update put in never_send and you haven't taken out since: it kept more at home without you asking, so
        # it doesn't count as your settings getting stricter for what was set up before (``State._tightened``).
        self.added_by_update: frozenset[str] = frozenset()
        # What was saved for a model at home. A Claude server doesn't use these (the cloud is always allowed
        # there) but must not overwrite them: on the day the server goes back to a model at home, "never" is still "never".
        self._home_cloud = "ask"
        self._home_remembered: list[dict] = []
        self._lock = threading.RLock()  # requests overlap in threads: a change and its save go in one piece
        # How a change is written (saving.py). The server gives every store the same one; this one only turns a failed write
        # into ``NotSaved``.
        self.saver = Saver(path.parent if path is not None else None)
        if path is not None:
            fresh = not path.exists()
            if fresh and set_up_before:
                self.settings.never_send = list(LEGACY_NEVER_SEND)
            self._load()
            if self._saved_before_meetings or (fresh and set_up_before):
                self._keep_meetings_home()
            elif fresh:
                # A new setup's defaults are saved from the first run: a later change to them never moves it. They hold
                # in memory if this can't be written, and are written with the next change.
                try:
                    self.saver.write(path, self._texts(self.settings)[0], takes=False)
                except NotSaved:
                    pass

    # --- keeping them ---

    def _load(self) -> None:
        """The saved settings, each read by itself: an entry that can't be read never changes another one, and it falls to
        the stricter value. A cloud rule falls to ``never``, a "don't ask again" is dropped, a never-send list keeps what it
        holds and the careful defaults with it, nothing counts as added by an update, and meetings stay home with their
        card (issue 763). A file that is there but can't be read as a whole is the careful defaults with the cloud rule at
        ``never``: the owner may have chosen it, and a file that exists is not a new setup."""
        try:
            saved = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return  # nothing kept yet: a new setup's defaults
        except (OSError, ValueError):
            saved = None
        if not isinstance(saved, dict):
            self._home_cloud = "never"
            if not self.on_claude:
                self.settings.cloud = "never"
            return
        card = saved.get("meetings_card")
        if isinstance(card, str) and card in MEETINGS_CARD:
            self.meetings_card = card
        else:
            self._saved_before_meetings = True  # saved before meetings joined the list, or a card that can't be read
        never = saved.get("never_send")
        if isinstance(never, list):
            readable = [category for category in never if category in CATEGORIES or _is_connector(category)]
            if len(readable) == len(never):
                # A connector that isn't in the config any more stays in the list: if it comes back, it is still kept home.
                self.settings.never_send = self._ordered(readable)
            else:  # an entry that can't be read: what the list does hold, and the careful defaults with it
                self.settings.never_send = list(dict.fromkeys([*self.settings.never_send, *readable]))
        cloud = saved.get("cloud")
        self._home_cloud = cloud if cloud in ("never", "ask", "allowed") else "never"
        remembered = []
        for entry in saved.get("remembered") if isinstance(saved.get("remembered"), list) else []:
            try:
                remembered.append(Remembered.model_validate(entry))
            except ValueError:
                continue  # it only ever let more through
        self._home_remembered = [entry.model_dump(mode="json") for entry in remembered]
        if not self.on_claude:
            self.settings.cloud = self._home_cloud
            self.settings.remembered = remembered
        added = saved.get("added_by_update")
        if isinstance(added, list):
            self.added_by_update = frozenset(category for category in added if isinstance(category, str) and category in self.settings.never_send)

    def _keep_meetings_home(self) -> None:
        """Meetings in never_send on a server set up before they joined the list. It only keeps more at home, so it needs
        nobody's OK: in effect at once, then saved, and tried again if the disk won't take it (saving.py). A card on
        Today says so, once, and offers the way out, which asks for the owner's key (``PrivacyService.ask_to_send``). No
        answer keeps them home."""
        self.meetings_card = "due"
        new = self.settings.model_copy(deep=True)
        if "meetings" not in new.never_send:
            new.never_send = self._ordered([*new.never_send, "meetings"])  # in the fixed order, as every start reads it
            self.added_by_update = self.added_by_update | {"meetings"}
        try:
            self._commit(new)
        except NotSaved:
            pass  # in effect, and written when the disk takes it

    @staticmethod
    def _rank(use: str) -> int:
        return {"never": 0, "ask": 1, "allowed": 2}[use]

    def _texts(self, settings: Privacy) -> tuple[str, str | None]:
        """What each file would hold for these settings: the settings, and the spaces' rules (None: no spaces file)."""
        kept = settings.model_dump(mode="json", exclude={"proposal"})  # the answer to a change carries one: it is not a setting
        kept["meetings_card"] = self.meetings_card
        kept["added_by_update"] = sorted(c for c in self.added_by_update if c in settings.never_send)
        if self.on_claude:
            kept["cloud"], kept["remembered"] = self._home_cloud, self._home_remembered
        rules = None
        if self._spaces_file is not None:
            rules = json.dumps({space.id: {"cloud": space.cloud, "keep_action_items": space.keep_action_items} for space in settings.spaces or []})
        return json.dumps(kept), rules

    def _loosens(self, old: Privacy, new: Privacy) -> bool:
        """Whether ``new`` lets more through than ``old``: a looser cloud setting, a category out of never_send, a "don't ask
        again" added, a space that lets more out or keeps more. A change that only keeps more at home is not."""
        if self._rank(new.cloud) > self._rank(old.cloud) or set(old.never_send) - set(new.never_send):
            return True
        if {entry.id for entry in new.remembered} - {entry.id for entry in old.remembered}:
            return True
        for space in new.spaces or []:
            was = next((found for found in old.spaces or [] if found.id == space.id), None)
            if was is not None and (self._rank(space.cloud) > self._rank(was.cloud) or (space.keep_action_items and not was.keep_action_items)):
                return True
        return False

    def _adopt(self, new: Privacy) -> None:
        """Make ``new`` the settings, in place: other code holds ``self.settings``."""
        self.added_by_update = frozenset(c for c in self.added_by_update if c in new.never_send)  # taken out: it's yours now
        self.settings.cloud, self.settings.never_send = new.cloud, new.never_send
        self.settings.remembered, self.settings.spaces = new.remembered, new.spaces

    def _commit(self, new: Privacy, *, spaces: bool = False) -> None:
        """Make ``new`` the settings and save them (saving.py). A change that only keeps more at home is in effect first, and
        stays in effect if it can't be saved yet: ``NotSaved``, a 503 that says so, and it is tried again until it is. A change
        that lets more through is saved first, and nothing changes if it can't be."""
        loosens = self._loosens(self.settings, new)
        text, rules = self._texts(new)
        files = [(self._path, text)] if self._path is not None else []
        if spaces and self._spaces_file is not None and rules is not None:
            files.append((self._spaces_file, rules))
        if not loosens:
            self._adopt(new)
            first: NotSaved | None = None
            for path, content in files:
                try:
                    self.saver.write(path, content, takes=True)
                except NotSaved as problem:
                    first = first or problem
            if first is not None:
                raise first
            return
        old_text, old_rules = self._texts(self.settings)
        old = {self._path: old_text, self._spaces_file: old_rules}
        done: list[Path] = []
        for path, content in files:
            try:
                self.saver.write(path, content, takes=False)
            except NotSaved:
                for earlier in done:  # what was saved before it goes back to what it was: the stricter state
                    try:
                        self.saver.write(earlier, old[earlier], takes=True)
                    except NotSaved:
                        pass  # kept, and tried again
                raise
            done.append(path)
        self._adopt(new)

    def categories(self) -> tuple[str, ...]:
        """What can go in never_send: the fixed list, and the connectors this server knows."""
        return (*CATEGORIES, *self.connector_ids)

    def _ordered(self, never: list[str]) -> list[str]:
        """The fixed list's order, then the connectors', then any that the config no longer has."""
        known = self.categories()
        return [*(category for category in known if category in never), *(category for category in never if category not in known)]

    def add_work_space(self, sources: list[str]) -> None:
        """A work meeting service keeps its own rules: no cloud and nothing kept, unless you change them. Each saved rule
        is read by itself: one that can't be read is the default, and the other stays as saved."""
        if not sources:
            return
        rules = {"cloud": "never", "keep_action_items": False}
        try:
            saved = json.loads(self._spaces_file.read_text()).get("work", {}) if self._spaces_file else {}
        except (OSError, ValueError, AttributeError):
            saved = {}  # no file yet, or one June can't read: the defaults
        if isinstance(saved, dict):
            if saved.get("cloud") in ("never", "ask", "allowed"):
                rules["cloud"] = saved["cloud"]
            if isinstance(saved.get("keep_action_items"), bool):
                rules["keep_action_items"] = saved["keep_action_items"]
        self.settings.spaces = [Space(id="work", label="Work", sources=sources, **rules)]

    def work(self) -> Space | None:
        return next((space for space in self.settings.spaces or [] if space.id == "work"), None)

    def keeps_work_items(self) -> bool:
        work = self.work()
        return bool(work and work.keep_action_items)

    def plan(self, patch: PrivacyPatch) -> Privacy:
        """The settings this patch asks for, checked and worked out, and changed nowhere. ``PrivacyService`` decides which of
        it applies now and which waits for the owner's key."""
        if self.on_claude and patch.cloud == "never":
            raise ApiError(409, "conflict", "June runs on Claude on this server")  # nothing else in the patch applies
        with self._lock:
            for change in patch.spaces or []:
                if not any(space.id == change.id for space in self.settings.spaces or []):
                    raise ApiError(422, "invalid_request", f"spaces: unknown space {change.id}")
            if patch.never_send is not None:
                # Only what is already in the list may stay without being known (a connector the config dropped).
                unknown = [c for c in patch.never_send if c not in self.categories() and c not in self.settings.never_send]
                if unknown:
                    raise ApiError(422, "invalid_request", f"never_send: unknown category {unknown[0]}")
            new = self.settings.model_copy(deep=True)  # worked out here, in effect only as saving.py says
            for change in patch.spaces or []:
                space = next(space for space in new.spaces or [] if space.id == change.id)
                if change.cloud is not None:
                    space.cloud = change.cloud
                if change.keep_action_items is not None:
                    space.keep_action_items = change.keep_action_items
            if patch.never_send is not None:
                new.never_send = self._ordered(patch.never_send)
            if patch.cloud is not None and not self.on_claude and patch.cloud != new.cloud:
                new.cloud = patch.cloud
                new.remembered = []  # a new rule replaces every "don't ask again"
            return new

    def commit(self, new: Privacy, *, spaces: bool = False) -> None:
        """Make ``new`` the settings and save them as saving.py says: ``plan``'s result, once it is decided what applies."""
        with self._lock:
            self._commit(new, spaces=spaces)
            if spaces:
                self.on_change()

    def patch(self, patch: PrivacyPatch) -> Privacy:
        """Apply exactly this patch, and ask nobody. The routes don't call it: a change that lets more through needs the
        owner's key, so they go through ``PrivacyService``, which calls ``commit`` for what may apply."""
        with self._lock:
            self.commit(self.plan(patch), spaces=bool(patch.spaces))
            return self.settings

    # --- meetings, kept home (issue 763) ---

    def meetings_card_open(self) -> bool:
        """Whether the card about meetings is on Today: until it is answered."""
        return self.meetings_card in ("due", "shown")

    def meetings_card_shown(self) -> None:
        """The card is on Today now. It stays the one card until it is answered."""
        if self.meetings_card == "due":
            self.meetings_card = "shown"
            self._save_marks()

    def meetings_card_answered(self) -> None:
        if self.meetings_card_open():
            self.meetings_card = "answered"
            self._save_marks()

    def _save_marks(self) -> None:
        """The card's state, in the settings file, tried again if the disk won't take it."""
        if self._path is None:
            return
        with self._lock:
            try:
                self.saver.write(self._path, self._texts(self.settings)[0], takes=True)
            except NotSaved:
                pass

    def keep_home(self, category: str) -> None:
        """Put a category in never_send now. It only keeps more at home, so it needs nobody's OK (taking it out does)."""
        if category not in self.categories():
            raise ValueError(f"never_send: unknown category {category}")
        with self._lock:
            if category not in self.settings.never_send:
                new = self.settings.model_copy(deep=True)
                new.never_send = self._ordered([*new.never_send, category])
                self._commit(new)

    def forget_remembered(self, consent_id: str) -> None:
        """Take back a "don't ask again"."""
        with self._lock:
            kept = [entry for entry in self.settings.remembered if entry.id != consent_id]
            if len(kept) == len(self.settings.remembered):
                raise not_found("Consent")
            new = self.settings.model_copy(deep=True)
            new.remembered = kept
            self._commit(new)

    # --- choosing where a message goes ---

    def touches(self, text: str) -> list[str]:
        """The never-send categories a message is about."""
        named = set(self.connector_named(text))
        return [
            category for category in self.settings.never_send
            if (category in _TOUCHES and _TOUCHES[category].search(text)) or category in named
        ]

    def kept_spaces(self) -> list[str]:
        """The spaces whose content stays home from a cloud model. A space has a ``cloud`` rule of its own for
        what comes from it (the work space, when meetings come from a notes service), and anything but
        ``allowed`` keeps it home: on a Claude server there is nobody to ask, so ``ask`` keeps it home too."""
        return [space.id for space in getattr(self.settings, "spaces", None) or [] if space.cloud != "allowed"]

    def touches_spaces(self, text: str) -> list[str]:
        """The kept spaces a message is about."""
        return [space for space in self.kept_spaces() if space in _SPACE_WORDS and _SPACE_WORDS[space].search(text)]

    def route(self, agent: str, text: str, images: int) -> Route:
        if self.on_claude:
            # Everything runs on Claude here. `local` stays "local" so chat can say there is no model at home.
            return Route("local" if agent == "local" else "cloud")
        if agent == "local":
            return Route("local")
        if agent == CLOUD_AGENT:
            # You picked the cloud agent yourself, so there is nothing to ask.
            if self.settings.cloud == "never":
                raise ApiError(409, "conflict", "Cloud agents are turned off in your privacy settings")
            return Route("cloud")
        # auto: never-send wins over everything, including a remembered yes.
        if (
            self.settings.cloud == "never"
            or not _NEEDS_WEB.search(text)
            or self.touches(text)
            or (images and "photos" in self.settings.never_send)  # a picture is a photo
        ):
            return Route("local")
        work = self.work()
        if work and _TOUCHES["calendar"].search(text):
            # Meetings may be work meetings, which follow the work space's own rule.
            if work.cloud == "never":
                return Route("local")
            if work.cloud == "ask":
                return Route("ask", "This needs a web search and may share Work meetings.", ["Your message", "Work meetings"])
        remembered = any(entry.agent == CLOUD_AGENT for entry in self.settings.remembered)
        if self.settings.cloud == "allowed" or remembered:
            return Route("cloud")
        shares = ["Your message"]
        if images:
            shares.append("1 photo" if images == 1 else f"{images} photos")
        return Route("ask", "This needs a web search, which the local model can't do.", shares)

    # --- asking ---

    def ask(self, shares: list[str]) -> tuple[str, asyncio.Future]:
        """A new question for you. The future resolves to your answer."""
        consent_id = f"cns_{secrets.token_hex(6)}"
        self._asked[consent_id] = (asyncio.get_running_loop().create_future(), shares)
        return consent_id, self._asked[consent_id][0]

    def forget(self, consent_id: str) -> None:
        self._asked.pop(consent_id, None)

    def answer(self, consent_id: str, allow: bool, remember: bool) -> Remembered | None:
        """Your answer to a question, for this once. A "don't ask again" is not made here: it lets more through for good, so
        it is handed back for the owner's key (``PrivacyService``), and the answer for this once stands without it."""
        asked = self._asked.pop(consent_id, None)
        if asked is None:
            raise not_found("Consent")  # never asked, already answered, or timed out
        answer, shares = asked
        if not answer.done():
            answer.set_result(allow)
        return Remembered(id=consent_id, agent=CLOUD_AGENT, shares=shares, at=clock.now()) if allow and remember else None

    # --- handing a stuck turn to Claude ---

    def hand_off_blocked(self, text: str, images: int = 0) -> str | None:
        """Why June may not hand this message to Claude by herself when the model at home gets stuck, as a few
        words naming the setting, or None when she may. Nobody picked Claude here, so it is stricter than ``route``:
        only a standing yes counts (the cloud allowed, or a remembered yes), and never-send wins over both."""
        if self.settings.cloud == "never":
            return "the cloud is off in your privacy settings"
        kept = [*self.touches(text), *self.touches_spaces(text)]
        if images and "photos" in self.settings.never_send and "photos" not in kept:
            kept.append("photos")
        if kept:
            return f"it's about {', '.join(kept)}, which your privacy settings keep home"
        if self.settings.cloud != "allowed" and not any(entry.agent == CLOUD_AGENT for entry in self.settings.remembered):
            return "your privacy settings ask before each use of the cloud, so pick Claude for this one or allow the cloud"
        return None
