# Putting June on the home machines

The server runs on the always-on home server and talks to the model server on the GPU box. Everything reaches everything else over Tailscale. This page uses roles, not names: real hostnames and addresses go in `config/june.local.toml` on the home server and nowhere else.

## Before you start

| Machine | Needs |
|---|---|
| GPU box | The model server running and serving on the network (see `docs/PLAN.md`), Tailscale signed in |
| Home server | Docker with Compose, Tailscale signed in |
| Mac | Tailscale signed in, Remote Login on. Only needed once the import is built |
| Phone | Tailscale signed in |

## 1. Config

On the home server, make a folder for June with `config/` and `data/` inside it. Copy `config/june.example.toml` from the repository to `config/june.local.toml` there and fill in:

| Key | Value |
|---|---|
| `[server] host` | `0.0.0.0` (the container listens on everything; the compose file decides what reaches it) |
| `[server] data_dir` | `data` |
| `[machines.gpu] base_url` | The GPU box's Tailscale name, the model server's port, and `/v1` |
| `[machines.gpu] main_model`, `fast_model` | The ids exactly as the model server lists them |
| `[machines.mac] ssh_host` | The Mac's Tailscale name |

The cloud agent's key is not in this file. If you want the cloud agent, put `ANTHROPIC_API_KEY=...` in a `.env` file next to `compose.yaml`, readable only by you.

## 2. Start it

Copy `server/deploy/compose.example.yaml` to `compose.yaml` in that folder and point its `build:` line at the `server/` folder of the repository.

```bash
docker compose up -d --build
```

```bash
docker compose logs june
```

The log shows the pairing code.

## 3. Check it

```bash
docker compose exec june june-server check
```

It reads the config and looks at each machine:

```
June server 0.2.0, API contract v0.2
ok  Config       /srv/june/config/june.local.toml
ok  Data folder  /srv/june/data can be written
ok  GPU box      http://GPU-BOX:1234/v1 answers with 2 models
ok  Main model   gpt-oss-120b is there
!!  Fast model   qwen3-30b-a3b is not on the GPU box
--  Mac          not set up ([machines.mac] ssh_host)
--  Cloud agent  $ANTHROPIC_API_KEY is not set, so the cloud agent is off
1 thing to fix.
```

`ok` is fine, `!!` needs fixing, `--` is something you have not set up. With a config file in place, `GET /v1/status` reports the same thing to the app: which machines answer and which models are ready. Without one it shows sample machines.

## 4. Pair the phone

In the app's Settings, enter the home server's Tailscale name with port 8787, then the pairing code from the log. The code works once; the log shows a new one afterwards.

## Good to know

- **It is plain http.** That is fine over Tailscale, which encrypts. Don't open port 8787 to the internet. To make the server listen on Tailscale only, put the home server's Tailscale address in front of the port in `compose.yaml`.
- **Approving a cost needs the server to see who is asking.** The server only approves a proposal that costs money when the request came over Tailscale, over https, or from the machine itself. A container with a published port sees every request as coming from its own gateway, so it refuses them all. To approve costs, run the container on the host's network: in `compose.yaml`, replace the `ports:` lines with `network_mode: host`. Nothing real is charged yet, so this only matters for trying the samples.
- **June's personality is a file.** The server reads `SOUL.md` and gives it to the models. The compose example mounts it from the repository into the container; `june-server check` says whether it was found.
- **`data/` must be writable by the container.** It runs as user id 1000. If the folder belongs to another user, as it often does on a home server, set `user:` in `compose.yaml` to that folder's owner. `june-server check` tells you when the folder cannot be written.
- **`data/` is the only thing to back up.** Paired devices, uploaded images and the wiki are in it. For now the wiki holds sample pages, under `data/sample/`.
- **Updating:** pull the repository, then `docker compose up -d --build`. Paired phones stay paired.
- **The answers are still sample data.** This server speaks to the GPU box only to report its status. Chat with the real model comes in phase 1.
