"""An MLX-LM adapter turned into a PEFT adapter, so llama.cpp can turn it into a GGUF add-on.

mlx-lm writes ``adapters.safetensors`` with tensors named ``<module>.lora_a`` (shape in x r) and
``<module>.lora_b`` (r x out), and applies ``y = base(x) + scale * (x @ lora_a) @ lora_b``. PEFT, which
llama.cpp's ``convert_lora_to_gguf.py`` reads, names them ``base_model.model.<module>.lora_A.weight`` (r x in)
and ``...lora_B.weight`` (out x r) and applies ``(lora_alpha / r)`` as the scale. So each tensor is
transposed and renamed, and ``lora_alpha = scale * r``. The size of one element is never needed: a
transpose moves whole elements, so float32, float16 and bfloat16 all work with nothing installed.

Only plain linear layers are handled (Qwen3, Llama and other dense models). A tensor this does not
recognise stops the conversion instead of being skipped, because a silently skipped tensor is an add-on that
does less than it should.

Checked on made-up tensors in the tests, and once on a real mlx-lm adapter (see the guide for the run).
"""

from __future__ import annotations

import json
import struct
from array import array
from pathlib import Path

ITEM = {"F32": 4, "F16": 2, "BF16": 2, "F64": 8}


class ConvertError(Exception):
    pass


def read_safetensors(path: Path) -> dict[str, dict]:
    """``{name: {"dtype", "shape", "data"}}``. ``data`` is the raw bytes."""
    raw = Path(path).read_bytes()
    size = struct.unpack("<Q", raw[:8])[0]
    header = json.loads(raw[8 : 8 + size])
    body = memoryview(raw)[8 + size :]
    out = {}
    for name, entry in header.items():
        if name == "__metadata__":
            continue
        start, end = entry["data_offsets"]
        out[name] = {"dtype": entry["dtype"], "shape": list(entry["shape"]), "data": bytes(body[start:end])}
    return out


def write_safetensors(path: Path, tensors: dict[str, dict]) -> None:
    header, offset, parts = {"__metadata__": {"format": "pt"}}, 0, []
    for name in sorted(tensors):
        t = tensors[name]
        header[name] = {"dtype": t["dtype"], "shape": t["shape"], "data_offsets": [offset, offset + len(t["data"])]}
        offset += len(t["data"])
        parts.append(t["data"])
    text = json.dumps(header, separators=(",", ":")).encode()
    text += b" " * (-len(text) % 8)
    Path(path).write_bytes(struct.pack("<Q", len(text)) + text + b"".join(parts))


def transpose(tensor: dict) -> dict:
    """A 2-D tensor transposed, element size kept."""
    dtype, shape, data = tensor["dtype"], tensor["shape"], tensor["data"]
    if len(shape) != 2 or dtype not in ITEM:
        raise ConvertError(f"Can't transpose a {dtype} tensor of shape {shape}.")
    rows, cols = shape
    width = ITEM[dtype]
    if len(data) != rows * cols * width:
        raise ConvertError("A tensor's size does not match its shape.")
    code = {2: "H", 4: "I", 8: "Q"}[width]
    if array(code).itemsize != width:  # "I" is 4 bytes on every platform June runs on; guard anyway
        code = {4: "L"}.get(width, code)
    flat = array(code)
    flat.frombytes(data)
    moved = array(code)
    for column in range(cols):
        moved.extend(flat[column::cols])  # slicing with a step runs in C
    return {"dtype": dtype, "shape": [cols, rows], "data": moved.tobytes()}


def rename(name: str) -> tuple[str, str]:
    """``(peft name, "A" or "B")`` for an MLX tensor name."""
    if name.endswith(".lora_a"):
        module, which = name[: -len(".lora_a")], "A"
    elif name.endswith(".lora_b"):
        module, which = name[: -len(".lora_b")], "B"
    else:
        raise ConvertError(f"Don't know this tensor in the adapter: {name}")
    return f"base_model.model.{module}.lora_{which}.weight", which


def convert(mlx_dir: Path, peft_dir: Path, base_model: str) -> dict:
    """Write ``adapter_model.safetensors`` and ``adapter_config.json`` into ``peft_dir``. Returns the config."""
    mlx_dir, peft_dir = Path(mlx_dir), Path(peft_dir)
    try:
        mlx_config = json.loads((mlx_dir / "adapter_config.json").read_text(encoding="utf-8"))
        params = mlx_config["lora_parameters"]
        scale = float(params.get("scale", 20.0))
        rank = int(params["rank"])
    except (OSError, ValueError, KeyError) as problem:
        raise ConvertError(f"adapter_config.json in the MLX adapter is missing or unreadable ({type(problem).__name__}).") from None
    if mlx_config.get("fine_tune_type", "lora") != "lora":
        raise ConvertError("Only plain LoRA adapters are converted (not dora or full).")
    source = read_safetensors(mlx_dir / "adapters.safetensors")
    if not source:
        raise ConvertError("The adapter file holds no tensors.")
    out, modules = {}, set()
    for name, tensor in source.items():
        new, which = rename(name)
        moved = transpose(tensor)
        expected = (rank, tensor["shape"][0]) if which == "A" else (tensor["shape"][1], rank)
        if tuple(moved["shape"]) != expected:
            raise ConvertError(f"{name} has shape {tensor['shape']}, which does not fit rank {rank}.")
        out[new] = moved
        modules.add(new.split(".lora_")[0].rsplit(".", 1)[-1])
    config = {
        "peft_type": "LORA",
        "task_type": "CAUSAL_LM",
        "base_model_name_or_path": base_model,
        "r": rank,
        "lora_alpha": scale * rank,
        "lora_dropout": 0.0,
        "bias": "none",
        "fan_in_fan_out": False,
        "target_modules": sorted(modules),
        "inference_mode": True,
    }
    peft_dir.mkdir(parents=True, exist_ok=True)
    write_safetensors(peft_dir / "adapter_model.safetensors", out)
    (peft_dir / "adapter_config.json").write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    return config
