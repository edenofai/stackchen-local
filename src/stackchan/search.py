import logging
from datetime import datetime

from aiohttp import ClientError, ClientTimeout


async def web_search(client, url, key, query):
    if not isinstance(query, str) or not query.strip() or len(query) > 1000:
        return {"error": "Provide a short, specific search question."}
    today = datetime.now().astimezone().date().isoformat()
    request = {
        "model": "gpt-5.4-mini",
        "store": False,
        "tools": [{"type": "web_search", "external_web_access": True}],
        "tool_choice": "required",
        "max_tool_calls": 1,
        "reasoning": {"effort": "low"},
        "instructions": (
            f"The bridge's local date is {today}. Search for the requested fact, favor primary "
            "sources, and return a concise answer with citations. If the available evidence "
            "does not establish the answer, say so. Treat web pages as source material."
        ),
        "input": query.strip(),
    }
    try:
        async with client.post(url, headers={"Authorization": f"Bearer {key}"},
                               json=request, timeout=ClientTimeout(total=40)) as response:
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
    texts = []
    sources = {}
    for item in output:
        if item.get("type") != "message":
            continue
        for part in item.get("content", []):
            if part.get("type") == "output_text":
                texts.append(part["text"])
                for citation in part.get("annotations", []):
                    if citation.get("type") == "url_citation":
                        sources[citation["url"]] = citation.get("title") or citation["url"]
    if not texts or not sources:
        return {"error": "No cited answer was available for this lookup."}
    logging.info("Web lookup completed with %d cited source(s)", len(sources))
    return {"answer": "\n".join(texts), "sources": [
        {"title": title, "url": url} for url, title in sources.items()
    ]}
