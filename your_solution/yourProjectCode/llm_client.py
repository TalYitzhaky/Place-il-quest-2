"""One non-streaming chat request. No retries or fallback."""
import json
import os
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def settings():
    env = {}
    path = Path(__file__).with_name(".env")
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            if line.strip() and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1)
                env[key.strip()] = value.strip().strip("\"'")
    env.update(os.environ)
    provider = env.get("LLM_PROVIDER", "ollama")
    default = "qwen2.5:14b" if provider == "ollama" else "gpt-4o-mini"
    return provider, env.get("LLM_MODEL", default), env.get("OPENAI_API_KEY")


def chat(provider, model, key, messages, folder, *, ollama_format="json",
         server="http://127.0.0.1:11434", timeout=900, predict=8192):
    body = dict(model=model, messages=messages, stream=False)
    headers = {"Content-Type": "application/json"}
    if provider == "ollama":
        url = server.rstrip("/") + "/api/chat"
        body.update(format=ollama_format, options={"num_ctx": 32768, "num_predict": predict})
    elif provider == "openai":
        if not key:
            raise ValueError("Set OPENAI_API_KEY in the environment or .env")
        url = "https://api.openai.com/v1/chat/completions"
        headers["Authorization"] = "Bearer " + key
        body["response_format"] = {"type": "json_object"}
    else:
        raise ValueError("LLM_PROVIDER must be ollama or openai")
    request = Request(url, json.dumps(body).encode(), headers)
    try:
        with urlopen(request, timeout=timeout) as response:
            raw = response.read()
    except HTTPError as exc:
        raise RuntimeError(f"{provider} HTTP {exc.code}: {exc.reason} (check model and access)") from exc
    (folder / "response.json").write_bytes(raw)
    result = json.loads(raw)
    if "error" in result:
        raise RuntimeError(f"{provider} returned an error, see response.json")
    message = result["message"] if provider == "ollama" else result["choices"][0]["message"]
    return result.get("model"), message["content"]
