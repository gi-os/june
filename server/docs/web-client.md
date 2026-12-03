# The web client

A browser on Windows, Linux, Android or a Mac can be a device of its own: June serves a small client at `<base>/web/`. It pairs like the phone, and approves with a passkey, which does in a browser what the Secure Enclave keys do on the iPhone. It shows Today, the chat, what is waiting for your OK, and your devices. The contract is the section "Web client" of `docs/api.md` (version 0.11).

## Opening it

1. Give June an `https` address the browser trusts. On a tailnet that is `tailscale serve` (see [deploy.md](deploy.md)): `tailscale serve --bg 8787`, then `public_url = "https://<home-server>.<tailnet>.ts.net"` under `[server]`, and restart June.
2. On the server, run `june pair`. Open the link it shows and choose **Use June in this browser**, or open `https://<home-server>.<tailnet>.ts.net/web/` and type the code.
3. Name the browser and choose **Pair**. Then **Create passkey**: the browser asks for your fingerprint, face or PIN. Do it within ten minutes of pairing: until it has a passkey, the browser's cookie stands in for the code, so it lasts no longer than the code would. After that, choose **Cancel** and pair again. **Cancel** is also the way out if your password manager already has a passkey for June: then sign in with that one.
4. If a phone that signs is already paired, it gets a card, **Let … approve**. Check that the passkey number on the card matches the one under Devices in the browser, and approve it with Face ID. Until then the browser can read and chat but not approve.

To come back after signing out, or from another computer that has the same passkey (see below), choose **Sign in with a passkey**.

## It needs https with a real certificate

Passkeys only work on a secure site, so the web client needs an `https` address with a certificate the browser already trusts: the tailnet's own (`tailscale serve` gets one for you), or one from an authority the browser knows. The server refuses to pair a browser anywhere else.

- **Not plain `http`.** The browser won't make or use a passkey there, and the cookie is `Secure`.
- **Not a pinned certificate.** The phone can pin June's own certificate; a browser can't, and a certificate it doesn't trust shows a warning that passkeys refuse.
- **`localhost` works** on the server itself, for trying it out: with no `public_url`, open `http://localhost:8787/web/` there.

If `public_url` is a tunnel to the internet (see [deploy.md](deploy.md)), the web client is on the internet too. Pairing still needs a code from `june pair`, and approving still needs the passkey.

## Who can approve with a synced passkey

A passkey kept in a password manager that syncs (iCloud Keychain, Google Password Manager, 1Password, Bitwarden) is on every device signed in to that manager. So anyone who can open that manager, and reach June, can sign in as that browser and approve. That is often what you want: approve from your laptop or your desktop with the same passkey. It also means the passkey is only as safe as the manager account.

- Devices shows where each passkey lives (`passkey.provider`), when the passkey says. That name is the passkey's own word, from its AAGUID: June asks for no attestation, so nothing proves it.
- To keep approvals on one computer, save the passkey on that computer (Windows Hello, a security key) rather than in a synced manager.
- Synced passkeys always count 0, which June allows. A passkey that counts and then goes backwards may have been copied: June refuses it, stops that browser approving, signs it out and puts a card on Today. Unpair it and pair it again.

## The session

- The browser holds no token. It holds a cookie, `__Host-june`: `Secure`, `HttpOnly`, `SameSite=Strict`, `Path=/`. June keeps only a hash of it, in `<data_dir>/web/sessions.json`.
- A sign-in lasts 30 days, and ends after 7 days unused, on **Sign out**, or at once when the browser is unpaired (from Devices on any device, or `june devices revoke`). If June can't save a sign-out, it says so, and trying again saves it: a copy of the cookie never comes back after a restart.
- **A copied cookie can't approve.** It can read and chat as that browser. Every approval needs a passkey answer over the exact proposal, which only the authenticator makes.
- Every request with the cookie that isn't a `GET` needs `X-June: 1` and the web client's own `Origin`, else `403`. June sends no CORS headers, so no other site can read its answers.
- **The live view of June's browser takes no cookie.** It types into signed-in pages, past every approval, so a copied cookie must not open it. It stays on devices with a token until the web client asks for the passkey to open it.

## What it doesn't do yet

- Approvals are `once`: the web client doesn't offer grants (`task`, `until`) yet. The server takes them, signed the same way.
- Side threads, queue and steer (contract 0.11) aren't in its chat yet; it uses the one long conversation.
- No pushes, no phone tasks and no calls: those stay on the phone. No live view of June's browser: it will need the passkey to open, not only the cookie.

## Where it is

- [`web/webauthn.py`](../src/june_server/web/webauthn.py): the passkey checks, written on `cryptography` (CBOR, COSE keys for ES256, Ed25519 and RS256, authenticator data, client data). No WebAuthn library: with no attestation there are no certificate chains, and what is left is short enough to read against the contract.
- [`web/sessions.py`](../src/june_server/web/sessions.py), [`web/access.py`](../src/june_server/web/access.py), [`web/approve.py`](../src/june_server/web/approve.py), [`routes/web.py`](../src/june_server/routes/web.py).
- [`web/static/`](../src/june_server/web/static): the client. Plain HTML, CSS and JavaScript modules, no build step, nothing from other sites, and a content policy with no inline scripts or styles and Trusted Types.
- Tests: [`tests/test_web_client.py`](../tests/test_web_client.py) plays the browser with a passkey in software ([`tests/authenticator.py`](../tests/authenticator.py)). [`tests/test_web_e2e.py`](../tests/test_web_e2e.py) drives a real Chromium with its virtual authenticator; it is skipped where Chromium isn't installed, which includes CI (`uv run playwright install chromium` to run it).
