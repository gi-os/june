# Models

June thinks with a model that runs on your own machine. A model server loads the model and answers June over the OpenAI API. June does not care which one it is, so the default is an open source one:

- **llama.cpp** (`llama-server`). MIT license. The default.
- **Lemonade**. Apache-2.0 license. AMD's server, made for Ryzen AI machines.
- **LM Studio**. Free to use, but closed source. Still supported.
- Anything else that speaks the OpenAI API with tool calls (Ollama, vLLM).

`june setup` asks which one you use, checks that it answers, lists the models it serves and saves the address. It downloads nothing. After that, `june models` looks after the models (next section). (June can also think with Claude instead: see [claude.md](claude.md).)

What the settings in this page were checked against, and what was not run, is at the [end](#what-was-checked).

## `june models`

One command to see, choose, measure and fetch models. It works on the model server named in your config, so run `june setup` first.

| Command | What it does |
|---|---|
| `june models list` | The models the server has, which ones June uses (main and fast), each one's license, size and the memory it needs, and whether it fits this computer. Models June knows but the server does not have are listed too. |
| `june models use ID` | Checks that the server answers a chat with that model, then saves it as the main model in your config. `--fast` sets the fast model (calls and check-ins) instead. Run `june restart` after. |
| `june models test [ID ...]` | Runs five of June's own tool tasks on each model (the main and fast ones if you name none) and prints the valid tool calls, the seconds to the first word and the words per second. `--full` runs all of the tasks. The result is saved, and the phone shows it once a model has tried 10 tasks. |
| `june models pull ID` | Shows the license and the size and asks before it starts. Lemonade can fetch a model itself, so June runs `lemonade pull`. llama-server fetches a model when it starts, and LM Studio has its own window, so June prints the command to run instead. It refuses a model whose license is not on June's list of open ones (Apache-2.0 and MIT) unless you read the license and add `--accept-license`. |

The list of models, with each license, size and least memory, is one small file, [models.json](models.json). The table [below](#models-to-start-with) and the commands both read from it, and a test checks that they agree.

**Does it fit.** June reads the memory the computer has. A model "fits" when it, a cache for June's context (65,536 tokens: two chats of 32,768) and 2 GB of working space leave 8 GB for the system, June and her browser. It is "tight" when it loads but leaves less than that, and "too big" when it does not. The cache is figured from the model's own `config.json`, counting every layer as full attention, so it is a little more than most servers need. These are estimates. `june models test` measures what a machine really does.

## What June needs from a server

| June needs | Why |
|---|---|
| Tool calls | June works by calling tools: memory lookups, mail, calendar. A model that cannot call tools can chat but cannot do the work. |
| Enough context | Each chat carries June's instructions, what she remembers and the tool results. Plan for at least 32,768 tokens per chat. |
| Two chats at once | A reply, a check-in and a background job can overlap. With one slot they wait for each other. |
| Prompt caching | Most of every prompt is the same as the last one. A server that remembers it answers much sooner. |

## llama.cpp

### Install

On a Mac or Linux:

```bash
brew install llama.cpp
```

Without Homebrew, any of these work: `nix profile install nixpkgs#llama-cpp`, `conda install -c conda-forge llama.cpp`, a ready-made build from the [releases page](https://github.com/ggml-org/llama.cpp/releases), or building it yourself:

```bash
git clone https://github.com/ggml-org/llama.cpp
cd llama.cpp
cmake -B build
cmake --build build --config Release
```

The program is `build/bin/llama-server`. On a Mac it uses the GPU (Metal) by default. On Linux, add the flag for your graphics card to the first `cmake` line: `-DGGML_CUDA=ON` (NVIDIA), `-DGGML_VULKAN=1` (most others) or `-DGGML_HIP=ON` (AMD, needs ROCm; see llama.cpp's [build guide](https://github.com/ggml-org/llama.cpp/blob/master/docs/build.md) for the extra settings).

### Start it

```bash
llama-server -hf ggml-org/gpt-oss-20b-GGUF \
  --alias gpt-oss-20b \
  --jinja \
  -c 65536 -np 2 \
  --cache-reuse 256 \
  --host 0.0.0.0 --port 9931
```

The first start downloads the model (about 12 GB) from Hugging Face and keeps it. What each flag does:

| Flag | What it does |
|---|---|
| `-hf REPO` | Downloads the model from Hugging Face and runs it. Use `-m FILE` for a file you already have. |
| `--alias NAME` | The name June uses for the model. Without it the name is the file path. Put the same name in June's settings. |
| `--jinja` | Tool calls go through the model's chat template. Current llama.cpp has it on already; keep the flag so older builds work too. |
| `-c 65536` | Context size, in tokens, for the whole server. This is the total, so with `-np 2` plan for 32,768 per slot. |
| `-np 2` | Two slots: two chats at once. |
| `--cache-reuse 256` | Reuses part of an earlier prompt even when the start changed a little. Prompt caching itself is on by default (`--cache-prompt`). `-cram` sets how much memory the cache may use (default 8192 MiB). |
| `--host`, `--port` | `127.0.0.1` is the default host and only this machine can reach it. `0.0.0.0` lets other machines on your network reach it, which you need when June runs on a different machine. The default port is 9931. |

Other flags you may want: `-ngl all` (put every layer on the graphics card; the default is automatic), `-fa on` (flash attention; the default is automatic) and `--reasoning-format deepseek` (keeps the model's thinking out of its answer, in `reasoning_content`). Do not shrink the cache with `-ctk q4_0`: llama.cpp's docs warn that it can hurt tool calls.

June sends no API key to the model server yet, so do not start it with `--api-key`. Keep it on your home network or your Tailscale network, never on the open internet.

### One model per server

A `llama-server` runs one model. June has a main model and a fast one for quick jobs. With one server, give both the same name in June's settings (`june setup` does this when the server lists one model). To keep several models, llama-server also has a router mode: start it with no model and `--models-dir FOLDER` (or `--models-preset FILE`), and every model it knows shows up in `/v1/models`, loaded when a request names it. The request's model name picks the one to run. See the server [README](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md) for the details.

### Check it

```bash
curl http://localhost:9931/v1/models
```

It should list the model. While the model loads, the server answers `503`; `june setup` says so and asks you to try again.

## The order of June's prompt, and the cache

A model server keeps what it already read of the last prompt, and on the next turn it reuses only the part at the start that is exactly the same. One changed word near the top and it reads the whole prompt again, so every turn pays full price. June orders the prompt so the part that rarely changes comes first:

1. `SOUL.md`, then your instructions, then your profile (see `docs/personality.md` and the contract's "Profile and instructions").
2. The tool definitions. They are sent beside the prompt from a fixed list, always written the same way. Tools from other tool servers have their keys sorted.
3. What changes by the day, not by the minute: the date and your name, the fixed guides, what a cloud model can't see (the same for every message sent to that kind of model), and the list of skills, sorted by name.
4. What changes with the message: what the message is about, the notes June recalled for it, the steps of a skill that fits.
5. The conversation, oldest first. A turn adds to the end and leaves what came before alone.

Nothing in 1 to 3 holds a clock, a counter, an id or a random order. `tests/test_prompt_cache.py` records three turns in a row against a fake model server and checks that the start is the same, how long it is, and that nothing the message changes sits above the line. A new per-turn value in the stable part fails it.

One limit: June sends the last 20 messages of the chat. After 20, each turn drops the oldest one, so the conversation part no longer starts the same. The prompt before it still does.

**Claude.** The same line is marked for Claude's prompt cache: the system prompt goes as two text blocks with the same words, and the first, the part that stays the same, ends in a cache breakpoint.

**Check that your server's cache is being hit.** Send two messages in the same chat and look at the second answer:

- llama.cpp: the answer's `timings` has `cache_n`, the prompt tokens it reused, and `prompt_n`, the ones it read fresh. On the second turn `cache_n` should be close to the size of the prompt before your new message and `prompt_n` small. The server log shows the same as a slot's reused tokens. If `cache_n` is 0 every turn, a second client may be using the same slot (give each its own slot with `-np`), or the model was reloaded.
- Any server: the time to the first word of the second reply should be clearly shorter than the first on a long prompt (a profile and instructions make it longer). If both take about the same, the cache isn't being hit.

## Lemonade on a Ryzen AI Max machine

[Lemonade](https://github.com/lemonade-sdk/lemonade) is an open source server (Apache-2.0) that AMD sponsors. On a machine with a Ryzen AI Max chip (Strix Halo) it runs the model on the built-in graphics unit, which can use most of the machine's memory.

On Ubuntu 24.04 or newer:

```bash
sudo add-apt-repository ppa:lemonade-team/stable
sudo apt install lemonade-server
```

Other systems have a package or installer too: Arch, Debian, Fedora, a snap, and `.msi` and `.pkg` installers for Windows and macOS. See Lemonade's [install pages](https://github.com/lemonade-sdk/lemonade/tree/main/docs/guide/install).

Lemonade runs as a service named `lemond` and starts with the machine. Its address is `http://localhost:13305/v1`. Check it:

```bash
lemonade status
```

Let other machines reach it, and give it enough context:

```bash
lemonade config set host=0.0.0.0
lemonade config set ctx_size=65536
sudo systemctl restart lemond
```

Lemonade's own default for `ctx_size` is `-1`, which means "the largest context that fits in memory". That works too if you have memory to spare.

Get a model and see what it has:

```bash
lemonade pull Qwen/Qwen3-30B-A3B-GGUF:Q4_K_M
lemonade list --downloaded
```

`/v1/models` lists only models that are downloaded, and also lists embedding models; `june setup` leaves out the ones Lemonade labels as embedding or reranking models. Lemonade loads a model when June asks for it by name, so the main model and the fast one can differ.

For speed on a Ryzen AI Max machine, Lemonade's docs say to try the ROCm backend first and use Vulkan if ROCm gives trouble (`lemonade backends` lists what your machine can use, `lemonade backends install llamacpp:rocm` adds one). On Linux, the memory the graphics unit may use is set in the system: follow AMD's [Strix Halo guide](https://rocm.docs.amd.com/en/latest/how-to/system-optimization/strixhalo.html). The NPU mode that mixes the NPU and the graphics unit works on Windows only.

June sends no API key, so leave `LEMONADE_API_KEY` unset and keep the server on your own network.

## LM Studio (closed source)

[LM Studio](https://lmstudio.ai) is free to use and has a nice window for finding models, but its code is not open. June was built against it first and it still works. In LM Studio, turn on the local server (or run `lms server start`); it listens on port 1234, so June's address is `http://localhost:1234/v1`. Set a context length of at least 32,768 when you load the model. It lists every model on disk, embedding models too, and does not say which they are, so pick a chat model from the list.

Use it if you already do. A stranger setting June up with only open software should use llama.cpp or Lemonade.

## What works on each

| | llama.cpp | Lemonade | LM Studio |
|---|---|---|---|
| License | MIT | Apache-2.0 | Closed source, free to use |
| Address | `http://localhost:9931/v1` | `http://localhost:13305/v1` | `http://localhost:1234/v1` |
| Tool calls | Yes, through the chat template (`--jinja`). Works only as well as the model's template. | Yes. `tools` is documented on its chat endpoint. A request that names one function is treated as "auto". | Yes. June was built against it. |
| Images | Yes, with a projector file. `-hf` fetches it by itself when the repo has one (`--no-mmproj` turns it off). The docs call it experimental. | Yes, for models labelled `vision`, as base64 images in the chat request. | Yes for vision models (not checked for this page). |
| Models at once | One per server, or router mode | Loads by name when asked | Loads by name when asked (not checked) |
| What `/v1/models` lists | The loaded model, named by file path unless `--alias` is set. Many models in router mode. | Downloaded models only, embedding models included | Every model on disk, embedding models included |
| Speed notes | Metal on a Mac by default. On Linux build for your card (CUDA, Vulkan, ROCm). Prompt cache is on; add `--cache-reuse`. | On Ryzen AI Max: ROCm first, Vulkan as fallback. NPU mix is Windows only. | Not checked |
| Starts with the machine | No. Run it from a service you write, or by hand. | Yes, as the `lemond` service | When the app runs |

## Models to start with

Only models whose card names an open license. The license is the one on the model's own Hugging Face page, read again on 2026-12-02. "Open" here means a license such as Apache-2.0 that lets you use, change and share the model. "Download" is the size of the file named in the table. "Memory" is the least that runs the model with June's context: the download, a cache for 65,536 tokens, and 2 GB of working space, rounded up. The same numbers are in [models.json](models.json).

| Model | License | Download | Memory | Tool calls | Images | Run it with |
|---|---|---|---|---|---|---|
| [gpt-oss-20b](https://huggingface.co/openai/gpt-oss-20b) (21B, 3.6B active) | Apache-2.0 | 12.1 GB (MXFP4) | 18 GB | Yes | No | `llama-server -hf ggml-org/gpt-oss-20b-GGUF`. The best place to start on most machines. |
| [gpt-oss-120b](https://huggingface.co/openai/gpt-oss-120b) (117B, 5.1B active) | Apache-2.0 | 63.4 GB (MXFP4) | 71 GB | Yes | No | `llama-server -hf ggml-org/gpt-oss-120b-GGUF`. Needs a machine with about 80 GB, such as a Ryzen AI Max with 128 GB. |
| [Qwen3-30B-A3B](https://huggingface.co/Qwen/Qwen3-30B-A3B) (30.5B, 3.3B active) | Apache-2.0 | 18.6 GB (Q4_K_M) | 28 GB | Yes, the card says so | No | `llama-server -hf Qwen/Qwen3-30B-A3B-GGUF:Q4_K_M --jinja`. It thinks by default. |
| [Qwen3-VL-30B-A3B-Instruct](https://huggingface.co/Qwen/Qwen3-VL-30B-A3B-Instruct) (31B, "A3B") | Apache-2.0 | 19.7 GB (Q4_K_M, with the picture file) | 29 GB | The card does not say | Yes | `llama-server -hf Qwen/Qwen3-VL-30B-A3B-Instruct-GGUF:Q4_K_M`. Use it when June should read pictures. |
| [Qwen3.5-35B-A3B](https://huggingface.co/Qwen/Qwen3.5-35B-A3B) (35B, 3B active) | Apache-2.0 | Not checked | Not checked | Yes | Yes | The card is for the original weights. No Qwen GGUF of it was found on 2026-12-02. It thinks by default. |
| [Qwen3-4B-Instruct-2507](https://huggingface.co/Qwen/Qwen3-4B-Instruct-2507) (4B) | Apache-2.0 | Not checked | Not checked | Yes | No | Small and quick, for a machine without much memory or as the fast model. No GGUF from Qwen was found on 2026-12-02. |
| [Mistral-Small-3.2-24B-Instruct-2506](https://huggingface.co/mistralai/Mistral-Small-3.2-24B-Instruct-2506) (24B) | Apache-2.0 | Not checked | Not checked | Yes | Yes | The official repo has the original weights only, and no GGUF from Mistral was found on 2026-12-02. |

Notes:

- **Not on the list:** Google's Gemma 3. Its card says "License: gemma", Google's own terms with a prohibited use policy, and the files are gated. That is not an open license in the sense above. Newer Gemma releases were not read.
- **Newer models exist.** On Hugging Face, Qwen has released versions 3.6 and 3.8 and Mistral has a newer Small, after the ones above. Their cards were not read for this page. Read the license on a card before you add a model to the list.
- Take quantized files from the model's own organization or from `ggml-org` when you can. For other uploaders, read the license on their page too.
- A model that is not on this list can work. Whether it calls tools well is the thing to test; ask June something that needs her memory and watch whether she uses it.

To use a model, start the server with it, then run `june models use ID`. (`june setup` can pick it too.) The two names go under `[machines.gpu]` in `config/june.local.toml` as `main_model` and `fast_model`.

## June and the model on one machine

`june setup` has a choice for running the model server and June on the same computer: "A model on this computer, with June on the same machine". It:

- reads the computer's memory and says which model on the list to start with (the biggest that fits with room to spare, up to gpt-oss-120b; a small machine gets gpt-oss-20b);
- prints the exact `llama-server` line for it, with the context sized to the memory (at most 131,072 tokens, and never less than the 32,768 per chat June needs; with room for only one chat it starts one slot) and `--host 127.0.0.1`, so only this computer can reach the model;
- saves `http://127.0.0.1:9931/v1` (or Lemonade's address) and the model names. It downloads and starts nothing.

What will be slow: the model and June share the computer's memory and processor. A long answer, a big mail job and June's browser can slow each other down, and the first answer after a restart waits while the model loads. If both matter at once, a second machine for the model is faster; `june setup` has that choice too.

## Two reference machines

These are two computers that should run June well on their own. **No speed below has been measured**: nobody ran June on either machine while this page was written. Every speed is "to be measured". To fill it in, set the machine up as below and run `june models test` on it (add `--full` for all of the tasks). It prints the valid tool calls, the seconds to the first word and the words per second, and keeps the result so the phone can show it.

### A mini PC with a Ryzen AI Max chip and 128 GB

A small box with a Ryzen AI Max+ 395 and 128 GB of memory, running Ubuntu 24.04 or newer. The processor, the graphics unit and the model share the memory, so a model of 70 GB runs in it. Install:

1. [Lemonade](https://github.com/lemonade-sdk/lemonade), as described in the Lemonade section above (the `ppa:lemonade-team/stable` package), then `lemonade config set ctx_size=65536` and a restart of `lemond`.
2. June, with the one-line installer, and `june setup`: pick "A model on this computer", then Lemonade.
3. Turn off sleep in the system's power settings. June shows the machine as asleep in the app when it goes quiet.

Start with **gpt-oss-120b** as the main model (71 GB with June's context, so 128 GB leaves room). With gpt-oss-20b (18 GB) as the fast model, both fit at once, since Lemonade loads a model when June asks for it by name:

```bash
lemonade pull ggml-org/gpt-oss-120b-GGUF:MXFP4
lemonade pull ggml-org/gpt-oss-20b-GGUF:MXFP4
june models use gpt-oss-120b
june models use gpt-oss-20b --fast
```

Not checked: the Lemonade names above follow the file names in those repos (`gpt-oss-120b-MXFP4.gguf`), and were not run. `june models list` shows the name Lemonade gave each model. On Linux the graphics unit may use only part of the memory unless the system is set up for it (AMD's [Strix Halo guide](https://rocm.docs.amd.com/en/latest/how-to/system-optimization/strixhalo.html)); if the BIOS sets memory aside for graphics, `june models list` shows less memory than the box has.

| Model | First word | Words per second | Tasks done |
|---|---|---|---|
| gpt-oss-120b | to be measured | to be measured | to be measured |
| gpt-oss-20b | to be measured | to be measured | to be measured |

### A Mac with 64 GB of memory or more

Any Apple silicon Mac with 64 GB or more, running macOS. The graphics unit shares the memory and llama.cpp uses it (Metal) with no flags. Install:

```bash
brew install llama.cpp
```

Then June with the one-line installer, and `june setup`: pick "A model on this computer", then llama.cpp. Setup prints the `llama-server` line to run. Turn off sleep in System Settings, under Energy, or June cannot think while the lid is shut or the screen is off.

Start with **gpt-oss-20b**. It needs 18 GB with June's context, which leaves a lot of room, and it was the model June's docs started with before this page. A 64 GB Mac cannot run gpt-oss-120b (71 GB); a Mac with 96 GB or more can. Qwen3-30B-A3B (28 GB) is the next one to try. llama-server runs one model, so main and fast are the same until you start a second server on another port.

Not checked: how much of the memory macOS lets the graphics unit use. If llama-server cannot load a model that `june models list` says fits, look at llama.cpp's [build guide](https://github.com/ggml-org/llama.cpp/blob/master/docs/build.md) and the server README for the Mac limit.

| Model | First word | Words per second | Tasks done |
|---|---|---|---|
| gpt-oss-20b | to be measured | to be measured | to be measured |
| Qwen3-30B-A3B | to be measured | to be measured | to be measured |

## What the app shows

`GET /status` (see [api.md](../../docs/api.md), "The box", from contract 0.11) says which machine at home is down, and how fast each model is. A machine is `asleep` only when nothing came back at all (a time-out, not a refusal), it answered before, and it has been quiet for two minutes and for no more than two weeks. A machine that is awake with the model server stopped refuses at once, so it shows as down and not asleep. `since` is the last time it answered. The speeds are the bake-off's: the last seven days of the nightly run and of `june models test`, on June's scripted tool tasks. They are not measured on your own chats yet, and a model shows no speed until it has tried 10 tasks.

## What was checked

Read on 2026-12-02, against the pages themselves and not from memory: llama.cpp's server README (flags, defaults, port 9931, `/v1/models`, router mode) and install and build guides; Lemonade's README, install pages, configuration and API pages (port 13305, `/v1`, `ctx_size`, `lemonade` commands, `/v1/models`); each model's Hugging Face card (license, size, tool calls, images).

Added on 2026-12-02: each model's license, read again from its Hugging Face card data; the size of each GGUF file from the repo's file list; each model's `config.json` for the cache estimate (layers, key-value heads, head size). Lemonade's `lemonade pull` usage was read from its CLI page.

Not run: no model runtime was started to write this page, and nothing was downloaded. The commands above are copied from those docs and were not tried on a real machine. Not checked: the `lemonade config set` lines follow the docs' own example (`port=9000`), not an example for `ctx_size` or `host`; LM Studio's current behavior (this page repeats what June's earlier setup assumed), which Lemonade model names exist for the models above, and whether the models marked "Not checked" have a GGUF file you can trust. If something here is wrong on your machine, please open an issue.
