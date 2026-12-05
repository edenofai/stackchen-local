"""Local backend: WebRTC VAD -> Qwen3-ASR -> LangChain agent on LM Studio -> Kokoro, on this Mac."""

import asyncio
import contextlib
import logging
import time

from aiohttp import ClientError
from langchain_core.messages import AIMessageChunk, HumanMessage
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from openai import APIError

from . import agent, lmstudio
from .battery import LEVEL_PLACEHOLDER, fill_battery_level
from .sentences import Sentences
from .settings import settings
from .status import row
from .tools import Toolbox
from .vad import RATE, Endpointer


STEPS = 12  # agent graph steps per reply: about five model calls with tool rounds between them
# The firmware sleeps once it has been idle this many seconds with no session open. A robot away this long has
# (on battery) slept, and its next connection, from a tap or the wake word, starts a new, blank conversation.
SLEEP = 300
CHECK = 10  # seconds Home reuses LM Studio's answer about the model


def loaded(seconds):
    return None if seconds is None else f"Loaded in {seconds:.1f}s"


class Local:
    mic_rate = RATE  # the endpointer's rate, which Qwen3-ASR also expects
    visemes = True  # Kokoro times every phoneme, so the robot's mouth can follow the words

    def __init__(self, speech, prompts, model, url, memory, reasoning):
        self.speech, self.prompts, self.model, self.url, self.memory_path = speech, prompts, model, url, memory
        self.reasoning = reasoning
        self.stack = contextlib.AsyncExitStack()
        self.search = None
        self.checked = (float("-inf"), None)  # when Home last asked LM Studio, and the row it made

    async def start(self):
        # The copy of the model to use. The startup lines, from describe(), say if LM Studio is down or lacks it.
        with contextlib.suppress(ClientError, TimeoutError, ValueError, KeyError):
            self.model = lmstudio.pick(await lmstudio.models(self.url), self.model)
        self.chat = agent.chat_model(self.url, self.model, self.reasoning)
        self.search = agent.tavily_search()
        self.memory = await self.stack.enter_async_context(AsyncSqliteSaver.from_conn_string(str(self.memory_path)))
        # Per robot: how many conversations it has started, and when it was last connected.
        await self.memory.conn.execute(
            "CREATE TABLE IF NOT EXISTS robots (device TEXT PRIMARY KEY, wakes INTEGER NOT NULL, seen REAL NOT NULL)")
        await self.speech.load()

    async def stop(self):
        await self.stack.aclose()

    async def battery_speech(self, instructions, facts, level):
        instructions += (f"\nWrite {LEVEL_PLACEHOLDER} exactly once in the opening sentence in place of the whole "
                         f"battery percentage, including the unit. Example: I only have {LEVEL_PLACEHOLDER} battery left.")
        line = await lmstudio.battery_line(self.url, self.model, self.reasoning, instructions, facts)
        line = fill_battery_level(level, line)
        pcm, _ = await self.speech.synthesize(line, "english", mouth_cues=False)
        return line, pcm

    async def describe(self):
        """The rows Home shows about this backend."""
        return [row("Mode", "Local"), await self.model_row(),
                row("Speech recognition", settings.speech.asr.rsplit("/", 1)[-1], loaded(self.speech.ready.get("asr"))),
                row("Speech synthesis", settings.speech.tts.rsplit("/", 1)[-1], loaded(self.speech.ready.get("tts"))),
                row("Web search", "Tavily") if self.search
                else row("Web search", "Off", "Set TAVILY_API_KEY to turn it on")]

    async def model_row(self):
        """The language model and what LM Studio says about it, asked at most every CHECK seconds."""
        asked, cached = self.checked
        if time.monotonic() - asked < CHECK:
            return cached
        try:
            listed = await lmstudio.models(self.url, timeout=3)
        except (ClientError, TimeoutError, ValueError, KeyError):
            found = row("Language model", self.model, f"LM Studio isn't answering at {self.url}", problem=True)
        else:
            model = next((model for model in listed if model["id"] == self.model), None)
            found = (row("Language model", self.model, "LM Studio doesn't list it", problem=True) if model is None
                     else row("Language model", self.model, " · ".join(filter(None, [
                         "Loaded" if model["loaded"] else "Not loaded yet", model["vision"] and "vision",
                         "tool use" if model["tools"] else "no tool use"]))))
        self.checked = (time.monotonic(), found)
        return found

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
        backend.prompts.reload()  # prompts edited since the last conversation apply from this one
        self.toolbox = Toolbox(device, backend.prompts, backend.search)
        self.photo = agent.Photo()
        self.system = self.toolbox.instructions(spoken=True)
        self.summary = agent.summarizer(backend.chat, backend.prompts["local/memory-summary"])
        # A conversation lasts until the robot sleeps, so it survives reconnects and bridge restarts. One message's
        # tool calls run together, though movements and the photo take turns, in order, in the Toolbox.
        self.config = {"configurable": {"thread_id": thread}, "recursion_limit": STEPS}
        self.vad = Endpointer()
        self.reply = None
        device.turn_busy = lambda: self.reply is not None or bool(self.vad.speech)

    def agent(self):
        backend = self.backend
        return agent.build(backend.chat, self.toolbox, self.photo, self.system, backend.memory, self.summary)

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
                spoken = []
                while (item := await voiced.get()) is not None:
                    sentence, pcm, cues = item
                    if not spoken:
                        logging.info("First audio %.2fs after speech ended", time.perf_counter() - heard_at)
                    spoken.append(sentence)
                    await self.toolbox.speaking()
                    if settings.speech.show_speech_bubble:
                        await self.device.send("tts", state="sentence_start", text=sentence)
                    await self.device.play(pcm, cues=cues)
                await writer
            finally:  # wait for LangGraph to save what finished, so an abort can close the rest
                writer.cancel()
                await asyncio.gather(writer, return_exceptions=True)
            await self.device.play(b"", flush=True)
            if spoken:
                logging.info("Replied: %s", " ".join(spoken))
            await self.device.stop()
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
                pcm, cues = await speech.synthesize(sentence, language, mouth_cues=self.device.visemes)
                await voiced.put((sentence, pcm, cues))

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
