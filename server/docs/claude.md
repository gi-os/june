# June on Claude

June can use Claude through the Anthropic API in two ways.

- **As her whole brain**, for a home without a GPU box: `[brain] provider = "claude"`.
- **As the cloud agent** next to a model at home: leave `provider = "local"` and give June a key. The `claude` and `claude_hard` agents in Desk become ready, and chat can use them with `agent: "claude"` or `"auto"` (with the same questions as before).

## Set it up

```toml
[brain]
provider = "claude"                  # "local" is the model in [machines.gpu]

[claude]
api_key_file = "claude.key"          # a file that holds only the key
api_key_env = "ANTHROPIC_API_KEY"    # used when api_key_file is empty
default_model = "claude-opus-5-5"    # chat and Desk
hard_model = "claude-fable-5-2"      # the "Claude (hard tasks)" agent
fast_model = "claude-haiku-5-5"      # calls and check-ins
```

The key never goes in the config file. Put it in a file by itself and make it private:

```bash
chmod 600 data/claude.key
```

A relative path is under `data_dir`. June refuses a key file that other users can read, and says so in the app and in `june-server check`. The file wins over the environment variable. A fixed file counts at once, with no restart.

## What runs where

| | `provider = "local"` | `provider = "claude"` |
|---|---|---|
| Chat with no `agent` | the model at home | Claude |
| Chat `agent: "claude"` | Claude (a question first with `auto`) | Claude |
| Calls | the fast model at home | `fast_model` |
| Check-ins and day lines | the model at home | `fast_model` |
| Desk `local`, `local_fast` | ready with a GPU box | not ready |
| Desk `claude`, `claude_hard` | ready with a key | ready with a key |

`GET /status` says which with `brain` (`where` and `model`). On a Claude server `cloud` in the privacy settings is always `allowed`, and setting it to `never` is `409`, because there is no other model to answer.

## What never goes to Claude

Whatever is in `never_send` stays home, always: meetings are in it by default (their notes, transcripts and titles), and taking them out asks with Face ID. The audio of a recording stays home whatever the list says. On a cloud brain June:

- leaves out the wiki facts that came from those categories, and a page's summary when one of its facts was left out. A page with nothing left is left out whole, in the prompt, in her lookups and in what the app is told she used. A person page whose summary reads like a contact (a birthday, an employer) counts as contacts even if it was brought in before pages were marked, unless you wrote the summary. A fact June noted goes to Claude only if Claude was answering when she noted it (in chat or in a Desk task; kept across restarts, and for any age of chat);
- leaves out the matching parts of check-ins and day lines (calendar, reminders, birthdays, photos, places, and Desk results from the model at home), and says nothing about them instead of saying "nothing";
- reads only the conversation Claude took part in. What the model at home said, and the messages it answered, stay out. A chat can open with June's own message (a check-in): it is kept, with a short note in place of the turn the API wants first;
- keeps a space home when its own `cloud` rule isn't `allowed` (the work space, once meetings come from a notes service): it is left out like a `never_send` category, and Claude is told it can't see it. On a Claude server `ask` keeps it home too, since nobody is asked there;
- tells Claude what it can't see, so June says "can't see that one here" instead of guessing;
- sends a picture only when you picked it for that message, once, and never recordings.

What you type goes to Claude when the message goes there: that is the question `auto` asks.

Claude reads the skills that came with June and the ones it saved itself; a skill saved while the model at home answered stays home. A line for a day is kept against what Claude was allowed to see, so it is written again when that changes. What is private is decided for the model that will be sent to, in one lookup: a key file that goes away halfway sends nothing. A Desk task on Claude that waits for an OK stops, with a plain message, if your settings get stricter meanwhile (the cloud turned off, or more kept home). On a Claude server the saved `cloud` setting from a model at home is left as it was, so going back to a model at home doesn't turn a "never" into "allowed".

## How it talks to Claude

- The official `anthropic` SDK, streamed, with adaptive thinking (the newest Opus and Fable always think, so quiet means low effort; Haiku and Sonnet 5.5 can turn it off for calls).
- Thinking blocks go back unchanged during a tool round.
- Tools stream their input as it is written. The API no longer checks it then, so June checks each input against the tool's schema first. An input cut off at `max_tokens`, one that doesn't fit, and any answer whose stream ended before its stop event never runs.
- A refusal asks the API for a fallback model. Only the official API address gets these two fields: a proxy in front of it may refuse them.
- Errors are short and plain ("Claude didn't accept the API key."). The key is never in a log or in an error.

Tests run against a small fake Anthropic server (`server/tests/fake_anthropic.py`), so they never need a key.
