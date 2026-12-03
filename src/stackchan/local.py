"""Local backend: WebRTC VAD -> Qwen3-ASR -> LangChain agent on LM Studio -> Kokoro, on this Mac."""

import asyncio
import contextlib
import logging
import time

from aiohttp import ClientError, ClientSession, ClientTimeout
from langchain_core.messages import AIMessageChunk, HumanMessage
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from openai import APIError

from . import agent
from .sentences import Sentences
from .tools import Toolbox
from .vad import RATE, Endpointer


SPOKEN = ("Everything you write is read aloud by a speech synthesizer, so answer in plain spoken "
          "sentences with no Markdown, lists, emoji, or code.")
STEPS = 12  # graph steps per reply: about five model calls with tool rounds between them
# The firmware sleeps once it has been idle this many seconds with no session open. A robot away this long has
# (on battery) slept, and its next connection, from a tap or the wake word, starts a new, blank conversation.
SLEEP = 300


class Local:
    mic_rate = RATE  # the endpointer's rate, which Qwen3-ASR also expects

    def __init__(self, speech, instructions, model, url, memory):
        self.speech, self.instructions, self.model, self.url, self.memory_path = speech, instructions, model, url, memory
        self.stack = contextlib.AsyncExitStack()

    async def start(self):
        try:
            async with ClientSession(timeout=ClientTimeout(total=5)) as http:
                async with http.get(f"{self.url}/v1/models") as response:
                    available = [entry["id"] for entry in (await response.json())["data"]]
            self.model = agent.pick_model(available, self.model)
            if self.model not in available:
                logging.warning("LM Studio does not list %s. Available: %s", self.model, ", ".join(available))
        except (ClientError, TimeoutError, ValueError, KeyError) as exc:
            logging.warning("LM Studio is not reachable at %s (%s). Start its server before talking.",
                            self.url, str(exc) or type(exc).__name__)
        self.chat = agent.chat_model(self.url, self.model)
        self.summary = agent.summarizer(self.chat)
        self.search = agent.tavily_search()
        logging.info("Web search: %s", "Tavily" if self.search else "off (set TAVILY_API_KEY to enable)")
        self.memory = await self.stack.enter_async_context(AsyncSqliteSaver.from_conn_string(str(self.memory_path)))
        # Per robot: how many conversations it has started, and when it was last connected.
        await self.memory.conn.execute(
            "CREATE TABLE IF NOT EXISTS robots (device TEXT PRIMARY KEY, wakes INTEGER NOT NULL, seen REAL NOT NULL)")
        await self.speech.load()

    async def stop(self):
        await self.stack.aclose()

    async def session(self, device):
        logging.info("Device %s connected to local speech with %s", device.id, self.model)
        thread = await self.wake(device.id)
        try:
            await Conversation(self, device, thread).run()
        finally:
            await self.leave(device.id)

    async def wake(self, device_id):
        """Return the robot's conversation thread: a new, blank one if it has been away long enough to sleep."""
        async with self.memory.lock:
            async with self.memory.conn.execute("SELECT wakes, seen FROM robots WHERE device = ?",
                                                (device_id,)) as rows:
                wakes, seen = await rows.fetchone() or (0, 0.0)
            if time.time() - seen >= SLEEP:
                wakes += 1
                logging.info("Starting conversation %d with device %s", wakes, device_id)
            await self.memory.conn.execute("INSERT OR REPLACE INTO robots VALUES (?, ?, ?)",
                                           (device_id, wakes, time.time()))
            await self.memory.conn.commit()
        return f"{device_id}#{wakes}"

    async def leave(self, device_id):
        """The firmware's sleep countdown starts when the session ends."""
        async with self.memory.lock:
            await self.memory.conn.execute("UPDATE robots SET seen = ? WHERE device = ?", (time.time(), device_id))
            await self.memory.conn.commit()


class Conversation:
    def __init__(self, backend, device, thread):
        self.backend, self.device = backend, device
        self.toolbox = Toolbox(device, backend.search)
        self.photo = agent.Photo()
        self.system = "\n\n".join([self.toolbox.instructions(backend.instructions), SPOKEN])
        # A conversation lasts until the robot sleeps, so it survives reconnects and bridge restarts. One message's
        # tool calls run one at a time, in order, so a photo is taken after the head turn asked for with it.
        self.config = {"configurable": {"thread_id": thread}, "recursion_limit": STEPS, "max_concurrency": 1}
        self.vad = Endpointer()
        self.reply = None

    def agent(self):
        backend = self.backend
        return agent.build(backend.chat, self.toolbox, self.photo, self.system, backend.memory, backend.summary)

    async def run(self):
        discovery = asyncio.create_task(self.device.discover())
        try:
            async for kind, data in self.device.events():
                if kind == "listen":
                    self.vad.reset(manual=data == "manual")
                elif kind == "abort":
                    await self.cancel()
                elif not self.device.speaking:  # the mic is ignored while StackChan talks
                    speech = self.vad.feed(data) if kind == "audio" else self.vad.flush()
                    if speech or self.vad.speech:
                        self.device.note_activity()
                    if speech:  # answer in order, even if the previous turn is still being transcribed
                        self.reply = asyncio.create_task(self.answer(speech, time.perf_counter(), self.reply))
        finally:
            discovery.cancel()
            await self.cancel()

    async def cancel(self):
        if self.reply:
            self.reply.cancel()
            await asyncio.gather(self.reply, return_exceptions=True)
            self.reply = None
            await agent.close_interrupted_calls(self.agent(), self.config)
        await self.device.stop()

    async def answer(self, speech, heard_at, previous=None):
        try:
            if previous:
                await asyncio.gather(previous, return_exceptions=True)
            text, language = await self.backend.speech.transcribe(speech)
            if not text:
                return
            logging.info("Heard (%s, ASR %.2fs): %s", language or "?", time.perf_counter() - heard_at, text)
            await self.device.send("stt", text=text)
            await self.device.start_speaking()
            self.toolbox.photo_taken = False
            voiced = asyncio.Queue()
            writer = asyncio.create_task(self.think(text, language, voiced))
            try:
                first = True
                while (item := await voiced.get()) is not None:
                    sentence, pcm = item
                    if first:
                        logging.info("First audio %.2fs after speech ended", time.perf_counter() - heard_at)
                        first = False
                    await self.device.send("tts", state="sentence_start", text=sentence)
                    await self.device.play(pcm)
                await writer
            finally:  # wait for LangGraph to save what finished, so an abort can close the rest
                writer.cancel()
                await asyncio.gather(writer, return_exceptions=True)
            await self.device.play(b"", final=True)
        except (APIError, ClientError, ConnectionError, TimeoutError) as exc:
            logging.warning("LM Studio request failed: %s", str(exc) or type(exc).__name__)
            await self.device.stop()
        except Exception:  # keep the session alive for the next turn
            logging.exception("Local reply failed")
            await self.device.stop()
        finally:
            if self.reply is asyncio.current_task():
                self.reply = None

    async def think(self, text, language, voiced):
        """Stream the agent's reply, voicing each sentence as soon as it is complete."""
        speech, lines = self.backend.speech, asyncio.Queue()

        async def voice():  # in its own task: LangGraph only starts a tool step once the stream is read again
            while (sentence := await lines.get()) is not None:
                await voiced.put((sentence, await speech.synthesize(sentence, language)))

        def say(sentences):
            for sentence in sentences:
                lines.put_nowait(sentence)

        voicer = asyncio.create_task(voice())
        try:
            sentences, message = Sentences(), None
            async for chunk, meta in self.agent().astream({"messages": [HumanMessage(text)]}, self.config,
                                                          stream_mode="messages"):
                if meta.get("langgraph_node") != "model" or not isinstance(chunk, AIMessageChunk):
                    continue
                if chunk.id != message:  # a new model call after tools: finish the previous one's words
                    say(sentences.flush())
                    message = chunk.id
                say(sentences.feed(chunk.text))
                if chunk.tool_call_chunks:  # words before a tool call are complete: say them while it runs
                    say(sentences.flush())
            say(sentences.flush())
            lines.put_nowait(None)
            await voicer
        finally:
            voicer.cancel()
            voiced.put_nowait(None)
