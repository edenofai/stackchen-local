"""The local agent: LangChain on LM Studio, with SQLite memory and Tavily web search."""

import json
import logging
import os

from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware, SummarizationMiddleware
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import StructuredTool
from langchain_openai import ChatOpenAI

from .settings import settings


LOCAL = settings.local


def chat_model(url, model):
    return ChatOpenAI(model=model, base_url=f"{url}/v1", api_key="lm-studio", reasoning_effort=LOCAL.reasoning_effort)


def pick_model(available, wanted):
    """Prefer an exact LM Studio id, else the first id containing the requested name."""
    if wanted in available:
        return wanted
    return next((model for model in available if wanted in model), wanted)


def summarizer(model, prompt):
    """Fold old turns into a summary once the conversation outgrows a fast prompt."""
    return SummarizationMiddleware(model, trigger=("tokens", LOCAL.summary.trigger_tokens),
                                   keep=("messages", LOCAL.summary.keep_messages), summary_prompt=prompt)


def tavily_search(prompts, max_results=3, excerpt_chars=300):
    """Return an async search(query) -> dict backed by Tavily, or None without TAVILY_API_KEY."""
    if not os.environ.get("TAVILY_API_KEY"):
        return None
    from langchain_tavily import TavilySearch

    tavily = TavilySearch(max_results=max_results, include_answer=True)

    async def search(query):
        try:
            found = await tavily.ainvoke({"query": query})
        except Exception as exc:  # network, quota, or API errors all mean "could not verify"
            logging.warning("Tavily search failed (%s)", type(exc).__name__)
            return {"error": "The web lookup failed. Tell the user you could not verify the answer."}
        answer, results = found.get("answer"), found.get("results", [])[:max_results]
        if not results:
            return {"error": "No results were found for this lookup."}
        logging.info("Tavily search returned %d source(s)", len(results))
        # With Tavily's answer, page excerpts only tempt a spoken reply into reading every source aloud.
        sources = [{"title": r.get("title"), "url": r.get("url"),
                    **({} if answer else {"content": (r.get("content") or "")[:excerpt_chars]})} for r in results]
        return {**({"answer": answer} if answer else {}), "sources": sources, "note": prompts["local/search-note"]}

    return search


class Photo(AgentMiddleware):
    """Show the model the newest camera photo, right after its take_photo result, without saving it to memory."""

    def __init__(self):
        super().__init__()
        self.url = None  # JPEG data URL

    async def awrap_model_call(self, request, handler):
        messages = list(request.messages)
        if self.url:
            for index in range(len(messages) - 1, -1, -1):
                if isinstance(messages[index], ToolMessage) and messages[index].name == "take_photo":
                    messages.insert(index + 1, HumanMessage([{"type": "text", "text": "The photo you took:"},
                                                             {"type": "image_url", "image_url": {"url": self.url}}]))
                    break
        return await handler(request.override(messages=messages))


def tools(toolbox, photo):
    """Wrap the session's device tools (and search) as LangChain tools; one schema serves both modes."""
    def runner(name):  # LangChain inspects a real function, so no functools.partial here
        async def run(**args):
            result, image = await toolbox.call(name, json.dumps(args))
            if image:
                photo.url = image
            return result  # LangChain serializes it without escaping non-ASCII, saving tokens on Chinese turns
        return run

    return [StructuredTool(name=spec["name"], description=spec["description"], args_schema=spec["parameters"],
                           coroutine=runner(spec["name"])) for spec in toolbox.specs()]


def build(model, toolbox, photo, system_prompt, memory, summary):
    # Building is ~1 ms, so each turn gets an agent with whatever tools the robot has reported.
    return create_agent(model, tools(toolbox, photo), system_prompt=system_prompt,
                        middleware=[photo, summary], checkpointer=memory)


async def close_interrupted_calls(agent, config):
    """Save a result for every tool call of an interrupted tool step, which the next model call needs.

    The next turn drops the step's unsaved results, so calls that finished are saved with theirs."""
    state = await agent.aget_state(config)
    if not any(task.name == "tools" for task in state.tasks):
        return
    messages = state.values["messages"]
    asked = max(i for i, message in enumerate(messages) if isinstance(message, AIMessage))
    done = {m.tool_call_id: m for m in messages[asked + 1:] if isinstance(m, ToolMessage)}
    await agent.aupdate_state(config, {"messages": [
        done.get(call["id"]) or ToolMessage("Interrupted by the user.", tool_call_id=call["id"], name=call["name"])
        for call in messages[asked].tool_calls]}, as_node="tools")
