# StackChan Realtime agent

Talk to an M5Stack StackChan running its factory **AI.AGENT** app. A Python process on your Mac bridges the robot's microphone and speaker to OpenAI's `gpt-realtime-2.1` over a WebSocket. Speech audio goes to OpenAI. The API key stays on the Mac. The model can send a facial expression and, when the robot advertises its head tool, request a servo movement. [OpenAI model](https://developers.openai.com/api/docs/models/gpt-realtime-2.1) · [M5Stack firmware](https://github.com/m5stack/StackChan/tree/main/firmware)

## Run on your Mac

You need Python 3.13 or newer, `uv`, native `libopus`, and an OpenAI API key with Realtime access. On macOS, Homebrew provides `uv` and `opus`. From this directory run `uv sync --locked`.

On this Mac, the project-local `.env` already contains a generated robot token. Fill in `OPENAI_API_KEY` with your OpenAI project key. On a fresh checkout, create `.env` using the layout below and generate the token with `openssl rand -hex 24`. Keep the same robot token across restarts.

```dotenv
OPENAI_API_KEY=your-openai-project-key
STACKCHAN_TOKEN=your-generated-robot-token
```

```sh
uv run --env-file .env stackchan
```

The bridge listens on TCP port 12800. Use a trusted local network for the Mac and robot because the factory LAN connection uses HTTP and WebSocket. OpenAI sessions start when a robot opens the voice connection. If macOS prompts for network access, allow incoming connections for the bridge.

## Connect the robot

1. Find the Mac's Wi-Fi IPv4 address in **System Settings → Wi-Fi → Details → TCP/IP**. Build this URL with that address and the actual robot token from `.env`.

   ```text
   http://<MAC-LAN-IP>:12800/xiaozhi/ota/<STACKCHAN_TOKEN>
   ```

2. Set the device's XiaoZhi **OTA URL** to that complete URL. This firmware setting tells the robot where to request its WebSocket connection details. The firmware reads NVS namespace `wifi`, string key `ota_url`. If you already have a way to edit that setting, changing this single value is sufficient. [Firmware URL lookup](https://github.com/78/xiaozhi-esp32/blob/v2.5.2/main/ota.cc#L51)

   For a stock unit, the community guide documents a USB procedure under **Method A → Manual steps**. Back up the current NVS partition before writing. The guide's minimal CSV replaces that partition, including saved Wi-Fi settings. In its `ota_url,data,string,...` row, use the **full URL above including the token**. The guide's interactive injector generates a different URL. Use the partition size reported by your device. To revert, restore the original NVS backup. [USB procedure](https://github.com/rudyll/stackchan-ai-server#method-a--write-nvs-key-recommended) · [Espressif partition read and write commands](https://docs.espressif.com/projects/esp-idf/en/stable/esp32s3/api-guides/partition-tables.html#partition-tool-parttool-py)

3. Reconnect StackChan to 2.4 GHz Wi-Fi if needed, open **AI.AGENT**, and tap the screen or say **“Hi, StackChan.”** The Mac should log `Device connected to gpt-realtime-2.1`. Try **“Smile, look a little to your left, and say hello.”** You should see the expression and movement and hear a spoken reply. [Factory agent guide](https://docs.m5stack.com/en/StackChan#ai-agent)

## Customize the agent

Use `uv run --env-file .env stackchan --instructions-file personality.txt` to supply your own UTF-8 prompt. For example, “You are Miso, a bilingual desk companion. Answer briefly in the language I speak. Smile when greeting me and use your head tool when I ask you to look somewhere.”

| Agent tool | Device behavior |
| --- | --- |
| `look(yaw, pitch)` | Moves the head in degrees. Negative yaw turns toward the robot's left. The bridge accepts yaw from −128° to 128° and pitch from 5° to 85°, and waits for the device's MCP reply. |
| `show_emotion(emotion)` | Sends a factory expression to the screen. Available values are `neutral`, `happy`, `angry`, `sad`, `sleepy`, and `doubtful`. The protocol provides no display acknowledgement. |
| `search_web(query)` | Looks up current public facts and returns a cited answer. StackChan is instructed to search automatically for changing information and name its source aloud. |
| `take_photo()` | On a visual request such as “What am I holding?”, the robot sends one JPEG through the Mac to the active OpenAI Realtime conversation. The bridge holds the image in memory and discards its local copy after forwarding it. Asking the head to turn uses the movement tool alone. |

[M5Stack servo limits](https://docs.m5stack.com/en/StackChan#note) · [Firmware expression mapping](https://github.com/m5stack/StackChan/blob/main/firmware/main/hal/board/stackchan_display.cc#L297)

Web lookups use the same API key with `gpt-5.4-mini` and the Responses API. Each lookup permits one hosted search call. As of December 2, 2026, the search fee is US$0.01 per call plus model token charges. [OpenAI pricing](https://developers.openai.com/api/docs/pricing)

## Test without hardware or API credits

```sh
uv run python -m unittest discover -s tests -v
```

The tests use local WebSockets, a simulated StackChan and OpenAI endpoint, and the real Opus encoder and decoder. A live voice test requires a configured robot and API key.
