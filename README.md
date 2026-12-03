# StackChan Voice Agent

![StackChan, The Local Agent Saga. A smiling robot towers over a keycap city at sunset.](docs/banners/pocket-kaiju-hero.webp)

> A tap wakes the little robot. “Smile, look left, and say hello.”

A Python bridge connects the factory **AI.AGENT** app on your M5Stack StackChan to your Mac. Run the agent locally on Apple Silicon or stream the conversation through OpenAI Realtime.

[Power up](#chapter-1-power-up) · [Choose a voice](#chapter-2-choose-a-voice) · [Connect the robot](#chapter-3-make-contact) · [Try a scene](#chapter-4-try-a-scene)

## Chapter 1. Power up

You’ll need a Mac, Python 3.13 or newer, `uv`, and native Opus. On a fresh checkout, copy the example settings into `.env`.

```sh
brew install uv opus
git clone https://github.com/edenofai/stackchen-local.git
cd stackchen-local
cp .env.example .env
```

Run `openssl rand -hex 24` and paste the result as `STACKCHAN_TOKEN` in `.env`. The same token goes in the robot’s connection URL. [Example environment file](.env.example)

## Chapter 2. Choose a voice

### Local on Apple Silicon

Qwen3-ASR listens, an LM Studio model handles the conversation, and Kokoro speaks. Audio, photos, and reasoning stay on your Mac. Add `TAVILY_API_KEY` to send web searches to Tavily.

Start LM Studio’s server at `http://127.0.0.1:1234` from its **Developer** tab. The bridge defaults to `qwen3.6-35b-a3b`. To switch, pass a tool-capable model ID with `--model` and choose a vision model for camera questions. For faster replies, choose a **Discover** catalog model that honors the bridge’s request to disable thinking. [LM Studio server guide](https://lmstudio.ai/docs/developer/core/server)

```sh
uv sync --locked --extra local
uv run --locked --extra local --env-file .env stackchan --local
```

The first start downloads any missing speech models to `models/` and warms them up. [Qwen3-ASR weights](https://huggingface.co/mlx-community/Qwen3-ASR-0.6B-8bit) · [Kokoro weights](https://huggingface.co/mlx-community/Kokoro-82M-bf16)

### OpenAI Realtime

The default mode streams audio and sends requested photos to `gpt-realtime-2.1`. Web search uses the OpenAI Responses API. Set `OPENAI_API_KEY` in `.env` before launching. [OpenAI model docs](https://developers.openai.com/api/docs/models/gpt-realtime-2.1)

```sh
uv sync --locked
uv run --locked --env-file .env stackchan
```

## Chapter 3. Make contact

1. Put the Mac and robot on the same trusted LAN. StackChan uses 2.4 GHz Wi-Fi, and the bridge uses HTTP and WebSocket on TCP port `12800`. Allow incoming connections if macOS asks.
2. Set the robot’s XiaoZhi **OTA URL** to the following, using your Mac’s LAN IPv4 address and the token from `.env`. The setting is `wifi` → `ota_url` in NVS. [XiaoZhi firmware lookup](https://github.com/78/xiaozhi-esp32/blob/v2.5.2/main/ota.cc#L51)

   ```text
   http://<MAC-LAN-IP>:12800/xiaozhi/ota/<STACKCHAN_TOKEN>
   ```

   For a stock unit over USB, follow **Method A**’s manual steps. Back up NVS first because the sample CSV replaces the partition, including saved Wi-Fi settings. Use your device’s reported partition size and put the full URL above in the `ota_url,data,string,...` row, including the token. Restore your original backup to undo the change. [USB setup guide](https://github.com/rudyll/stackchan-ai-server#method-a--write-nvs-key-recommended) · [Espressif partition tool](https://docs.espressif.com/projects/esp-idf/en/stable/esp32s3/api-guides/partition-tables.html#partition-tool-parttool-py)
3. Reconnect Wi-Fi if needed, open **AI.AGENT**, then tap the screen or say **“Hi, StackChan.”** Look for the device connection in the bridge log. [M5Stack wake-up guide](https://docs.m5stack.com/en/StackChan#ai-agent)

## Chapter 4. Try a scene

| Say | What happens |
| --- | --- |
| “Smile, look left, and say hello.” | StackChan changes expression, turns its head, and speaks. |
| “What am I holding?” | StackChan takes one photo for the active model. The bridge handles the JPEG in memory. |
| “What’s the weather in Shanghai?” | With web search enabled, StackChan looks it up and names a source. |
| “Good night, StackChan.” | StackChan says goodbye and closes the session. Two minutes of silence also ends it. |

Head movement and camera access depend on the tools the firmware exposes. Add `--instructions-file personality.md` to either launch command to try the included personality. Use `--voice` to change the Kokoro voice in local mode. [Example personality](personality.md) · [Kokoro voice catalog](https://huggingface.co/mlx-community/Kokoro-82M-bf16/blob/main/VOICES.md)

In local mode, `memory.sqlite` keeps conversation history per robot. Reconnect within five minutes to resume the conversation. After five minutes disconnected, the bridge starts a fresh conversation and retains the earlier history in SQLite. Use `--memory` to choose another database.

## Behind the story

The bridge handles XiaoZhi connections, and both backends share the same device tools. [Bridge](src/stackchan/server.py) · [Local](src/stackchan/local.py) · [Realtime](src/stackchan/realtime.py) · [Device tools](src/stackchan/tools.py)

Run the tests on an Apple Silicon Mac without a robot, models, or API credits.

```sh
uv run --locked --extra local python -m unittest discover -s tests -v
```
