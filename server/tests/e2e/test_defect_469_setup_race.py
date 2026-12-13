"""Issue 469: GET /v1/setup answers 500 about one time in five right after mail is connected.

`Inbox.store` makes the store the first time anyone asks, with no lock. The request behind `/setup` and the thread that
starts reading the new account both ask at once, both build a store on the same file, and the second one's `CREATE TABLE`
fails ("table cursors already exists"). The app polls `/setup` while mail connects, on the first-run path.
"""

from __future__ import annotations

import datetime as dt
import threading

from .harness.flows import known_defect
from .harness.mail import MailStandIn, make_mail

POLLERS = 12
POLLS = 8


def burst(phone) -> list[int]:
    """Many polls of Setup at once, as the first moment after a sign-in would see them (all start together)."""
    codes: list[int] = []
    start = threading.Barrier(POLLERS)

    def poll() -> None:
        start.wait()
        for _ in range(POLLS):
            codes.append(phone.get("/setup").status_code)

    threads = [threading.Thread(target=poll) for _ in range(POLLERS)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return codes


@known_defect(469, "Setup answers 500 in the moment after a mail sign-in (the inbox store is made by two threads at once)", strict=False)
def test_setup_answers_every_poll_in_the_moment_after_mail_is_connected(make_server, tmp_path_factory):
    when = dt.datetime.now(dt.timezone.utc).replace(microsecond=0) - dt.timedelta(days=1)
    with MailStandIn(tmp_path_factory.mktemp("mail")) as mail:
        mail.box.add("INBOX", when, make_mail("ana", "owner", "Trip to the lake", "Shall we go on Saturday?", when, message_id="t1"))
        for attempt in range(3):  # the race is in the first moment of a server's life with mail: each try needs a new server
            server = make_server(env=mail.env())
            phone = server.pair("iPhone")
            mail.connect(phone)
            codes = burst(phone)
            server.stop()
            assert 500 not in codes, f"attempt {attempt + 1}: {codes.count(500)} of {len(codes)} polls of Setup answered 500"
