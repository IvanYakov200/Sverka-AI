"""OpenAI-compatible client for the optional local Qwen server."""

import json
import os
import urllib.request


def base_url():
    url = os.environ.get("AUDIT_QWEN_URL", "http://127.0.0.1:8089")
    return url.rstrip("/").removesuffix("/v1")


def model_id():
    return os.environ.get("AUDIT_QWEN_MODEL", "local")


def available():
    try:
        if "AUDIT_QWEN_URL" in os.environ:
            with urllib.request.urlopen(base_url() + "/v1/models", timeout=1) as response:
                models = json.load(response).get("data", [])
                return any(model.get("id") == model_id() for model in models)
        with urllib.request.urlopen(base_url() + "/health", timeout=1) as response:
            return json.load(response).get("status") == "ok"
    except (OSError, ValueError):
        return False


def qwen_message(messages, schema):
    payload = {
        "model": model_id(),
        "messages": messages,
        "temperature": 0,
        "max_tokens": 512,
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "extraction", "schema": schema},
        },
    }
    if effort := os.environ.get("AUDIT_QWEN_REASONING_EFFORT"):
        payload["reasoning_effort"] = effort
    req = urllib.request.Request(
        base_url() + "/v1/chat/completions",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=180) as resp:
        body = json.load(resp)
    content = body["choices"][0]["message"]["content"]
    if not content:
        raise ValueError("Qwen вернула пустой ответ")
    return json.loads(content)
