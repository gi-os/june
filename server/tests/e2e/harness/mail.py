"""A mail server for end-to-end tests: IMAP over TLS, with the writes a Drafts folder needs, and invented mail.

June reads mail only over TLS (``imaplib.IMAP4_SSL`` with the system's certificate checks) and saves a draft with
``APPEND``, so a stand-in for that has to be a TLS server that takes ``APPEND`` (and the ``SELECT``, ``UID STORE``
and ``UID EXPUNGE`` that take the copy out again). The unit tests' stand-in (``fake_imap``) is plain text and
read-only on purpose: it answers BAD to a write so a test can show the reader never asked for one. This one is
its superset for a real server process, and it keeps the same mailbox (``fake_imap.Mailbox``, with its record of
every command) and the same way to make a mail (``fake_imap.make_mail``).

The certificate is made fresh for each run: a certificate authority and a certificate for 127.0.0.1 signed by it.
The server process is started with ``SSL_CERT_FILE`` pointing at the authority's certificate, which is how a
machine is told to trust one, so June's own checks (the real ones, hostname included) pass.

    with MailStandIn(folder) as mail:
        server = JuneServer(..., env=mail.env())
        mail.box.add("INBOX", when, make_mail("ana", "owner", "Hello", "Hi", when, message_id="a1"))
        mail.connect(device)            # the sign-in page, filled in the way the phone's browser fills it in
"""

from __future__ import annotations

import datetime as dt
import ipaddress
import re
import socketserver
import ssl
import threading
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from fake_imap import MONTHS, Mailbox, address, make_mail  # noqa: F401  (re-exported)

PASSWORD = "app-" + "word-" + "for-tests-1"  # invented
USER = "owner-login"


def make_certificates(folder: Path) -> tuple[Path, Path, Path]:
    """An authority and a certificate for 127.0.0.1 it signed. Returns (authority.pem, cert.pem, key.pem)."""
    now = dt.datetime.now(dt.timezone.utc)
    window = dict(not_valid_before=now - dt.timedelta(days=1), not_valid_after=now + dt.timedelta(days=2))

    def name(common: str) -> x509.Name:
        return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common)])

    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca = (
        x509.CertificateBuilder().subject_name(name("June e2e authority")).issuer_name(name("June e2e authority"))
        .public_key(ca_key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(window["not_valid_before"]).not_valid_after(window["not_valid_after"])
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    key = ec.generate_private_key(ec.SECP256R1())
    cert = (
        x509.CertificateBuilder().subject_name(name("127.0.0.1")).issuer_name(ca.subject)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(window["not_valid_before"]).not_valid_after(window["not_valid_after"])
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1")), x509.DNSName("localhost")]), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    paths = (folder / "authority.pem", folder / "cert.pem", folder / "key.pem")
    paths[0].write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    paths[1].write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    paths[2].write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return paths


def _date(text: str) -> dt.date:
    day, month, year = text.split("-")
    return dt.date(int(year), MONTHS.index(month) + 1, int(day))


class _Handler(socketserver.StreamRequestHandler):
    """One connection. Folders and messages are the mailbox's; ``APPEND`` adds to it."""

    def setup(self) -> None:
        self.request.do_handshake()
        super().setup()

    def send(self, text: str) -> None:
        self.wfile.write(text.encode() + b"\r\n")
        self.wfile.flush()

    def handle(self) -> None:
        box: Mailbox = self.server.box
        self.send("* OK IMAP4rev1 ready")
        signed_in, folder = False, None
        while True:
            line = self.rfile.readline().decode(errors="replace").rstrip("\r\n")
            if not line:
                return
            tag, _, command = line.partition(" ")
            verb = command.split(" ", 1)[0].upper()
            box.seen(command if verb != "LOGIN" else "LOGIN")  # a password is never written down
            upper = command.upper()
            if verb == "CAPABILITY":
                self.send("* CAPABILITY IMAP4rev1 UIDPLUS")
                self.send(f"{tag} OK done")
            elif verb == "LOGIN":
                args = re.findall(r'"((?:[^"\\]|\\.)*)"|(\S+)', command.split(" ", 1)[1])
                user, password = [(a or b).replace('\\"', '"').replace("\\\\", "\\") for a, b in args][:2]
                signed_in = user == box.user and password == box.password
                if signed_in:
                    box.logins += 1
                    self.send(f"{tag} OK LOGIN completed")
                else:
                    self.send(f"{tag} NO [AUTHENTICATIONFAILED] Invalid credentials")
            elif not signed_in and verb not in ("LOGOUT", "NOOP"):
                self.send(f"{tag} NO sign in first")
            elif verb == "LIST":
                self.send('* LIST (\\HasNoChildren) "/" "INBOX"')
                self.send('* LIST (\\HasNoChildren \\Sent) "/" "Sent Messages"')
                self.send('* LIST (\\HasNoChildren \\Drafts) "/" "Drafts"')
                self.send('* LIST (\\HasNoChildren \\Trash) "/" "Trash"')
                self.send(f"{tag} OK done")
            elif verb in ("EXAMINE", "SELECT"):
                folder = command.split(" ", 1)[1].strip().strip('"')
                self.send(f"* {len([m for m in box.messages if m.folder == folder])} EXISTS")
                self.send("* OK [UIDVALIDITY 7] ok")
                self.send(f"{tag} OK [{'READ-ONLY' if verb == 'EXAMINE' else 'READ-WRITE'}] {verb} completed")
            elif upper.startswith("UID SEARCH"):
                self.send("* SEARCH " + " ".join(str(uid) for uid in self.search(box, folder, command)))
                self.send(f"{tag} OK done")
            elif upper.startswith("UID FETCH"):
                wanted = {int(u) for u in command.split()[2].split(",")}
                for number, stored in enumerate(box.messages, 1):
                    if stored.folder != folder or stored.uid not in wanted:
                        continue
                    when = stored.when
                    stamp = f"{when.day:02d}-{MONTHS[when.month - 1]}-{when.year} {when:%H:%M:%S} +0000"
                    self.wfile.write(
                        f'* {number} FETCH (UID {stored.uid} INTERNALDATE "{stamp}" BODY[]<0> {{{len(stored.raw)}}}\r\n'.encode() + stored.raw + b")\r\n"
                    )
                self.send(f"{tag} OK done")
            elif upper.startswith("UID STORE"):
                _, _, uids, _how, flags = command.split(" ", 4)
                if "\\DELETED" in flags.upper():
                    deleted = getattr(self.server, "deleted", set())
                    deleted |= {(folder, int(u)) for u in uids.split(",")}
                    self.server.deleted = deleted
                self.send(f"{tag} OK done")
            elif upper.startswith("UID EXPUNGE"):
                for uid in (int(u) for u in command.split()[2].split(",")):
                    if (folder, uid) in getattr(self.server, "deleted", set()):
                        box.remove(folder, uid)
                self.send(f"{tag} OK done")
            elif verb == "APPEND":
                self.append(box, tag, command)
            elif verb == "NOOP":
                self.send(f"{tag} OK done")
            elif verb == "LOGOUT":
                self.send("* BYE bye")
                self.send(f"{tag} OK done")
                return
            else:
                self.send(f"{tag} BAD not supported")

    @staticmethod
    def search(box: Mailbox, folder: str | None, command: str) -> list[int]:
        since = re.search(r"SINCE (\S+)", command)
        before = re.search(r"BEFORE (\S+)", command)
        header = re.search(r'HEADER Message-ID "((?:[^"\\]|\\.)*)"', command, re.IGNORECASE)
        found = []
        for stored in box.messages:
            if stored.folder != folder:
                continue
            if since and stored.when.date() < _date(since.group(1)):
                continue
            if before and stored.when.date() >= _date(before.group(1)):
                continue
            if header and header.group(1).replace("\\\\", "\\").replace('\\"', '"') not in stored.raw.decode(errors="replace"):
                continue
            found.append(stored.uid)
        return found

    def append(self, box: Mailbox, tag: str, command: str) -> None:
        match = re.match(r'APPEND\s+"?((?:[^"\\]|\\.)*?)"?\s+(?:\([^)]*\)\s+)?(?:"[^"]*"\s+)?\{(\d+)\+?\}$', command, re.IGNORECASE)
        if not match:
            self.send(f"{tag} BAD could not read the append")
            return
        folder, size = match.group(1).replace("\\\\", "\\").replace('\\"', '"'), int(match.group(2))
        self.send("+ ready for the message")
        raw = self.rfile.read(size)
        self.rfile.readline()  # the line ending after the message
        box.add(folder, dt.datetime.now(dt.timezone.utc).replace(microsecond=0), raw)
        self.send(f"{tag} OK APPEND completed")


class _Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, box: Mailbox, context: ssl.SSLContext) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.box, self.context = box, context

    def get_request(self):
        sock, peer = super().get_request()
        return self.context.wrap_socket(sock, server_side=True, do_handshake_on_connect=False), peer

    def handle_error(self, request, client_address) -> None:
        """A client that does not trust the certificate hangs up in the handshake: that is a result, not a crash to print."""


class MailStandIn:
    """The mail server, its certificate and its mailbox. Use it as a context manager."""

    def __init__(self, folder: Path, user: str = USER, password: str = PASSWORD) -> None:
        self.folder = Path(folder)
        self.box = Mailbox(user, password)
        self.user, self.password = user, password
        self.authority = self.folder / "authority.pem"
        self.port = 0
        self._server: _Server | None = None

    def __enter__(self) -> MailStandIn:
        self.folder.mkdir(parents=True, exist_ok=True)
        _, cert, key = make_certificates(self.folder)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        self._server = _Server(self.box, context)
        self.port = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *_) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()

    def fetches(self) -> int:
        """How many times a client has fetched messages so far: June has read mail when this goes up."""
        return self.box.verbs().count("UID FETCH")

    def env(self) -> dict[str, str]:
        """For ``JuneServer(env=...)``: the machine trusts this server's authority."""
        return {"SSL_CERT_FILE": str(self.authority)}

    def connect(self, device) -> dict:
        """Sign in to this mail account from ``device``: ask for the sign-in link, open it and fill the form in."""
        answer = device.post("/sources/mail/connect")
        assert answer.status_code == 200, answer.text
        token = answer.json()["url"].split("#t=", 1)[1]
        form = device.request(
            "POST", "/connect/mail", root=True, headers={"X-Connect-Token": token},
            json={"host": "127.0.0.1", "port": self.port, "user": self.user, "password": self.password},
        )
        assert form.status_code == 200, form.text
        return form.json()
