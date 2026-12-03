"""Realtime mode's search_web: one OpenAI Responses call with its web search tool."""

import logging
from datetime import datetime

from aiohttp import ClientError, ClientTimeout


URL = "https://api.openai.com/v1/responses"
MODEL, EFFORT, TIMEOUT = "gpt-5.4-mini", "low", 40  # the model that searches; seconds to wait for a sourced answer


async def web_search(client, url, key, query):
    today = datetime.now().astimezone().date().isoformat()
    request = {
        "model": MODEL,
        "store": False,
        "tools": [{"type": "web_search", "external_web_access": True}],
        "tool_choice": "required",
        "max_tool_calls": 1,
        "reasoning": {"effort": EFFORT},
        "instructions": f"The bridge's local date is {today}. Search for the requested fact, favor primary sources, "
                        "and return a concise answer with citations. If the available evidence does not establish "
                        "the answer, say so.",
        "input": query,
    }
    try:
        async with client.post(url, headers={"Authorization": f"Bearer {key}"},
                               json=request, timeout=ClientTimeout(total=TIMEOUT)) as response:
            response.raise_for_status()
            data = await response.json()
    except (ClientError, TimeoutError, ValueError) as exc:
        logging.warning("Web search failed (%s, HTTP %s)", type(exc).__name__, getattr(exc, "status", "-"))
        return {"error": "The web lookup failed. Tell the user you could not verify the answer."}

    output = data.get("output", [])
    if data.get("status") != "completed" or not any(
        item.get("type") == "web_search_call" and item.get("status") == "completed" for item in output
    ):
        return {"error": "The live search did not complete."}
    parts = [part for item in output if item.get("type") == "message"
             for part in item.get("content", []) if part.get("type") == "output_text"]
    texts = [part["text"] for part in parts]
    sources = {cite["url"]: cite.get("title") or cite["url"] for part in parts
               for cite in part.get("annotations", []) if cite.get("type") == "url_citation"}
    if not texts or not sources:
        return {"error": "No cited answer was available for this lookup."}
    logging.info("Web lookup completed with %d cited source(s)", len(sources))
    return {"answer": "\n".join(texts), "sources": [
        {"title": title, "url": url} for url, title in sources.items()
    ]}
