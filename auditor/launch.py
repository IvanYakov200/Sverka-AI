"""Start the loopback UI and use the local Qwen server if available."""

import argparse
import json
import os
import shutil
import subprocess
import time
import urllib.request
from pathlib import Path
from .paths import CACHE, MODELS


def available():
    try:
        with urllib.request.urlopen("http://127.0.0.1:8089/health", timeout=1) as r:
            return json.load(r).get("status") == "ok"
    except (OSError, ValueError):
        return False


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-qwen", action="store_true")
    parser.add_argument("--port", default=8765, type=int)
    args = parser.parse_args()
    proc = None
    log = None
    try:
        if not args.no_qwen and not available():
            binary = os.environ.get("LLAMA_SERVER") or shutil.which("llama-server")
            if not binary:
                candidates = sorted(
                    (Path.home() / ".lmstudio/extensions/backends").glob(
                        "llama.cpp-*/llama-server"
                    )
                )
                if candidates:
                    binary = str(candidates[-1])
            model = MODELS / "qwen-vl/Qwen3VL-4B-Instruct-Q4_K_M.gguf"
            vision = MODELS / "qwen-vl/mmproj-Qwen3VL-4B-Instruct-Q8_0.gguf"
            if binary and model.exists() and vision.exists():
                CACHE.mkdir(exist_ok=True)
                log = (CACHE / "qwen-launch.log").open("w")
                proc = subprocess.Popen(
                    [
                        binary,
                        "-m",
                        str(model),
                        "--mmproj",
                        str(vision),
                        "--host",
                        "127.0.0.1",
                        "--port",
                        "8089",
                        "-c",
                        "4096",
                        "-np",
                        "1",
                        "--alias",
                        "local",
                    ],
                    stdout=log,
                    stderr=subprocess.STDOUT,
                )
                for _ in range(90):
                    if available() or proc.poll() is not None:
                        break
                    time.sleep(1)
        os.environ["AUDIT_QWEN"] = "1" if not args.no_qwen and available() else "0"
        print(
            f"Открыть http://127.0.0.1:{args.port} · Qwen {'готова' if os.environ['AUDIT_QWEN'] == '1' else 'выключена'}",
            flush=True,
        )
        import uvicorn

        uvicorn.run("auditor.web:app", host="127.0.0.1", port=args.port)
    finally:
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        if log:
            log.close()


if __name__ == "__main__":
    main()
