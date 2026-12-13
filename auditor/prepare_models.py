"""One-time setup. Only downloads public model files, never reads audit documents."""

import argparse
from huggingface_hub import snapshot_download
from .paths import MODELS

CHECKPOINTS = {
    "e5": (
        "intfloat/multilingual-e5-small",
        [
            "config.json",
            "model.safetensors",
            "tokenizer*",
            "sentencepiece.bpe.model",
            "special_tokens_map.json",
        ],
    ),
    "nli": (
        "cointegrated/rubert-base-cased-nli-threeway",
        [
            "config.json",
            "model.safetensors",
            "tokenizer*",
            "vocab.txt",
            "special_tokens_map.json",
        ],
    ),
    "qwen-vl": (
        "Qwen/Qwen3-VL-4B-Instruct-GGUF",
        ["Qwen3VL-4B-Instruct-Q4_K_M.gguf", "mmproj-Qwen3VL-4B-Instruct-Q8_0.gguf"],
    ),
}
if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--with-qwen", action="store_true")
    args = p.parse_args()
    for name, (repo, files) in CHECKPOINTS.items():
        if name == "qwen-vl" and not args.with_qwen:
            continue
        snapshot_download(repo, local_dir=MODELS / name, allow_patterns=files)
