"""LoRA training with Hugging Face PEFT and TRL, in bf16. Run by ``train.py`` with a JSON config file.

Not run for this project: the notes in the guide say what was read and where. Written for the stack that
AMD documents for the Ryzen AI Max (PyTorch built for ROCm 7.2, Python 3.12) and kept to the plain pieces
that stack has been reported to run: no bitsandbytes (so no QLoRA), no flash attention (eager attention),
no Unsloth. The text of the training examples is never printed.

Needs, in the Python that runs it: torch (the ROCm build; check ``torch.version.hip`` after every install, since a
package install can swap it for a CPU build), transformers, peft, trl, datasets.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def main(config_path: str) -> int:
    config = json.loads(Path(config_path).read_text(encoding="utf-8"))
    import torch
    from datasets import load_dataset
    from peft import LoraConfig
    from transformers import AutoModelForCausalLM, AutoTokenizer, set_seed
    from trl import SFTConfig, SFTTrainer

    t, lora = config["train"], config["lora"]
    set_seed(int(t["seed"]))
    base = config["model"]["train_model"] or config["model"]["base"]
    tokenizer = AutoTokenizer.from_pretrained(base)
    model = AutoModelForCausalLM.from_pretrained(base, torch_dtype=torch.bfloat16, attn_implementation="eager")
    data = load_dataset("json", data_files={"train": str(Path(config["set_dir"]) / "train.jsonl"), "validation": str(Path(config["set_dir"]) / "valid.jsonl")})
    targets = lora["targets"] or ["q_proj", "k_proj", "v_proj", "o_proj"]
    peft_config = LoraConfig(r=int(lora["rank"]), lora_alpha=int(lora["alpha"]), lora_dropout=float(lora["dropout"]), target_modules=targets, task_type="CAUSAL_LM")
    args = SFTConfig(
        output_dir=str(Path(config["peft_dir"]).parent / "peft-run"),
        seed=int(t["seed"]), data_seed=int(t["seed"]),
        num_train_epochs=float(t["epochs"]), per_device_train_batch_size=int(t["batch_size"]),
        learning_rate=float(t["learning_rate"]), max_length=int(t["max_seq_length"]),
        **({} if "messages" in data["train"].column_names else {"dataset_text_field": "text"}), bf16=True, gradient_checkpointing=bool(t["grad_checkpoint"]),
        logging_steps=10, eval_strategy="epoch", save_strategy="no", report_to="none",
    )
    trainer = SFTTrainer(model=model, args=args, train_dataset=data["train"], eval_dataset=data["validation"], processing_class=tokenizer, peft_config=peft_config)
    trainer.train()
    trainer.model.save_pretrained(config["peft_dir"])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
