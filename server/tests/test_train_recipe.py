"""The training recipe wrapper, the adapter conversion and the commands (server/evals/train_experiment/)."""

import json
import random
import struct
import sys
from array import array
from pathlib import Path

import pytest

SERVER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER / "evals"))
sys.path.insert(0, str(SERVER / "tests"))

import test_train_dataset  # noqa: E402  (its invented data folder)
from train_experiment import cli, convert, dataset, train, vault  # noqa: E402


@pytest.fixture
def made_set(tmp_path):
    data = test_train_dataset.make_data(tmp_path)
    out = tmp_path / "set"
    dataset.write_set(data, out)
    return out


def write_config(path, set_dir, out_dir, **model):
    lines = ["[model]"] + [f'{k} = "{v}"' for k, v in {"backend": "stub", **model}.items()]
    lines += ["[data]", f'set = "{set_dir}"', "[out]", f'dir = "{out_dir}"']
    path.write_text("\n".join(lines) + "\n")
    return path


# --- the recipe wrapper ---


def test_the_stub_trainer_is_deterministic_and_records_what_it_used(tmp_path, made_set):
    one = train.train(write_config(tmp_path / "a.toml", made_set, tmp_path / "out1"))
    two = train.train(write_config(tmp_path / "b.toml", made_set, tmp_path / "out2"))
    assert one["addon_sha256"] == two["addon_sha256"] and one["stub"] is True
    manifest = json.loads((made_set / "manifest.json").read_text())
    assert one["set_hash"] == manifest["set_hash"] and one["seed"] == 1234
    saved = json.loads((tmp_path / "out1" / "train-result.json").read_text())
    assert saved["addon_sha256"] == one["addon_sha256"]


def test_a_changed_training_set_is_refused(tmp_path, made_set):
    with (made_set / "train.jsonl").open("a") as handle:
        handle.write(json.dumps({"text": "Somebody added this line after the manifest was written."}) + "\n")
    with pytest.raises(train.TrainError, match="changed after its manifest"):
        train.train(write_config(tmp_path / "a.toml", made_set, tmp_path / "out"))
    assert not (tmp_path / "out").exists()


def test_a_base_model_must_be_one_models_md_lists(tmp_path, made_set):
    config = write_config(tmp_path / "a.toml", made_set, tmp_path / "out", base="someone/mystery-model")
    with pytest.raises(train.TrainError, match="not in server/docs/models.md"):
        train.train(config)
    assert train.train(config, allow_unlisted=True)["base"] == "someone/mystery-model"


def test_every_listed_base_is_really_on_the_models_page():
    page = (SERVER / "docs" / "models.md").read_text()
    for name in train.LISTED_BASES:
        # the page links the model's card, or its GGUF repo for the ones it only runs
        assert f"huggingface.co/{name})" in page or f"huggingface.co/{name}-GGUF)" in page, name


def test_an_output_folder_with_something_in_it_is_refused(tmp_path, made_set):
    out = tmp_path / "out"
    out.mkdir()
    (out / "keep.txt").write_text("x")
    with pytest.raises(train.TrainError, match="never replaced"):
        train.train(write_config(tmp_path / "a.toml", made_set, out))


@pytest.mark.parametrize(
    "body, complaint",
    [
        ('[model]\nbackend = "magic"\n[data]\nset = "a"\n[out]\ndir = "b"\n', "backend must be"),
        ('[model]\ncolour = 1\n[data]\nset = "a"\n[out]\ndir = "b"\n', "keys this does not know"),
        ("[model]\nbackend = 'stub'\n", "are required"),
        ("[nope]\nx = 1\n[data]\nset = 'a'\n[out]\ndir = 'b'\n", "Unknown sections"),
    ],
)
def test_a_bad_config_is_named(tmp_path, body, complaint):
    path = tmp_path / "c.toml"
    path.write_text(body)
    with pytest.raises(train.TrainError, match=complaint):
        train.load_config(path)


def test_the_example_config_loads_and_the_mlx_settings_have_the_seed_and_the_scale(tmp_path, made_set):
    text = (SERVER / "evals" / "train_experiment" / "train.example.toml").read_text().replace("SET-FOLDER", str(made_set)).replace("ADDON-FOLDER", str(tmp_path / "o"))
    path = tmp_path / "t.toml"
    path.write_text(text)
    config = train.load_config(path)
    manifest = train.verify_set(made_set)
    settings = train.mlx_config(config, manifest, made_set, tmp_path / "ad")
    assert settings["seed"] == 1234 and settings["lora_parameters"]["scale"] == 2.0 and settings["lora_parameters"]["rank"] == 16
    assert settings["model"] == "Qwen/Qwen3-4B-Instruct-2507" and settings["val_batches"] >= 1
    yaml = train._yaml(settings)
    assert 'model: "Qwen/Qwen3-4B-Instruct-2507"' in yaml and "seed: 1234" in yaml and "  rank: 16" in yaml and "train: true" in yaml


def test_the_mlx_backend_runs_mlx_lm_with_a_config_file_and_converts_the_adapter(tmp_path, made_set):
    calls = []

    def fake_runner(command, *, label):
        calls.append(command)
        adapter = Path(command[command.index("-c") + 1]).parent / "mlx-adapter"  # where the trainer would write
        adapter.mkdir()
        write_mlx_adapter(adapter)

    result = train.train(write_config(tmp_path / "a.toml", made_set, tmp_path / "out", backend="mlx"), runner=fake_runner)
    assert calls[0][1:4] == ["-m", "mlx_lm", "lora"]
    assert (tmp_path / "out" / "peft" / "adapter_model.safetensors").is_file()
    assert "convert_lora_to_gguf.py" in result["next"]


# --- the adapter conversion ---


def f32(values):
    return array("f", values).tobytes()


def write_mlx_adapter(folder, rank=2, scale=20.0, dims=(3, 4)):
    rng = random.Random(1)
    a = [rng.random() for _ in range(dims[0] * rank)]  # lora_a: in x r
    b = [rng.random() for _ in range(rank * dims[1])]  # lora_b: r x out
    tensors = {
        "model.layers.0.self_attn.q_proj.lora_a": {"dtype": "F32", "shape": [dims[0], rank], "data": f32(a)},
        "model.layers.0.self_attn.q_proj.lora_b": {"dtype": "F32", "shape": [rank, dims[1]], "data": f32(b)},
    }
    convert.write_safetensors(folder / "adapters.safetensors", tensors)
    (folder / "adapter_config.json").write_text(json.dumps({"fine_tune_type": "lora", "lora_parameters": {"rank": rank, "scale": scale, "dropout": 0.0}}))
    return a, b


def matmul(x, y, n, k, m):
    return [[sum(x[i * k + t] * y[t * m + j] for t in range(k)) for j in range(m)] for i in range(n)]


def test_the_converted_adapter_adds_exactly_what_the_mlx_one_does(tmp_path):
    mlx, peft = tmp_path / "mlx", tmp_path / "peft"
    mlx.mkdir()
    a, b = write_mlx_adapter(mlx, rank=2, scale=20.0, dims=(3, 4))
    config = convert.convert(mlx, peft, "Qwen/Qwen3-4B-Instruct-2507")
    assert config["r"] == 2 and config["lora_alpha"] == 40.0 and config["target_modules"] == ["q_proj"]
    out = convert.read_safetensors(peft / "adapter_model.safetensors")
    name = "base_model.model.model.layers.0.self_attn.q_proj"
    lora_a, lora_b = out[f"{name}.lora_A.weight"], out[f"{name}.lora_B.weight"]
    assert lora_a["shape"] == [2, 3] and lora_b["shape"] == [4, 2]  # PEFT: A is r x in, B is out x r
    pa, pb = array("f"), array("f")
    pa.frombytes(lora_a["data"])
    pb.frombytes(lora_b["data"])
    # MLX adds scale * (x @ a) @ b, so its change to the weight (as in x @ W) is scale * a @ b: in x out.
    mlx_delta = [[20.0 * v for v in row] for row in matmul(a, b, 3, 2, 4)]
    # PEFT adds (alpha / r) * B @ A to W (out x in), which is the transpose of the same thing.
    scale = config["lora_alpha"] / config["r"]
    peft_delta = [[scale * v for v in row] for row in matmul(list(pb), list(pa), 4, 2, 3)]
    for i in range(3):
        for j in range(4):
            assert mlx_delta[i][j] == pytest.approx(peft_delta[j][i], rel=1e-5)


def test_transposing_keeps_the_elements_whatever_their_size():
    for dtype, code, size in (("F16", "H", 2), ("BF16", "H", 2), ("F32", "I", 4)):
        values = list(range(12))
        data = array(code, values).tobytes()
        assert len(data) == 12 * size
        moved = convert.transpose({"dtype": dtype, "shape": [3, 4], "data": data})
        again = array(code)
        again.frombytes(moved["data"])
        assert moved["shape"] == [4, 3] and list(again) == [values[r * 4 + c] for c in range(4) for r in range(3)]


def test_a_safetensors_file_round_trips(tmp_path):
    tensors = {"x": {"dtype": "F32", "shape": [2, 2], "data": f32([1, 2, 3, 4])}, "y": {"dtype": "BF16", "shape": [3], "data": b"\x01\x02\x03\x04\x05\x06"}}
    convert.write_safetensors(tmp_path / "t.safetensors", tensors)
    assert convert.read_safetensors(tmp_path / "t.safetensors") == tensors
    raw = (tmp_path / "t.safetensors").read_bytes()
    assert (struct.unpack("<Q", raw[:8])[0] + 8) % 8 == 0


def test_a_tensor_the_conversion_does_not_know_stops_it(tmp_path):
    mlx = tmp_path / "mlx"
    mlx.mkdir()
    write_mlx_adapter(mlx)
    tensors = convert.read_safetensors(mlx / "adapters.safetensors")
    tensors["model.layers.0.mlp.gate.mystery"] = {"dtype": "F32", "shape": [1, 1], "data": f32([1])}
    convert.write_safetensors(mlx / "adapters.safetensors", tensors)
    with pytest.raises(convert.ConvertError, match="Don't know this tensor"):
        convert.convert(mlx, tmp_path / "peft", "x")
    (mlx / "adapter_config.json").write_text(json.dumps({"fine_tune_type": "dora", "lora_parameters": {"rank": 2}}))
    with pytest.raises(convert.ConvertError, match="Only plain LoRA"):
        convert.convert(mlx, tmp_path / "peft2", "x")


# --- the commands, in order ---


def test_the_commands_in_order_end_to_end(tmp_path, capsys):
    data = test_train_dataset.make_data(tmp_path)
    home = tmp_path / "home"
    setdir = tmp_path / "sets" / "one"
    assert cli.main(["build-set", "--data", str(data), "--dry-run"]) == 0
    assert "set hash" in capsys.readouterr().out
    assert cli.main(["build-set", "--data", str(data), "--out", str(setdir)]) == 0
    config = write_config(tmp_path / "t.toml", setdir, tmp_path / "trained")
    assert cli.main(["train", "--config", str(config)]) == 0
    assert cli.main(["seal", "--home", str(home), "--addon", str(tmp_path / "trained" / "addon.gguf"), "--base-model", "Qwen/Qwen3-4B-Instruct-2507", "--manifest", str(setdir / "manifest.json")]) == 0
    capsys.readouterr()
    assert cli.main(["status", "--home", str(home)]) == 0
    status = json.loads(capsys.readouterr().out)["style"]
    assert status["state"] == "sealed" and status["set_hash"] == json.loads((setdir / "manifest.json").read_text())["set_hash"]
    assert not (tmp_path / "trained" / "addon.gguf").exists()
    assert cli.main(["off", "--home", str(home)]) == 0
    assert vault.read_state(home)["state"] == "dropped"


def test_build_set_inside_a_checkout_says_no_and_exits_2(tmp_path, capsys):
    data = test_train_dataset.make_data(tmp_path)
    assert cli.main(["build-set", "--data", str(data), "--out", str(SERVER / "evals" / "train-set-should-not-exist")]) == 2
    assert "git checkout" in capsys.readouterr().err
    assert not (SERVER / "evals" / "train-set-should-not-exist").exists()


def test_the_training_folder_is_private_to_the_owner(tmp_path, made_set):
    import os
    import stat

    out = tmp_path / "shared" / "out"
    (tmp_path / "shared").mkdir(mode=0o755)
    old = os.umask(0o022)
    try:
        train.train(write_config(tmp_path / "a.toml", made_set, out))
    finally:
        os.umask(old)
    if os.name == "posix":
        assert stat.S_IMODE(out.stat().st_mode) == 0o700
