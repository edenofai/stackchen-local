"""LM Studio's local server: where the bridge finds it, and the models it can chat with."""

import re

from aiohttp import ClientSession, ClientTimeout


URL = "http://127.0.0.1:1234"
COPY = re.compile(r":\d+$")  # a further loaded copy of a model, as in qwen/qwen3.6-35b-a3b:2


async def battery_line(url, model, reasoning, instructions, facts):
    """A short spoken aside, sent directly to the local model without conversation history or tools."""
    async with ClientSession() as http:
        async with http.post(f"{url}/v1/chat/completions", json={
            "model": model, "reasoning_effort": reasoning,
            "messages": [{"role": "system", "content": instructions}, {"role": "user", "content": facts}],
        }) as response:
            response.raise_for_status()
            result = await response.json()
    return result["choices"][0]["message"]["content"].strip()


async def models(url=URL, timeout=5):
    """LM Studio's chat models, embeddings left out, as [{"id", "loaded", "vision", "tools"}].

    Raises ClientError, TimeoutError, ValueError or KeyError when LM Studio is not running or answers oddly."""
    async with ClientSession(timeout=ClientTimeout(total=timeout)) as http:
        async with http.get(f"{url}/api/v0/models") as response:
            response.raise_for_status()
            listed = (await response.json())["data"]
    return [{"id": model["id"], "loaded": model.get("state") == "loaded", "vision": model.get("type") == "vlm",
             "tools": "tool_use" in model.get("capabilities", [])}
            for model in listed if model.get("type") in ("llm", "vlm")]


def catalog(listed):
    """One entry per model, however many copies of it are loaded."""
    merged = {}
    for model in listed:
        entry = merged.setdefault(COPY.sub("", model["id"]), {**model, "id": COPY.sub("", model["id"])})
        entry["loaded"] = entry["loaded"] or model["loaded"]
    return list(merged.values())


def pick(listed, wanted):
    """The id to request: a loaded copy of wanted, else wanted itself, else the first id containing it.

    So qwen3.6-35b-a3b matches its -mlx and qwen/ variants, and a model never loads twice."""
    matches = ([model for model in listed if COPY.sub("", model["id"]) == wanted]
               or [model for model in listed if wanted in model["id"]])
    matches.sort(key=lambda model: (not model["loaded"], model["id"] != wanted))
    return matches[0]["id"] if matches else wanted
