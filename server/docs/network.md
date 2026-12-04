# Reaching June with open network software

June's setup pages use Tailscale to connect the phone to the home server. Tailscale's apps are mostly open source, but the server that hands out keys and addresses (its coordination server) is a service the company runs. If you want June to work with software anyone can read, run themselves and replace, there are two other ways, and this page covers both:

- **Headscale** is an open source version of that coordination server. You run it, and the Tailscale apps connect to it instead.
- **Plain WireGuard** has no coordination server at all. One tunnel from the phone to home, with keys you make yourself.

Both work with June. Neither works with no effort, and neither is quite as smooth as Tailscale. The tables and the sections below say where.

This page uses roles, not real names: `home.example` is the home server's address, `headscale.example` the machine that runs Headscale, `<server-tunnel-address>` an address inside your tunnel. Your real values go in `config/june.local.toml` and nowhere else.

**What has been run.** The machine this page was written on has none of Headscale, WireGuard, nginx or a cloud provider, and nothing was installed to try them. So the Headscale and WireGuard commands below come from each project's current documentation (read on 2 December 2026) and have **not** been run. Each of those blocks says "Not run." What was run, in a throwaway folder: the certificate and its pin, the signed-tag check, and what June's server answers for each kind of request (the table in "What June accepts as private"). They are listed at the end. Please run the rest on a spare machine before you rely on it, and send a fix if one is wrong.

## Which one

| | Headscale | Plain WireGuard |
|---|---|---|
| Good if | You want a network of several machines (home server, GPU box, a Mac, a laptop) that find each other by name | You have one phone and one home server, and want the least that can break |
| You run | A small server with a public address, plus the Tailscale client on each device | A tunnel on the home server, one port on your router |
| On the iPhone | Tailscale's own app, pointed at your server (its screen is not open source) | The WireGuard app (open source) |
| Setup | An hour or two | Half an hour |

For "open software only", from the phone to the server, use WireGuard. Headscale keeps the open part (the coordination server and the Linux client) but the iPhone app is still Tailscale's.

## What June accepts as private

Since contract 0.10, approving something and pairing a phone need the request to have come privately. The server answers `403 forbidden` otherwise ([docs/api.md](../../docs/api.md), "Pairing" and "Approvals"). The server decides in one place, `came_privately` in [`routes/proposals.py`](../src/june_server/routes/proposals.py). A request counts when any of these is true:

1. It came over `https` (or `wss`).
2. It came from this machine (a loopback address).
3. It came from a Tailscale address: Tailscale's own block, 100.64 to 100.127, or its IPv6 range `fd7a:115c:a1e0::/48`.

That is all it looks at. It does not know what network a request crossed. It sees an address and a scheme. That has three results.

**Headscale counts, with no change.** Headscale hands out addresses from those same two ranges, and its documentation says any range you set must stay inside them. A phone that reaches June over the tailnet is a Tailscale address to the server, so plain `http` over Headscale is accepted for approvals and pairing, exactly like Tailscale.

**Plain WireGuard does not count, over plain http.** Your tunnel has addresses you pick, and they are not in Tailscale's ranges. A phone that talks to June over the tunnel with plain `http` looks like any other address on a private network, and approving gets `403 forbidden`. So put `https` on top of the tunnel (below). That makes the request count by rule 1, and it is the way this page recommends. You could instead choose the tunnel's addresses from Tailscale's 100.64 block, and plain http would then count, but don't: it works by an accident of how the check is written, it clashes with any phone that also runs Tailscale or Headscale, and a stricter check later would break it.

**A reverse proxy on the same machine can fool the check.** June trusts `X-Forwarded-Proto` and `X-Forwarded-For` from a proxy on `127.0.0.1` (that is uvicorn's default). A proxy that sends **neither** makes every request look like it came from this machine, so a request from anywhere counts as private. The proxy must send both headers, as in the nginx file below. Never let that proxy listen on a public address.

What the server answered, from a throwaway script that calls `came_privately` with each kind of request (this part was run):

| Request | Counts as private? |
|---|---|
| Public address, plain http | No |
| WireGuard peer on a private tunnel range, plain http | No |
| Tailscale or Headscale address (100.64 block), plain http | Yes |
| Tailnet IPv6 address, plain http | Yes |
| From a proxy on this machine, which says https and names a WireGuard peer | Yes (https) |
| From a proxy on this machine, which says http and names a public address | No |
| June's own home Wi-Fi listener (`june setup`, Home network only), from a device on this network | Yes (decided by the listener, never a header) |
| From a proxy on this machine, which sends no forwarded headers | **Yes, whoever is asking** |

The app has a rule of its own: it refuses plain http except to Tailscale names and addresses, private IPv4 addresses, `.local` names and names with no dot ([`HTTPJuneAPI.swift`](../../ios/June/API/HTTPJuneAPI.swift)). So over Headscale, a MagicDNS name such as `june.<your-base-domain>` is turned down on plain http. Type the machine's tailnet address, or use https.

### The pairing link and `pin`

The pairing link can carry `pin`, the SHA-256 of the certificate's public key, so the app trusts a certificate that no authority signed, for that address only (contract 0.10, "Pinning"). That is how you use `https` on a tunnel without buying a name and a certificate.

As of `main`, the server does not print `pin`, and its `/pair` web page does not pass one on. Build the link yourself, as the app link:

```
june://pair?server=<base, percent-encoded>&code=<code>&pin=<hex>
```

For example, for the base `https://<server-tunnel-address>` the `server` part is `https%3A%2F%2F<server-tunnel-address>`. Open the link on the phone from Notes or a message to yourself, or paste it into Settings' server field. The app and the server must follow contract 0.10 for this to work. Until pull request 124 (contract 0.10) and the app side are merged, an app from before it will not trust a pinned certificate.

## The https front, for both paths

Neither path gives you a certificate the way `tailscale serve` does. Put a small proxy in front of June on the home server. It listens on the tunnel's address only, with a certificate it makes for itself, and passes requests to June on `127.0.0.1`. June keeps `host = "127.0.0.1"`.

**Make the certificate and read its pin.** This ran on a Mac with OpenSSL; the same lines work on Linux. The key is made for the tunnel address and kept private.

```bash
umask 077
mkdir -p tls
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes \
  -keyout tls/key.pem -out tls/cert.pem -days 3650 \
  -subj /CN=june -addext "subjectAltName=IP:<server-tunnel-address>"
```

```bash
openssl x509 -in tls/cert.pem -pubkey -noout | openssl pkey -pubin -outform DER |
  openssl dgst -sha256 -binary | od -An -tx1 | tr -d ' \n'
```

The second command prints 64 hex characters: the `pin`. Checked: a server using this certificate, read from the wire with `openssl s_client`, gives the same 64 characters. When the certificate runs out, make a new one from the same key with `openssl req -x509 -key tls/key.pem ...` and the pin stays the same, so phones stay paired. A new key means a new pin and pairing again.

**The proxy.** nginx, as an example (any proxy that sends both headers works). Not run: there is no nginx here, so `nginx -t` has not checked it.

```nginx
map $http_upgrade $connection_upgrade { default upgrade; '' close; }
server {
    listen <server-tunnel-address>:443 ssl;
    server_name _;
    ssl_certificate /etc/june/tls/cert.pem;
    ssl_certificate_key /etc/june/tls/key.pem;
    ssl_protocols TLSv1.2 TLSv1.3;
    client_max_body_size 64m;
    location / {
        proxy_pass http://127.0.0.1:8787;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto https;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $connection_upgrade;
        proxy_read_timeout 1h;
        proxy_buffering off;
    }
}
```

The upgrade lines are for June's live streams and the browser view; `proxy_buffering off` lets the event streams through as they happen. The same file is in [`deploy/cloud/cloud-init.yaml`](../deploy/cloud/cloud-init.yaml), where it is made on first boot. In `config/june.local.toml` set `public_url = "https://<server-tunnel-address>"`.

## Headscale

### Where to run it

On a small machine with a public address and a name, such as a rented virtual machine. The smallest size your provider sells is the place to start (Headscale's requirements page has the details). Two rules:

- **Not on the home server, and not under its account.** Whoever controls the coordination server decides which devices join your network. If it ran next to June, a break-in to June could add a device to the network. It also needs a public address, and your home server should not have one.
- **Not on the machine that runs the Tailscale client.** Headscale's own FAQ says running both on one machine is not supported.

Open to the world on that machine: `443/tcp` (the phone and every other device connect here). `80/tcp` only if you get the certificate by the HTTP challenge. `3478/udp` only if you turn on Headscale's own relay (below). Nothing else.

### Install and configure

Headscale's current stable release is 0.29.8 (the project's release page, 2 December 2026). It supports Debian 12 and Ubuntu 22.04 and newer, and its package makes a `headscale` user for it. Download the `.deb` from the release page and check it against the checksum the page lists. Not run.

```bash
HEADSCALE_VERSION=<version without the v>
HEADSCALE_ARCH=amd64
wget --output-document=headscale.deb \
  "https://github.com/juanfont/headscale/releases/download/v${HEADSCALE_VERSION}/headscale_${HEADSCALE_VERSION}_linux_${HEADSCALE_ARCH}.deb"
sudo apt install ./headscale.deb
```

The configuration is `/etc/headscale/config.yaml`. These are the keys that matter, as named in the 0.29.8 example file (not run: `sudo headscale configtest` checks yours):

```yaml
server_url: https://headscale.example
listen_addr: 0.0.0.0:443
tls_letsencrypt_hostname: headscale.example
tls_letsencrypt_challenge_type: TLS-ALPN-01   # needs only 443/tcp
# prefixes: leave the defaults. Headscale only supports ranges inside them.
dns:
  magic_dns: true
  base_domain: tailnet.example   # must differ from the server_url's domain
node:
  expiry: 0                      # see "Key expiry"
```

The package's service may not be allowed to use port 443. If `systemctl status headscale` says so, a systemd drop-in with `AmbientCapabilities=CAP_NET_BIND_SERVICE` is the usual fix. Headscale's maintainers say they neither support nor encourage a reverse proxy in front of Headscale; the documentation has examples for Caddy, nginx and Apache if you want one, and warns they are not checked by the developers.

**Relay servers.** Out of the box, Headscale's configuration points devices at Tailscale's public relay list (`derp.urls`, a Tailscale address). Relays only see encrypted traffic, but they do see who talks to whom and when, and they are run by Tailscale Inc. To avoid them, set `derp.urls: []` and turn on Headscale's own relay (`derp.server.enabled: true`, which needs https and `3478/udp`). The documentation warns this makes your one machine the only relay. When the phone cannot reach home directly (some mobile networks), traffic goes through it.

```bash
sudo systemctl restart headscale
sudo systemctl status headscale
```

### Join the home server and the phone

Make a user and a key. The key works once and lasts an hour by default, which is what you want. `--user` takes the user's number from `headscale users list`. Not run.

```bash
sudo headscale users create june
sudo headscale users list
sudo headscale preauthkeys create --user <user number>
```

On the home server, install the Tailscale client. On Linux that is the open `tailscaled` and `tailscale` (BSD licence, source at github.com/tailscale/tailscale; Tailscale's own package repository has builds). On a Mac, the macOS app's window is not open source; Homebrew's `tailscale` formula is the open daemon and command, which I have not tried. Then:

```bash
sudo tailscale up --login-server=https://headscale.example --authkey=<the key> --hostname=june-home
```

The key stays out of your shell history if you put it in a file and use `--authkey=file:<path>`. Name each machine with `--hostname`; with MagicDNS on, it is then reachable as `june-home.<base_domain>`.

On the iPhone (from Headscale's Apple page). Not run, since no phone was connected to a Headscale here:

1. Install Tailscale from the App Store.
2. Open it, tap the account icon at the top right, then Log in.
3. Tap the options menu at the top right and choose "Use custom coordination server".
4. Enter `https://headscale.example` and log in.

The login asks the server to register the phone. Headscale shows an identifier, and you approve it on the server with `headscale auth register --user june --auth-id <the id>`. (A running Headscale also serves a page at `/apple` with these steps.) Once the phone shows as connected, `sudo headscale nodes list` on the server lists both devices.

Tell June's server to listen where the tailnet can reach it, and pair, as in [deploy.md](deploy.md): either the https front above, or `host = "<the home server's tailnet address>"` in the config for plain http on the tailnet. Plain http is accepted by the server (Headscale addresses count), and the app accepts it when you type the tailnet address, not the MagicDNS name.

### Names and certificates

- **Names.** MagicDNS gives every machine `<hostname>.<base_domain>`. The app turns plain http down for those names (see above). Use https, or the address.
- **`tailscale serve` and `tailscale cert`.** These give a Tailscale machine a real certificate for its `.ts.net` name. That is a Tailscale service. Headscale's documentation does not list certificates for nodes, and its feature list does not clearly say that `serve` works, so plan on not having it here. I have not tried it.
- **What replaces them.** The https front above, with a certificate it made for itself and the `pin`. No domain needed. If you own a domain and want a certificate that every browser trusts, Headscale's `dns.extra_records` can point a name such as `june.<your-domain>` at the home server's tailnet address (Headscale processes A and AAAA records), and a certificate for that name can be asked for with the DNS challenge, which opens no port. Let's Encrypt can now issue certificates for IP addresses, but only with challenges that need the address to be reachable from the internet, so not for a tunnel address. The DNS challenge needs your DNS provider's plugin for `certbot` or `acme.sh`, or a Caddy built with it. Not run.

### Key expiry

Headscale's default is `node.expiry: 0`: devices never expire. Tailscale's own service uses 180 days. If you set a number, each device has to log in again when it runs out, and a phone that has expired cannot reach June. Setting `0` is the quieter choice for a phone and a home server you control; the price is that a lost phone stays on the network until you remove it. To remove it: `sudo headscale nodes list`, then `sudo headscale nodes expire --identifier <node number>`, or delete it. Also remove the phone from the devices June knows. Not run.

### What you lose compared with Tailscale

- `tailscale serve` and `tailscale cert` for your machines, and Funnel (the feature that makes a machine public). Headscale does not do Funnel.
- One network only. Headscale serves a single tailnet, aimed at "self-hosters and hobbyists", with no support from the company. Tailscale's page on open source calls it community maintained.
- A web admin screen. Headscale is a command line and a policy file; I found no official web screen.
- You are the one running the server. If it is down, devices that are already connected keep working, but nothing new can join or renew.
- The iPhone app is Tailscale's, with a closed screen on top of an open core.

## Plain WireGuard

One tunnel from the phone to the home server. No coordination server, no company, and the phone's app is open source (MIT, on the App Store). You make the keys.

### What it needs

- A machine at home that is always on and can run WireGuard. That can be the home server itself.
- One UDP port forwarded on your router to that machine. Pick a port above 1024 (51820 is the usual one). This is the one door.
- A way to find your home: a fixed address from your provider, or a free dynamic DNS name that follows your address. WireGuard looks the name up when it starts the tunnel. I could not confirm that it looks again later, so if the phone stays cut off after your address changes, turn the tunnel off and on.
- Tunnel addresses: a small private range your home network does not already use. The server takes one, the phone another.

### Make the keys on each end

A key made on a machine never has to leave it. Only public keys travel. Not run (no WireGuard tools here).

On the home server:

```bash
umask 077
wg genkey | tee server.key | wg pubkey > server.pub
```

On the iPhone: in the WireGuard app, add a tunnel "from scratch". The app makes the key pair on the phone and shows the public key. Copy that public key to the server (type it, or send it to yourself). The private key never leaves the phone. (I could not read the app's pages for the exact wording of its screens, so follow what the app shows.)

You can add a pre-shared key for each peer with `wg genpsk`. It adds a layer of protection against attacks on today's key exchange by future computers.

### The server side

`/etc/wireguard/wg0.conf`, readable by root only. Not run.

```ini
[Interface]
Address = <server-tunnel-address>/24
ListenPort = 51820
PrivateKey = <the contents of server.key>

[Peer]
# the phone
PublicKey = <the phone's public key>
AllowedIPs = <phone-tunnel-address>/32
```

```bash
sudo apt install wireguard
sudo systemctl enable --now wg-quick@wg0
sudo wg show
```

Forward the one UDP port on the router to this machine. Open nothing else.

### The phone side

In the WireGuard app, the tunnel's settings:

- Interface: the private key it made, `Address = <phone-tunnel-address>/32`. No DNS line.
- Peer: the server's public key (from `server.pub`), `Endpoint = home.example:51820`, `AllowedIPs = <server-tunnel-address>/32`, `Persistent keepalive` 25 seconds.

`AllowedIPs` with only the server's single address means only traffic for June goes through the tunnel. The phone's other traffic is left alone.

**On-demand.** The app has "Activate on demand": on for cellular, on for Wi-Fi, or both, and for Wi-Fi it can leave out named networks. That means the tunnel turns itself on when the phone is on mobile data or other people's Wi-Fi, and stays off on your home Wi-Fi if you list it as an exception, where June is reachable directly. This comes from the app's source, since its documentation does not describe it; the exact labels on the screen may differ.

### HTTPS on top

Do the https front above, with `<server-tunnel-address>` as the certificate's address. Then pair with the link that carries the `pin`. The phone's request now arrives with `X-Forwarded-Proto: https`, which June counts as private.

At home, on the same Wi-Fi, you can keep using the home address. Over the home network, use https with the pin as well; without it, approvals stop working, because plain http on your home network does not count. Or let June do it: below.

## Home Wi-Fi with June's own key

`june setup`'s "Home network only" turns on `[server] home_wifi`. June then makes a key of its own and serves only https on your Wi-Fi addresses, under a name of its own (`june-` and four characters, under `.local`), and plain http on `127.0.0.1` only. The phone pins the key from the pairing QR (`june pair`), so it can pair and approve over your Wi-Fi with nothing to install. Browsers, `/mcp` and the other outside-app addresses aren't served there: use Tailscale for those. `june tls show` prints the key's fingerprint; `june tls rotate` makes a new key, and every phone pairs again.

- It is never on in a container. Behind published ports June can't tell who is calling, so a container uses Tailscale or https.
- An older server that listened on `0.0.0.0` keeps serving plain http until you run `june setup` and pick Home network only.
- Never forward a port on your router to June's home Wi-Fi address.

### What you lose compared with Tailscale

- No names: addresses only. No MagicDNS.
- One tunnel per pair. A GPU box or a Mac is a second tunnel on each, or the home server routes between them (not covered here).
- No relay. If the phone and home cannot connect directly, there is no fallback. A tunnel behind a double NAT needs another way in.
- You handle the keys: adding a phone means editing the server's file. Losing a phone means deleting its peer by hand (`sudo wg set wg0 peer <its public key> remove`, then remove its lines from the file).

## Side by side

| | Tailscale | Headscale | Plain WireGuard |
|---|---|---|---|
| What you run | Nothing for the network; the Tailscale client on each device | Headscale on a public machine, and the Tailscale client on each device | WireGuard on the home machine, and a router port |
| What is open source | The daemon and the Linux and Android clients. Not the screens on the iPhone, Mac and Windows, and not the coordination server | Headscale and the Linux client. Not the iPhone screen | Everything, including the iPhone app |
| What the phone needs | The Tailscale app | The Tailscale app, set to your server | The WireGuard app |
| Who can see who talks to whom | Tailscale Inc (coordination, and its relays) | You (and Tailscale's relays unless you turn them off) | Nobody but the two ends. Your router sees the tunnel's port |
| Who can see the traffic | Only the two ends (it is end to end encrypted, also through relays) | Only the two ends | Only the two ends |
| Someone on the path | Sees encrypted packets between you and the other end, and the address of both | Same | Same, with one fixed port |
| Counts as private for June | Yes | Yes | Only with https on top |
| HTTPS | `tailscale serve`, a real certificate | Your own proxy: self-made certificate and `pin`, or your domain | Your own proxy: self-made certificate and `pin` |
| Reaches home from anywhere | Yes, with relays | Yes; relays only if you keep them on or run your own | Only with a forwarded port at home |
| Cost | Tailscale has a free plan for personal use (check its current terms) | The machine you rent | Nothing |

## Never do this

- **Never put a public port straight on June.** Not 8787, not through a router rule, not through a firewall exception. June's key and the pairing code are its only door there, and a door open to the internet is found within hours. If you cannot reach June without it, use one of the tunnels above.
- **Never use plain `http` across the internet.** Everything June says would be readable by every network in between, including the pairing code and every approval. On a tunnel, plain http inside it is fine (the tunnel encrypts), but then use https anyway, since the server will not accept approvals without it.
- **Never let the https front listen on `0.0.0.0` or any public address.** It forwards what it receives as if it were private.
- **Never put the Headscale machine's key, a pre-auth key or a WireGuard private key in this repository, in a chat, or in a cloud provider's "user data" box.** Provider user data can be read by anything running on the machine.
- **Never reuse a pre-auth key.** Make a new single-use one per device.

## Where to go next

- [Putting June on the home machines](deploy.md): the home server, Docker, pairing.
- [June on a machine you rent](own-cloud.md): the same tunnel and https front on a cloud machine, with a cloud-init file that builds all of it.

## What was run, and what was not

Run, in throwaway folders on a Mac, with nothing installed:

- The certificate and pin commands above. The pin matches the one read from a live TLS connection with `openssl s_client`.
- `came_privately` with each kind of request, behind uvicorn's proxy-header middleware (the table above).
- A signed release tag: a shallow clone of a tag, checked with `git verify-tag`. A tag signed by the wrong key, an unsigned tag and a branch named like a tag are refused (used in [own-cloud.md](own-cloud.md)).

Not run: every Headscale command and its configuration, the Tailscale client on any machine, every WireGuard command and file, nginx, the phone-side steps in both apps, dynamic DNS, and the router. They come from the projects' documentation: headscale.net (stable), wireguard.com, the `wg` and `wg-quick` manual pages, and the WireGuard app's source.
