# StackChan voice agent

Talk to an M5Stack StackChan running its factory **AI.AGENT** app. A Python process on your Mac speaks the robot's XiaoZhi protocol and answers with one of two backends:

- **OpenAI Realtime** (default): the robot's microphone audio streams to `gpt-realtime-2.1` and its spoken reply streams back. The API key stays on the Mac. [OpenAI model](https://developers.openai.com/api/docs/models/gpt-realtime-2.1)
- **Local** (`--local`): speech and reasoning run on this Mac. [Qwen3-ASR](https://github.com/Neywa-Labs/mlx-audio/tree/main/mlx_audio/stt/models/qwen3_asr) transcribes, a [LangChain](https://docs.langchain.com/oss/python/langchain/overview) agent on an [LM Studio](https://lmstudio.ai) model reasons, calls tools and remembers, and [Kokoro](https://huggingface.co/mlx-community/Kokoro-82M-bf16) speaks. Speech runs on MLX through mlx-audio. Only web searches leave the Mac, through [Tavily](https://tavily.com).

Either way the model can change the robot's facial expression, turn its head, and take a photo when the robot advertises those tools. [M5Stack firmware](https://github.com/m5stack/StackChan/tree/main/firmware)

## Set up

You need Python 3.13 or newer, `uv`, and native `libopus` (Homebrew: `brew install uv opus`). Create `.env` with a robot token from `openssl rand -hex 24`, and keep it across restarts. The OpenAI key is needed only for the Realtime backend.

```dotenv
OPENAI_API_KEY=your-openai-project-key
STACKCHAN_TOKEN=your-generated-robot-token
```

### OpenAI Realtime

```sh
uv sync --locked
uv run --env-file .env stackchan
```

### Local on Apple Silicon

1. In LM Studio, start the server on `http://127.0.0.1:1234` (**Developer → Start server**) with a tool-capable vision model. The default, `qwen3.6-35b-a3b`, matches either `qwen3.6-35b-a3b-mlx` or `qwen/qwen3.6-35b-a3b`. Pick another with `--model <LM Studio model id>`, such as `qwen/qwen3.8-27b`.
   Thinking must be off for speech. Every request sends `reasoning_effort: "none"`, but LM Studio applies it only to models added from its catalog (**Discover**), which carry a thinking switch. A model that still thinks starts talking seconds late and can speak its reasoning aloud.
2. For web search, add `TAVILY_API_KEY=...` to `.env`. The free tier covers 1,000 searches a month. Without the key, StackChan answers without searching.
3. Install the local extra and run:

   ```sh
   uv sync --extra local
   uv run --extra local --env-file .env stackchan --local
   ```

The speech models live in `models/`: `Qwen3-ASR-0.6B-8bit` (about 1 GB) and `Kokoro-82M-bf16` (about 330 MB). If a folder is missing, the first start downloads it from Hugging Face. Where that is slow, download the same repositories from ModelScope into `models/<name>`. Startup warms both models so the first reply is as fast as the rest.

Each turn goes through four stages. WebRTC VAD ends the turn after about 0.5 s of silence; push-to-talk ends it when you release. Qwen3-ASR transcribes the turn and detects its language. The agent's reply streams in, and each finished sentence goes to Kokoro and plays while the next is generated. Words before a tool call play while the tool runs. The log prints ASR time and time to first audio for every turn.

StackChan remembers the conversation until it sleeps. Conversations are stored per robot, by the `Device-Id` the firmware sends, in `memory.sqlite` (`--memory` moves it), so a conversation survives reconnects and bridge restarts. The firmware sleeps after 5 idle minutes with no session open, and its wake shows up only as a new connection. So when a robot reconnects after at least 5 minutes away, it starts a new, blank conversation. Earlier conversations stay in the file but are never read again. Once a conversation outgrows about 6,000 tokens, older turns are folded into a summary and the last 20 messages are kept verbatim. Delete the file to erase every conversation. Camera photos are never written to it.

Kokoro speaks English, Mandarin, Spanish, French, Italian, and Portuguese, following the language Qwen3-ASR heard. Replies containing Chinese characters always use the Mandarin voice. Other languages fall back to the English voice. `--voice zf_xiaoxiao` replaces the voice for that voice's language, which is set by its first letter (see [VOICES.md](https://huggingface.co/mlx-community/Kokoro-82M-bf16/blob/main/VOICES.md)).

## Connect the robot

The bridge listens on TCP port 12800. Use a trusted local network for the Mac and robot because the factory LAN connection uses HTTP and WebSocket. If macOS prompts for network access, allow incoming connections.

1. Find the Mac's Wi-Fi IPv4 address in **System Settings → Wi-Fi → Details → TCP/IP**. Build this URL with that address and the actual robot token from `.env`.

   ```text
   http://<MAC-LAN-IP>:12800/xiaozhi/ota/<STACKCHAN_TOKEN>
   ```

2. Set the device's XiaoZhi **OTA URL** to that complete URL. This firmware setting tells the robot where to request its WebSocket connection details. The firmware reads NVS namespace `wifi`, string key `ota_url`. If you already have a way to edit that setting, changing this single value is sufficient. [Firmware URL lookup](https://github.com/78/xiaozhi-esp32/blob/v2.5.2/main/ota.cc#L51)

   For a stock unit, the community guide documents a USB procedure under **Method A → Manual steps**. Back up the current NVS partition before writing. The guide's minimal CSV replaces that partition, including saved Wi-Fi settings. In its `ota_url,data,string,...` row, use the **full URL above including the token**. The guide's interactive injector generates a different URL. Use the partition size reported by your device. To revert, restore the original NVS backup. [USB procedure](https://github.com/rudyll/stackchan-ai-server#method-a--write-nvs-key-recommended) · [Espressif partition read and write commands](https://docs.espressif.com/projects/esp-idf/en/stable/esp32s3/api-guides/partition-tables.html#partition-tool-parttool-py)

3. Reconnect StackChan to 2.4 GHz Wi-Fi if needed, open **AI.AGENT**, and tap the screen or say **“Hi, StackChan.”** The Mac should log `Device connected to ...`. Try **“Smile, look a little to your left, and say hello.”** You should see the expression and movement and hear a spoken reply. [Factory agent guide](https://docs.m5stack.com/en/StackChan#ai-agent)

A conversation ends when you say goodbye or ask StackChan to sleep, or after 120 seconds in which nobody speaks, as on XiaoZhi's own server. The bridge then closes the session and the robot goes idle until you tap it or say the wake word. The firmware lets only an idle robot with no open session sleep, after 5 idle minutes. On USB power it never sleeps unless **Allow auto power off while charging** is on in the robot's AI agent settings, and that setting also powers it off after the idle time chosen there. [Firmware sleep check](https://github.com/78/xiaozhi-esp32/blob/v2.5.2/main/application.cc#L1300)

## Customize the agent

Add `--instructions-file personality.md` to supply your own UTF-8 prompt to either backend. For example, “You are Miso, a bilingual desk companion. Answer briefly in the language I speak. Smile when greeting me and use your head tool when I ask you to look somewhere.”

| Agent tool | Device behavior |
| --- | --- |
| `look(yaw, pitch)` | Moves the head in degrees. Negative yaw turns toward the robot's left. The bridge accepts yaw from −128° to 128° and pitch from 5° to 85°, and waits for the device's MCP reply. |
| `show_emotion(emotion)` | Sends a factory expression to the screen. Available values are `neutral`, `happy`, `angry`, `sad`, `sleepy`, and `doubtful`. The protocol provides no display acknowledgement. |
| `end_conversation()` | Called when you say goodbye or good night or ask StackChan to sleep. After the spoken goodbye the bridge closes the session, so the robot goes idle and can sleep. |
| `search_web(query)` | Looks up current public facts and returns a cited answer, through OpenAI web search in Realtime mode and Tavily in local mode. StackChan is instructed to search automatically for changing information and name its source aloud. |
| `take_photo()` | On a visual request such as “What am I holding?”, the robot sends one JPEG to the Mac, which forwards it to the active model. In local mode the model sees only the newest photo. The bridge holds images in memory only and never stores them. Asking the head to turn uses the movement tool alone. |

[M5Stack servo limits](https://docs.m5stack.com/en/StackChan#note) · [Firmware expression mapping](https://github.com/m5stack/StackChan/blob/main/firmware/main/hal/board/stackchan_display.cc#L297)

In Realtime mode, web lookups use the OpenAI key with `gpt-5.4-mini` and the Responses API. Each lookup permits one hosted search call. As of December 2, 2026, the search fee is US$0.01 per call plus model token charges. [OpenAI pricing](https://developers.openai.com/api/docs/pricing)

## Code layout

| Module | Role |
| --- | --- |
| `server.py` | OTA bootstrap, device WebSocket handshake, camera upload route |
| `device.py` | One robot session: MCP calls, microphone events, paced Opus playback, hanging up when the conversation ends |
| `audio.py` · `camera.py` | XiaoZhi Opus framing · the one-shot JPEG upload |
| `tools.py` | Device tool schemas, shared instructions, and tool execution for both backends |
| `realtime.py` · `search.py` | OpenAI Realtime backend · its OpenAI web search |
| `local.py` | Local backend: turn-taking, streaming replies into speech, interruptions, a new conversation per wake |
| `agent.py` | LangChain agent on LM Studio: tools, SQLite memory and summaries, Tavily search, photos |
| `vad.py` · `speech.py` · `sentences.py` | WebRTC endpointing · Qwen3-ASR and Kokoro on one MLX thread · speakable sentences |

## Test without hardware, models, or API credits

```sh
uv run --extra local python -m unittest discover -s tests -v
```

The tests use local WebSockets, a simulated StackChan, mock OpenAI, LM Studio and Tavily endpoints, a stand-in for the speech models, a temporary memory database, and the real Opus encoder and decoder. A live voice test needs a configured robot.
