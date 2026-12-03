"""The commands: ``uv run python evals/train_experiment <command> --help``."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

from . import check, dataset, memory_mode, serving, train, vault


def _settings(args):
    from june_server.config import find_config, load_settings

    return load_settings(args.config or find_config())


def _data(args) -> Path:
    if args.data:
        return Path(args.data).expanduser()
    here = str(Path(__file__).resolve().parents[1])
    if here not in sys.path:
        sys.path.insert(0, here)
    import nightly

    return nightly.data_folder(_settings(args).server.data_dir)


def _home(args) -> Path:
    return Path(args.addon_home).expanduser() if args.addon_home else _data(args)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="train_experiment", description="The weight-training experiment. Read server/docs/train-experiment.md first.")
    commands = parser.add_subparsers(dest="command", required=True)

    def common(p, *, home=False, data=False):
        p.add_argument("--config", type=Path, help="June's config file (default: the one June finds)")
        if data:
            p.add_argument("--data", type=Path, help="June's data folder (default: the config's data_dir)")
        if home:
            p.add_argument("--home", dest="addon_home", type=Path, help="the folder that holds the add-on: train/ and secrets/ (default: --data)")

    p = commands.add_parser("build-set", help="write the training set from the owner's own words")
    common(p, data=True)
    p.add_argument("--out", type=Path, help="a new folder outside every git checkout (default: <data>/train/sets/<time>)")
    p.add_argument("--skip", default="", help=f"leave out sources, comma separated ({', '.join(dataset.SOURCES)})")
    p.add_argument("--dry-run", action="store_true", help="only print the counts (the memory mode asks no model)")
    p.add_argument("--mode", choices=("style", "memory"), default="style", help="style: your own words. memory: questions and answers from wiki facts (needs the home model)")
    p.add_argument("--base-url", help="memory mode: your home model's OpenAI address (default: [machines.gpu] base_url). A cloud address is refused")
    p.add_argument("--model", help="memory mode: the model that writes the examples (default: [machines.gpu] main_model)")
    p.add_argument("--timeout", type=float, default=300.0)

    p = commands.add_parser("train", help="train the add-on with the recipe in a config file")
    p.add_argument("--config", type=Path, help="the train config (see train.example.toml)")
    p.add_argument("--allow-unlisted", action="store_true", help="allow a base model that models.md does not list (a throwaway test)")
    p.add_argument("--finish", type=Path, help="instead of training: after converting by hand to <folder>/addon.gguf, record the file so it can be sealed. Give the folder `train` made (--config is then not needed)")

    p = commands.add_parser("seal", help="encrypt the trained add-on file and remove the plain one")
    common(p, home=True, data=True)
    p.add_argument("--addon", type=Path, required=True, help="the adapter .gguf file")
    p.add_argument("--base-model", required=True, help="the base model it was trained on")
    p.add_argument("--manifest", type=Path, help="the training set's manifest.json (its hash is kept with the add-on; needed for the memory add-on)")
    p.add_argument("--result", type=Path, help="the training record (default: train-result.json beside the add-on). Needed with --manifest: sealing checks it names this file and this set")
    p.add_argument("--name", choices=vault.NAMES, default=vault.DEFAULT, help="which add-on this is (default: style)")

    p = commands.add_parser("serve", help="start llama-server with the add-on loaded and off, and watch the switch")
    common(p, home=True, data=True)
    p.add_argument("--poll", type=float, default=2.0)
    p.add_argument("server_command", nargs=argparse.REMAINDER, help="after --: the llama-server command")

    p = commands.add_parser("check", help="run the memory eval, the bake-off and the safety run with and without the add-on")
    common(p, data=True)
    p.add_argument("--base-url", help="the model server's OpenAI address (default: [machines.gpu] base_url)")
    p.add_argument("--model", help="the model's name (default: [machines.gpu] main_model)")
    p.add_argument("--questions", type=Path, help="the memory question file (default: <data>/evals/memory.jsonl)")
    p.add_argument("--repeats", type=int, default=check.REPEATS, help="runs per setting for the memory eval and bake-off")
    p.add_argument("--injection-repeats", type=int, default=1)
    p.add_argument("--require-memory", action="store_true", help="fail when there is no question file")
    p.add_argument("--timeout", type=float, default=300.0)
    p.add_argument("--name", choices=vault.NAMES, default=vault.DEFAULT, help="which add-on to check (default: style)")
    p.add_argument("--manifest", type=Path, help="memory add-on: the manifest.json of the set it was trained on, to see whether the wiki has moved on")
    p.add_argument("--injection-only", help="run only the safety cases with this text in their id (a quick try: the result says it is partial)")

    p = commands.add_parser("off", help="the switch: turn the add-on off now and remove it")
    common(p, home=True, data=True)
    p.add_argument("--server", help="the model server's address, to turn it off there at once")
    p.add_argument("--name", choices=(*vault.NAMES, "all"), default="all", help="which add-on (default: all of them)")

    p = commands.add_parser("status", help="say where the add-ons are")
    common(p, home=True, data=True)
    p.add_argument("--server", help="the model server's address")
    p.add_argument("--manifest", type=Path, help="the memory set's manifest.json: say whether the memory add-on is stale")
    args = parser.parse_args(argv)
    if args.command == "serve" and args.server_command and args.server_command[0] == "--":
        args.server_command = args.server_command[1:]
    return args


def cmd_build_set(args) -> int:
    data = _data(args)
    skip = tuple(name for name in args.skip.split(",") if name)
    try:
        if args.mode == "memory":
            return build_memory_set(args, data)
        if args.dry_run:
            manifest = dataset.dry_run(data, skip=skip)
            print(dataset.render_manifest(manifest))
            return 0
        out = args.out or data / "train" / "sets" / dt.datetime.now().strftime("%Y-%m-%dT%H%M%S")
        manifest = dataset.write_set(data, out, skip=skip)
    except (dataset.Refused, memory_mode.NotHome) as why:
        print(f"Not written: {why}", file=sys.stderr)
        return 2
    print(dataset.render_manifest(manifest))
    print(f"Written to {out}")
    return 0


def build_memory_set(args, data: Path) -> int:
    if args.skip:
        print("Not written: --skip is for the style set. The memory set is made only of wiki facts.", file=sys.stderr)
        return 2
    if args.dry_run:
        found = memory_mode.dry_run(data)
        left = {k: v for k, v in found["facts_left_out"].items() if v}
        print(f"{found['facts_usable']} of {found['facts_considered']} wiki facts could be used")
        print("left out: " + (", ".join(f"{k} {v}" for k, v in left.items()) or "none"))
        print(f"never_send: {', '.join(found['never_send']) or 'nothing'}")
        return 0
    settings = _settings(args) if not (args.base_url and args.model) else None
    base_url = args.base_url or settings.gpu.base_url
    model = args.model or settings.gpu.main_model
    configured = settings.gpu.base_url if settings else ""
    if not base_url:
        print("No model address: pass --base-url or set [machines.gpu] base_url.", file=sys.stderr)
        return 2
    generate = memory_mode.home_generator(base_url, model, configured=configured, timeout=args.timeout)
    out = args.out or data / "train" / "sets" / (dt.datetime.now().strftime("%Y-%m-%dT%H%M%S") + "-memory")
    here = str(Path(__file__).resolve().parents[1])
    if here not in sys.path:
        sys.path.insert(0, here)
    import nightly

    with nightly.NetworkGuard(base_url):  # the facts go to the home model and nowhere else
        manifest = memory_mode.write_set(data, out, generate)
    print(memory_mode.render_manifest(manifest))
    print(f"Written to {out}")
    return 0


def cmd_train(args) -> int:
    try:
        if args.finish:
            result = train.finish(args.finish)
        elif args.config:
            result = train.train(args.config, allow_unlisted=args.allow_unlisted)
        else:
            print("Not trained: give --config (or --finish FOLDER).", file=sys.stderr)
            return 2
    except (train.TrainError, ImportError) as why:
        print(f"Not trained: {why}", file=sys.stderr)
        return 2
    print(json.dumps({k: v for k, v in result.items() if k != "versions"}, indent=2))
    return 0


def cmd_seal(args) -> int:
    home = _home(args)
    set_hash = ""
    if args.manifest:
        try:
            saved = json.loads(args.manifest.read_text(encoding="utf-8"))
            set_hash = saved["set_hash"]
        except (OSError, ValueError, KeyError):
            print("Not sealed: the manifest can't be read.", file=sys.stderr)
            return 2
        if (saved.get("mode") == "memory") != (args.name == "memory"):
            print(f"Not sealed: that manifest is for the {saved.get('mode', 'style')} set, and this is the {args.name} add-on.", file=sys.stderr)
            return 2
    elif args.name == "memory":
        print("Not sealed: the memory add-on needs --manifest (the memory set's manifest.json), so a check can tell which set it was trained on.", file=sys.stderr)
        return 2
    if args.manifest:  # the weights and the manifest must be a pair: the record training wrote names both
        try:
            train.verify_provenance(args.addon, saved, args.result or args.addon.parent / "train-result.json", args.name)
        except train.TrainError as why:
            print(f"Not sealed: {why}", file=sys.stderr)
            return 2
    try:
        target = vault.seal(home, args.addon, base_model=args.base_model, set_hash=set_hash, name=args.name)
    except vault.VaultError as why:
        print(f"Not sealed: {why}", file=sys.stderr)
        return 2
    print(f"Sealed as {target.name}. The plain file is removed. Keep the key file in {vault.key_path(home).parent.name}/ safe: without it the add-on can't be opened.")
    print("Other plain copies of the same weights may be next to it (the trained folder's mlx-adapter/ and peft/): delete that whole folder.")
    return 0


def cmd_serve(args) -> int:
    return serving.serve(_home(args), args.server_command, poll=args.poll)


def cmd_check(args) -> int:
    settings = _settings(args) if (not args.base_url or not args.model or not args.data) else None
    base_url = args.base_url or settings.gpu.base_url
    model = args.model or settings.gpu.main_model
    if not base_url:
        print("No model address: pass --base-url or set [machines.gpu] base_url.", file=sys.stderr)
        return 2
    data = _data(args)
    stale = None
    if args.name == "memory":
        if not args.manifest:
            print("Not checked: the memory add-on needs --manifest, the manifest.json of the set it was trained on.", file=sys.stderr)
            return 2
        try:
            saved = json.loads(args.manifest.read_text(encoding="utf-8"))
            if saved.get("mode") != "memory" or not saved.get("set_hash"):
                print("Not checked: that manifest is not a memory set's. Give the manifest.json of the memory set the add-on was trained on.", file=sys.stderr)
                return 2
            stale = memory_mode.stale(data, saved)
        except (OSError, ValueError):
            print("Not checked: the manifest can't be read.", file=sys.stderr)
            return 2
    questions = args.questions or data / "evals" / "memory.jsonl"
    suites = check.Suites(data, questions if questions.is_file() else None, timeout=args.timeout, only=args.injection_only)
    try:
        with suites.nightly.NetworkGuard(base_url):  # hostile text never gets a connection but the model's
            result = check.run_check(
                base_url, model, suites, name=args.name, repeats=args.repeats, injection_repeats=args.injection_repeats,
                require_memory=args.require_memory, stale_problems=stale, manifest_hash=saved.get("set_hash") if args.name == "memory" else None, say=lambda t: print(t, file=sys.stderr),
            )
    except serving.ServerError as why:
        print(f"Not checked: {why}", file=sys.stderr)
        return 2
    path = check.write_report(data / "train" / "checks", result)
    print(check.summarize(result))
    print(f"Written to {path}")
    return 0 if result["verdict"]["kept"] else 1


def cmd_off(args) -> int:
    names = vault.NAMES if args.name == "all" else (args.name,)
    done = serving.off(_home(args), args.server, names=names)
    for part, said in done.items():
        print(f"{part}: {said}")
    return 1 if any(said.startswith("not reached") for said in done.values()) else 0


def cmd_status(args) -> int:
    home = _home(args)
    print(json.dumps({name: vault.status(home, name) for name in vault.NAMES}, indent=2))
    if args.manifest:
        try:
            problems = memory_mode.stale(_data(args), json.loads(args.manifest.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            print("memory add-on: the manifest can't be read")
        else:
            print("memory add-on matches the wiki" if not problems else f"memory add-on is STALE: {len(problems)} facts changed ({'; '.join(problems[:3])})")
    if args.server:
        try:
            control = serving.LoraControl(args.server)
            print("server add-ons:", {a.get("path", "?").replace("\\", "/").rsplit("/", 1)[-1]: a.get("scale") for a in control.adapters()})
        except serving.ServerError as why:
            print(f"server: {why}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    return {"build-set": cmd_build_set, "train": cmd_train, "seal": cmd_seal, "serve": cmd_serve, "check": cmd_check, "off": cmd_off, "status": cmd_status}[args.command](args)
