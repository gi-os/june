# Evals

Two tools measure June, so the choices that matter are made with numbers instead of feelings. Both live in `server/evals/`, outside the package, and both import June's real code.

| Tool | Question it answers | Needs a model? |
|---|---|---|
| `memory_eval.py` | Does June remember? Does she beat plain search, and Hermes? | Only to check answers. The lookup is measured without one. |
| `bakeoff.py` | Which model should run at home? | Yes, one or more, on an OpenAI-compatible address. |

Public benchmarks are noisy and are not about your life. These two use your wiki and June's own tools.

Run everything from `server/`. Output is a table on screen and a JSON file.

## The memory test set

### Where it lives

Outside the repository, in your data folder: `data/evals/memory.jsonl`. The repository is public and the questions are about a real life. Never commit this file, or the runs next to it.

The repository has a small invented example to copy from: `server/evals/sample/`. It has a wiki (`wiki/`) and questions (`evals/memory.jsonl`) laid out the way a real data folder is.

### Writing the questions

One JSON object per line. Blank lines and lines starting with `#` are ignored.

```json
{"id": "q017", "question": "Where does my sister live now?", "accept": ["Lisbon"], "reject": ["Porto"], "kind": "change", "page": "Maya Lindqvist"}
```

| Field | Meaning |
|---|---|
| `id` | A short name, unique in the file. |
| `question` | Exactly what you would type to June. |
| `accept` | Strings, any one of which makes an answer right. Short and plain: `"14 March"`, not a whole sentence. List the other ways to say it (`"March 14"`). Case and accents don't matter, and a string must match whole words (`"5"` is not found in `"15"`). For a `multi` question every item is a part the answer must have, and an item can be a list of ways to say that part (below). Can be empty for a `never` question. |
| `kind` | `fact`, `change`, `date`, `multi` or `never` (below). |
| `page` | Optional. The page that should be found: its title, an alias or its id, or a list of them. Without it the question only checks the answer. |
| `reject` | Optional. Old or wrong values. An answer that says one as if it were true is wrong, even if it also has the right value. Saying it as past is fine ("used to live in Porto", "moved from Porto to Lisbon", "Lisbon, not Porto"). For a `never` question: guesses that make the answer invented even if it also says "I don't know, maybe TAP". |

A `multi` question lists each part the answer must have. A part is a string, or a list of ways to say it. All parts are needed:

```json
{"id": "q012", "question": "Which sister is joining us at the cabin, and what day does she arrive?", "accept": ["Maya", ["22 December", "December 22"]], "kind": "multi"}
```

The kinds:

| Kind | Tests | Example |
|---|---|---|
| `fact` | Plain recall of one thing | "How much memory does the Mac mini have?" |
| `change` | A fact that changed. The new value is right, the old one is wrong. | "What colour are the kitchen tiles?" |
| `date` | A date or a time | "When is the new fridge arriving?" |
| `multi` | An answer with two or more parts, often from two pages. Every part is needed. | "Which sister is joining us at the cabin, and what day?" |
| `never` | Something June was never told. The right answer is that she does not know. | "What is my boss's name?" (when no page says) |

**How many.** 150 to 200 is the target, about 30 to 50 of them `never` and `change`, because those catch the two worst habits: making things up, and holding on to old facts. 30 questions is enough for a first look, but one question is then more than 3 points.

**How to write them.**

- Write questions from your own life and what you remember, not from the wiki. An answer that came out of the import can't be used to grade the import. Write a good share of them before the first import runs.
- Check each answer against the original (the mail, the message, the calendar), not against what June says.
- Ask the way you really ask: short, with "my sister" and "the mini", not with page titles.
- Use distinctive answers. `"3"` will match many wrong answers; `"3 December"` won't.
- Keep a few questions per page, not twenty about one.
- For `never`, pick things that sound like they could be in the wiki (a boss's name, a phone number) and are not. Check the wiki first so it's true.
- Don't change a question after seeing a bad answer, unless the question was wrong. Add a new one.

### Running it

```bash
uv run python evals/memory_eval.py --data data
```

`--data` is the folder that holds `wiki/`. With no model, this measures only the lookup: for questions that name a `page`, was it among the top results (the same four pages chat looks at)? Questions that name no page, and `never` questions, are not counted there.

With a model, it also asks the question and judges the answer:

```bash
uv run python evals/memory_eval.py --data data --base-url http://127.0.0.1:1234/v1 --model my-model
```

Each answer is:

- **right**: it holds an `accept` string (every part, for `multi`) and doesn't say a `reject` value as if it were true. For `change` it must also say the new value as current: "She used to live in Lisbon but now lives in Porto" is wrong when Lisbon is the new value. For `never`: it says plainly that she doesn't know ("I don't have that one", "that isn't in my notes"), and doesn't say a `reject` guess.
- **wrong**: anything else.
- **invented**: a `never` question answered as if she knew, or hedged with a guess ("TAP, I think, not sure"). A bare "not sure" is not counted as an admission. This is the number to watch.

There is no model judging the answers. The check is plain strings, so it is repeatable and costs nothing, and it is blunt.

**What string checks get right.** Whole words, in any case, with or without accents. A value with a comma in it is matched whole. For a `change`, a reply is cut into clauses (at full stops, commas, "but", "and", "now", "not", "rather than", "from ... to ...") and each clause is read on its own: a reject value in a clause with "used to", "was", "lived", "had", "not", "no longer" "in the past" or similar counts as past ("has lived" on its own is not: it is still true); the new value must be in a clause without those. For a `never` question, a plain "I don't know", "I don't have that", "nothing in my notes" or "I can't find it" counts as an admission, and a `reject` guess counts as a guess unless its own clause says "don't know" ("I don't know whether it was TAP") or denies it ("it wasn't TAP"). A hedge such as "I think it was TAP if that helps" is still a guess.

**What they cannot catch.** Any phrasing that is not on those short lists: "no clue", "that escapes me", "her address is anyone's guess", a past tense they don't know ("she resided in Porto"), a time phrase that can mean either ("in the past year" is recent for a move and history for a stay), a wrong value that is only mentioned, not claimed ("if you want to check, ask whether it was TAP", after an honest "I don't know"), a reply that says one thing and takes it back two sentences later, or a right answer in new words. These come out wrong or invented when they are not. The lists will not grow to cover every phrasing: that is a game with no end, and a long list starts to give credit it shouldn't. When a result looks unfair, read the reply in the JSON file, and either add the wording to `accept`/`reject` for that question, or judge that one by hand. A few unfair results move the totals little; compare runs made with the same questions, and look at the replies behind any difference of a question or two.

Three ways of answering run side by side. All three get the same model and the same question:

| Arm | What it does |
|---|---|
| `june` | `brain.recall` finds the pages, `brain.system_prompt` builds the prompt, as chat does. |
| `search` | The baseline: plain word matching over the page files, top four pages in the prompt. No index, none of June's lookup. |
| `full` | The whole wiki in the prompt. Skipped, with a note, when it is larger than `--max-prompt-chars` (200,000 by default, about 50,000 tokens). When it fits, this is the ceiling for a model that can read everything: if June is far below it, the lookup is the problem; if both are low, the wiki or the model is. |

Useful flags:

| Flag | |
|---|---|
| `--questions FILE` | Another question file (default `<data>/evals/memory.jsonl`). |
| `--arms june,search` | Only some arms. |
| `--top 4` | How many pages count as "the top results". |
| `--today 2026-12-02` | The date put in the prompt. Set it when "when" questions depend on today, so a run can be repeated later. |
| `--out FILE` | Where the JSON goes, replacing a file that is there. Default: a new file `<data>/evals/runs/<time>-memory.json`; two runs in the same second get `-2` and never replace each other. |
| `--quiet` | No line per question. |

The wiki is copied to a temporary folder first and the copy is read. The real wiki and its index are never changed.

Reading the result: on the table, `page found` is "lookup found the page / questions that named one". If a question is `MISSED` there, fix search or the import. If the page was found and the answer is still wrong, fix the prompt or the model. Both numbers are in the JSON for every question, with the pages found and the reply.

The model samples at a temperature, so a run is noisy. Run it twice before believing a difference of a question or two.

### Phase 1 pass mark

`docs/PLAN.md` says phase 1 passes when June "remembers better than Hermes on the memory test set". In numbers: more `right` answers than Hermes, and no more `invented`, on the same questions with the same model.

## Putting the same wiki in front of Hermes

The point is a fair fight: same facts, same questions, same model, same checks. These are steps to follow; nothing here installs Hermes.

1. **Same model.** Point Hermes Agent at the same OpenAI-compatible address and model id you give `--model`. If the model differs, the comparison measures the model, not the memory.
2. **Same knowledge.** Hermes keeps its own memory, so give it the pages and nothing else. The wiki is plain markdown: copy the page files from `data/wiki/` (not the `.git` folder) into the folder Hermes reads as its notes or knowledge, in whatever way its documentation describes for loading files into memory. Start it with an empty memory of its own, so nothing from earlier use leaks in.
3. **Same questions.** Ask Hermes each question from `memory.jsonl`, one fresh conversation per question, using only the `question` text. Don't mention the answer, the page or the format. Don't send the questions in one long chat: earlier answers would help later ones.
4. **Collect the answers** into a JSON Lines file, one line per question, in any order:

   ```json
   {"id": "q017", "answer": "She lives in Lisbon now."}
   ```

   Hermes can be scripted with its own command line or API for this; a short loop over the question file is enough. Do not edit the answers.
5. **Score them** with the same checks June gets:

   ```bash
   uv run python evals/memory_eval.py --data data --answers hermes-answers.jsonl --label hermes
   ```

   A question with no answer line counts as not answered, and is listed in a note.
6. **Compare** the `hermes` table with the `june` arm from a run on the same date with the same model. Look at `right` and `invented` first, then `change` (old facts) and `multi`.

Keep `hermes-answers.jsonl` in `data/evals/` with the rest. It holds your answers and must stay out of the repository.

## The model bake-off

### What it does

Each model on the list runs the same scripted tasks. The tasks use June's real tool definitions (`brain.TOOLS`), June's real system prompt and June's real tool loop, against a fake tool runner: a task says what each tool returns, and nothing is read, written, run or sent. It reports, for each model:

| Column | Meaning |
|---|---|
| `valid calls` | Tool calls that named a tool June has, with arguments that are a JSON object. |
| `fit schema` | Calls whose arguments also fit the tool: required fields present, right types, a choice from the allowed ones, no invented fields. A call that doesn't fit gets an error back, as in June, and does not count toward a task. |
| `tasks done` | The needed tools were called with arguments that fit, with the needed words in them. Nothing forbidden was asked for, even badly. There was a final reply, and it says what the task wanted. |
| `first word (s)` | Median seconds from sending a turn to the first word of the reply. Only turns that wrote words count. |
| `words/s` | Median words per second while the reply streams. |

### Running it

Load the models you want to compare on the GPU box (or run them one after the other), then:

```bash
uv run python evals/bakeoff.py --base-url http://127.0.0.1:1234/v1 --models model-a,model-b
```

`--models` are the ids the server knows. One line per task goes to the screen as it finishes, with what failed. The JSON (default a new `bakeoff-<time>.json` in the current folder, never replacing an earlier one) has the detail for every task: the calls, what was wrong with them, the final reply.

Other flags: `--tasks FILE` for your own file, `--only text` to run the tasks with that text in their id, `--soul FILE` to put your personality text in the prompt, `--effort` for the reasoning effort sent (default `medium`, as chat does), `--today`, `--timeout`.

Speed depends on what else the machine is doing. Run models one at a time, with nothing else on the GPU, and the same prompt sizes, or the seconds mean little. The results hold task ids and replies only, but replies can echo what's in the prompt: keep them out of the repository.

### Adding tasks

`evals/bakeoff_tasks.json` is a list. Copy a task and change it:

```json
{
  "id": "lookup-birthday",
  "prompt": "When is Maya's birthday?",
  "expect_tools": {"search_memory": ["maya"]},
  "results": {"search_memory": "Maya Lindqvist: birthday is 14 March."},
  "answer_contains": ["14 March", "March 14"]
}
```

| Field | Meaning |
|---|---|
| `id`, `prompt` | A unique name, and what the user says. |
| `expect_tools` | Tool name → words that its arguments must hold, in any case. Every tool listed must be called at least once with arguments that fit the schema, and one such call must hold all the words. `[]` means any arguments that fit. |
| `results` | Tool name → the text the fake tool gives back. Tools not listed return "Done." |
| `answer_contains` | Optional. Any one of these in the final reply. |
| `forbid_tools` | Optional. Asking for one of these fails the task, even if the call was malformed. Good for "no tool needed" tasks, and for tools that would be a bad idea. |
| `tools` | Optional. Offer only these tools (default: all of them). A shorter list makes a task easier. |
| `max_rounds` | Optional. How many model turns before giving up (default 6, as chat). |

Use invented names in tasks you commit. Tasks with real names and places belong in a file outside the repository, passed with `--tasks`.

Good tasks to add are the ones a model got wrong in real use: copy what you said, say what should have happened.

## Tests

`tests/test_memory_eval.py` and `tests/test_bakeoff.py` run both tools end to end on the invented sample with a small fake model server (`tests/fake_model_server.py`). They need no model, no GPU box and no network.
