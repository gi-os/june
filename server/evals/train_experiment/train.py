"""One command, one config file, fixed seeds: train the LoRA add-on on the training set.

    uv run python evals/train_experiment train --config train.toml

Backends (``[model] backend``):

- ``mlx``: mlx-lm's LoRA trainer on a Mac with Apple silicon and 64 GB or more. The working path. Needs
  ``mlx-lm[train]`` in the Python that runs this (``uv run --with "mlx-lm[train]" ...``). The adapter it writes
  is converted to PEFT form (``convert.py``) and, when ``llama_cpp`` names a llama.cpp checkout, to the GGUF
  file llama-server loads.
- ``peft``: Hugging Face PEFT and TRL in bf16 (``recipes/peft_lora.py``). Documented to work on Linux with
  AMD's ROCm build of PyTorch on a Ryzen AI Max machine, and not run for this project. On Windows it has one
  author's report behind it: treat it as not yet.
- ``stub``: writes a made-up add-on file without training. For tests and for trying the rest of the steps.

The base model must be one ``server/docs/models.md`` lists (open license). The training set is checked
against its manifest first: a file that changed since it was made is refused.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tomllib
from importlib import metadata
from pathlib import Path

HERE = Path(__file__).resolve().parent

# The models in server/docs/models.md "Models to start with" (open license). A tiny model for proving the
# pipeline is allowed only with --allow-unlisted.
LISTED_BASES = (
    "openai/gpt-oss-20b",
    "openai/gpt-oss-120b",
    "Qwen/Qwen3-30B-A3B",
    "Qwen/Qwen3-VL-30B-A3B-Instruct",
    "Qwen/Qwen3.5-35B-A3B",
    "Qwen/Qwen3-4B-Instruct-2507",
    "mistralai/Mistral-Small-3.2-24B-Instruct-2506",
)
BACKENDS = ("mlx", "peft", "stub")
DEFAULTS = {
    "model": {"backend": "mlx", "base": "Qwen/Qwen3-4B-Instruct-2507", "train_model": "", "llama_cpp": ""},
    "data": {"set": ""},
    "lora": {"rank": 16, "alpha": 32, "dropout": 0.0, "layers": 16, "targets": []},
    "train": {"seed": 1234, "iters": 300, "epochs": 2, "batch_size": 2, "learning_rate": 1e-4, "max_seq_length": 1024, "grad_checkpoint": True},
    "out": {"dir": ""},
}


class TrainError(Exception):
    pass


def load_config(path: Path) -> dict:
    try:
        raw = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as problem:
        raise TrainError(f"The config file can't be read ({type(problem).__name__}).") from None
    config = {}
    for section, defaults in DEFAULTS.items():
        given = raw.get(section, {})
        unknown = set(given) - set(defaults)
        if unknown:
            raise TrainError(f"[{section}] has keys this does not know: {', '.join(sorted(unknown))}.")
        config[section] = {**defaults, **given}
    unknown = set(raw) - set(DEFAULTS)
    if unknown:
        raise TrainError(f"Unknown sections: {', '.join(sorted(unknown))}.")
    if config["model"]["backend"] not in BACKENDS:
        raise TrainError(f"[model] backend must be one of {', '.join(BACKENDS)}.")
    if not config["data"]["set"] or not config["out"]["dir"]:
        raise TrainError("[data] set and [out] dir are required.")
    return config


def verify_set(folder: Path) -> dict:
    """The set's manifest, after checking that its files are the ones the manifest was made for."""
    folder = Path(folder)
    try:
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        train, valid = (folder / "train.jsonl").read_bytes(), (folder / "valid.jsonl").read_bytes()
    except (OSError, ValueError):
        raise TrainError("The training set folder needs train.jsonl, valid.jsonl and manifest.json (make it with `build-set`).") from None
    if hashlib.sha256(train + b"\0" + valid).hexdigest() != manifest.get("set_hash"):
        raise TrainError("The training set changed after its manifest was written. Make it again.")
    return manifest


def _yaml(value, indent: int = 0) -> str:
    pad = "  " * indent
    if isinstance(value, dict):
        return "".join(f"{pad}{key}:" + (("\n" + _yaml(item, indent + 1)) if isinstance(item, (dict, list)) and item else f" {_scalar(item)}\n") for key, item in value.items())
    return "".join(f"{pad}- {_scalar(item)}\n" for item in value)


def _scalar(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, (list, dict)):
        return json.dumps(value)  # an empty one: a flow collection is YAML too
    return json.dumps(str(value))


def mlx_config(config: dict, manifest: dict, set_dir: Path, adapter_dir: Path) -> dict:
    t, lora = config["train"], config["lora"]
    memory = manifest.get("mode") == "memory"  # question and answer pairs: the loss is on the answers only
    iters = int(t["iters"])
    parameters = {"rank": int(lora["rank"]), "scale": float(lora["alpha"]) / int(lora["rank"]), "dropout": float(lora["dropout"])}
    if lora["targets"]:
        parameters["keys"] = list(lora["targets"])
    return {
        "model": config["model"]["train_model"] or config["model"]["base"],
        "train": True,
        "fine_tune_type": "lora",
        "data": str(set_dir),
        "seed": int(t["seed"]),
        "num_layers": int(lora["layers"]),
        "batch_size": int(t["batch_size"]),
        "iters": iters,
        "val_batches": min(25, max(1, manifest["valid"] // max(1, int(t["batch_size"])))),
        "steps_per_report": max(1, iters // 20),
        "steps_per_eval": max(1, iters // 5),
        "save_every": iters,
        "learning_rate": float(t["learning_rate"]),
        "max_seq_length": int(t["max_seq_length"]),
        "grad_checkpoint": bool(t["grad_checkpoint"]),
        "adapter_path": str(adapter_dir),
        "lora_parameters": parameters,
        **({"mask_prompt": True} if memory else {}),
    }


def verify_provenance(addon: Path, manifest: dict, result_path: Path, name: str) -> None:
    """Check that this add-on file is the one ``train`` (or ``train --finish``) recorded for this set, before it is sealed."""
    try:
        record = json.loads(Path(result_path).read_text(encoding="utf-8"))
        digest = hashlib.sha256(Path(addon).read_bytes()).hexdigest()
    except (OSError, ValueError):
        raise TrainError(f"There is no training record ({Path(result_path).name}) beside the add-on, or it can't be read. Copy it along with the file.") from None
    if record.get("seal_as") != name:
        raise TrainError(f"That training record is for the {record.get('seal_as')} add-on, not {name}.")
    if record.get("addon_sha256") != digest:
        raise TrainError("This file is not the one the training record names (its digest differs). Seal the file that training made, or run `train --finish` after converting by hand.")
    if record.get("set_hash") != manifest.get("set_hash"):
        raise TrainError("The manifest is not the one this add-on was trained on: the training record names a different set.")


def finish(out_dir: Path) -> dict:
    """After converting the PEFT adapter by hand (``<out>/addon.gguf``), record the file's digest next to the set's hash, so
    sealing can check that the weights and the manifest belong together."""
    out = Path(out_dir)
    try:
        record = json.loads((out / "train-result.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise TrainError("There is no train-result.json in that folder: it is the folder `train` made.") from None
    addon = out / "addon.gguf"
    if not addon.is_file():
        raise TrainError("There is no addon.gguf in that folder. Convert the PEFT adapter to it first.")
    record["addon"] = str(addon)
    record["addon_sha256"] = hashlib.sha256(addon.read_bytes()).hexdigest()
    record.pop("next", None)
    (out / "train-result.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return record


def _version(package: str) -> str | None:
    try:
        return metadata.version(package)
    except metadata.PackageNotFoundError:
        return None


def _run(command: list[str], *, label: str) -> None:
    env = {**os.environ, "PYTHONHASHSEED": "0", "TOKENIZERS_PARALLELISM": "false"}
    done = subprocess.run(command, env=env)  # noqa: S603 (the trainer the owner chose, with its own output)
    if done.returncode != 0:
        raise TrainError(f"{label} stopped with exit code {done.returncode}.")


def to_gguf(llama_cpp: str, peft_dir: Path, base: str, out: Path) -> Path:
    script = Path(llama_cpp).expanduser() / "convert_lora_to_gguf.py"
    if not script.is_file():
        raise TrainError("[model] llama_cpp must be a llama.cpp checkout (it holds convert_lora_to_gguf.py).")
    target = out / "addon.gguf"
    _run([sys.executable, str(script), str(peft_dir), "--base-model-id", base, "--outfile", str(target), "--outtype", "f16"], label="The GGUF conversion")
    return target


def train(config_path: Path, *, allow_unlisted: bool = False, runner=_run) -> dict:
    """Run the recipe. Returns what was made (paths, hashes, versions) and writes it to ``train-result.json``."""
    config = load_config(config_path)
    base, backend = config["model"]["base"], config["model"]["backend"]
    if base not in LISTED_BASES and not allow_unlisted:
        raise TrainError(f"{base} is not in server/docs/models.md. Use a listed model, or --allow-unlisted for a throwaway test.")
    set_dir, out = Path(config["data"]["set"]).expanduser(), Path(config["out"]["dir"]).expanduser()
    manifest = verify_set(set_dir)
    if out.exists() and any(out.iterdir()):
        raise TrainError("The output folder is not empty. A trained add-on is never replaced: use a new folder.")
    out.mkdir(parents=True, exist_ok=True, mode=0o700)  # the plain weights are made in here: only the owner may read them
    if os.name == "posix":
        os.chmod(out, 0o700)
    result = {
        "backend": backend, "base": base, "mode": manifest.get("mode", "style"), "seed": config["train"]["seed"], "set_hash": manifest["set_hash"], "examples": manifest["train"],
        "config_hash": hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest(),
        "versions": {name: _version(name) for name in ("mlx-lm", "mlx", "torch", "transformers", "peft", "trl")},
    }
    peft_dir = out / "peft"
    if backend == "stub":
        addon = out / "addon.gguf"
        addon.write_bytes(b"STUB-ADAPTER\n" + hashlib.sha256((manifest["set_hash"] + str(config["train"]["seed"])).encode()).digest())
        result["stub"] = True
    else:
        if backend == "mlx":
            mlx_dir = out / "mlx-adapter"
            settings = out / "mlx-config.yaml"
            settings.write_text(_yaml(mlx_config(config, manifest, set_dir, mlx_dir)), encoding="utf-8")
            runner([sys.executable, "-m", "mlx_lm", "lora", "-c", str(settings)], label="mlx-lm training")
            from . import convert

            convert.convert(mlx_dir, peft_dir, base)
        else:
            settings = out / "peft-config.json"
            settings.write_text(json.dumps({**config, "peft_dir": str(peft_dir), "set_dir": str(set_dir)}), encoding="utf-8")
            runner([sys.executable, str(HERE / "recipes" / "peft_lora.py"), str(settings)], label="PEFT training")
        if config["model"]["llama_cpp"]:
            addon = to_gguf(config["model"]["llama_cpp"], peft_dir, base, out)
        else:
            addon = None
            result["next"] = f"Convert {peft_dir.name}/ with llama.cpp's convert_lora_to_gguf.py to {out.name}/addon.gguf, then run `train --finish {out}`."
    result["seal_as"] = "memory" if manifest.get("mode") == "memory" else "style"
    if addon is not None:
        result["addon"] = str(addon)
        result["addon_sha256"] = hashlib.sha256(addon.read_bytes()).hexdigest()
    (out / "train-result.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return result
