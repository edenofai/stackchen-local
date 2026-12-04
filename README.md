# StackChan Voice Agent

![StackChan, The Local Agent Saga. A smiling robot towers over a keycap city at sunset.](docs/banners/pocket-kaiju-hero.webp)


A customized stack connects the factory **AI.AGENT** app on your M5Stack StackChan to your Mac. Run the agent locally on Apple Silicon or stream the conversation through OpenAI Realtime.

[Power up](#chapter-1-power-up) · [Choose a voice](#chapter-2-choose-a-voice) · [Connect the robot](#chapter-3-make-contact) · [Try a scene](#chapter-4-try-a-scene) · [Tune StackChan](#chapter-5-tune-stackchan) · [Saga firmware](#chapter-6-saga-firmware)

## Chapter 1. Power up

You’ll need a Mac, Python 3.13 or newer, `uv`, and native Opus. On a fresh checkout, copy the example environment file into `.env`.

```sh
brew install uv opus
git clone https://github.com/edenofai/stackchen-local.git
cd stackchen-local
cp .env.example .env
```

Run `openssl rand -hex 24` and paste the result as `STACKCHAN_TOKEN` in `.env`. The same token goes in the robot’s connection URL. [Example environment file](.env.example)

## Chapter 2. Choose a voice

Run one bridge at a time. Stop the running bridge before switching modes.

### Local on Apple Silicon

Qwen3-ASR listens, an LM Studio model handles the conversation, and Kokoro speaks. Audio, photos, and reasoning stay on your Mac. Add `TAVILY_API_KEY` to send web searches to Tavily.

Start LM Studio’s server at `http://127.0.0.1:1234` from its **Developer** tab. The bridge uses the model named in `settings.json` under `local.model`. To switch, pick another model under **Local agent** in the [console](#chapter-5-tune-stackchan), which lists LM Studio’s models. Choose one with tool use, and a vision model for camera questions. For faster replies, choose a **Discover** catalog model that honors the bridge’s request to disable thinking. [LM Studio server guide](https://lmstudio.ai/docs/developer/core/server)

```sh
uv sync --locked --extra local
uv run --locked --extra local --env-file .env stackchan --local
```

The first start downloads any missing speech models to `models/` and warms them up. [Qwen3-ASR weights](https://huggingface.co/mlx-community/Qwen3-ASR-0.6B-8bit) · [Kokoro weights](https://huggingface.co/mlx-community/Kokoro-82M-bf16)

### OpenAI Realtime

The default mode streams audio and sends requested photos to `gpt-realtime-2.1`. Web search uses the OpenAI Responses API. Set `OPENAI_API_KEY` in `.env` before launching. [OpenAI model docs](https://developers.openai.com/api/docs/models/gpt-realtime-2.1)

The Realtime model menu in **Settings** offers `gpt-realtime-2.1`, `gpt-realtime-2.1-mini`, and `gpt-realtime-2`.

```sh
uv sync --locked
uv run --locked --env-file .env stackchan
```

## Chapter 3. Make contact

1. Put the Mac and robot on the same trusted LAN. StackChan uses 2.4 GHz Wi-Fi, and the bridge uses HTTP and WebSocket on TCP port `12800`, set by `server.port` in `settings.json`. Allow incoming connections if macOS asks.

2. Set the robot’s XiaoZhi **OTA URL** to the following, using your Mac’s LAN IPv4 address and the token from `.env`. The setting is `wifi` → `ota_url` in NVS. [XiaoZhi firmware lookup](https://github.com/78/xiaozhi-esp32/blob/v2.5.2/main/ota.cc#L51)

   ```text
   http://<MAC-LAN-IP>:12800/xiaozhi/ota/<STACKCHAN_TOKEN>
   ```

   For a stock unit over USB, follow **Method A**’s manual steps. Back up NVS first because the sample CSV replaces the partition, including saved Wi-Fi settings. Use your device’s reported partition size and put the full URL above in the `ota_url,data,string,...` row, including the token. Restore your original backup to undo the change. [USB setup guide](https://github.com/rudyll/stackchan-ai-server#method-a--write-nvs-key-recommended) · [Espressif partition tool](https://docs.espressif.com/projects/esp-idf/en/stable/esp32s3/api-guides/partition-tables.html#partition-tool-parttool-py)
   
3. Reconnect Wi-Fi if needed, open **AI.AGENT**, then tap the screen or say **“Hi, StackChan.”** It shows up as connected on the [console](#chapter-5-tune-stackchan)’s **Home** page. [M5Stack wake-up guide](https://docs.m5stack.com/en/StackChan#ai-agent)

## Chapter 4. Try a scene

| Say | What happens |
| --- | --- |
| “Smile, look left, and say hello.” | StackChan changes expression, turns its head, and speaks. |
| “Nod.” | `nod` tilts the head 8° and back three times. |
| “Shake your head.” | `shake_head` turns the head up to 8° to each side three times, then returns to its starting angle. |
| “What am I holding?” | StackChan takes one photo for the active model. The bridge handles the JPEG in memory. |
| “What’s the weather in Shanghai?” | With web search enabled, StackChan looks it up and names a source. |
| “Good night, StackChan.” | StackChan says goodbye and closes the session. Two minutes of silence also ends it. |

Head movement and camera access depend on the tools the firmware exposes. StackChan’s personality, including the gestures above, is in `prompts/personality.md`. In local mode, **Voice by language** in the console picks the Kokoro voice for each language. [Personality](prompts/personality.md) · [Kokoro voice catalog](https://huggingface.co/mlx-community/Kokoro-82M-bf16/blob/main/VOICES.md)

In local mode, `memory.sqlite` keeps conversation history per robot. Reconnect within five minutes to resume the conversation. After five minutes disconnected, the bridge starts a fresh conversation and retains the earlier history in SQLite.

For smoother gestures and photos taken after the head settles, see [Chapter 6](#chapter-6-saga-firmware).

## Chapter 5. Tune StackChan

The bridge serves a console that shows how StackChan is doing and edits its prompts and settings. Start the bridge, open `http://127.0.0.1:12800/admin`, and enter `STACKCHAN_TOKEN`. The bridge prints this address when it starts. From another device, use your Mac’s LAN address. Opening `/admin#token=<STACKCHAN_TOKEN>` signs in directly.

- **Home** shows StackChan’s connection, battery, Wi-Fi, and firmware alongside the bridge’s active models and log. It refreshes when you return to it and once a minute while visible. The log shows the newest entries first. Use **Warnings and errors only** to filter it.

  ![StackChan Home showing example robot status, bridge configuration, and log entries.](docs/screenshots/console-home.webp)

- **Prompts** lets you edit **Personality** for both modes and **Spoken replies** and **Memory summary** for Local mode. You can also edit their Markdown files in `prompts/`. Saved edits apply from the next conversation. Under **Review**, select **Full system prompt** to open the read-only **System Prompt and Tools** preview. Select **Local** or **Realtime** and toggle **With web search** to inspect each setup. Tool instructions live in code. The bridge checks prompt files at startup and keeps the last valid text if an edit breaks a prompt while it’s running.

  ![StackChan console with the Personality editor open and the Full system prompt option under Review.](docs/screenshots/console-prompts.webp)

- **Settings** edits `settings.json`: the server address, models, and voices, each model and voice from a list. Everything else, such as robot timings and head limits, stays in the code. The bridge reads `settings.json` at startup, so restart the bridge after saving. You can also edit the file by hand. VS Code shows each setting’s description from `settings.schema.json`.

Secrets stay in `.env`. Set `STACKCHAN_SETTINGS` to load a settings file from somewhere else. [Settings](settings.json) · [Prompts](prompts/)

## Chapter 6. Saga firmware

![StackChan turns toward a red origami crane on a lamp-lit workbench.](docs/banners/saga-firmware.webp)

Saga is an optional firmware patch for M5Stack StackChan 1.6.2. It runs on the robot and works with both Local and Realtime. [Saga patch](patches/stackchan-v1.6.2-saga.patch)

- **Head gestures.** For `nod` and `shake_head`, StackChan measures its starting angle, eases through each 400 ms stroke, and updates the servos every 20 ms. It checks the head position before reversing. On older firmware, the bridge can send individual targets over Wi-Fi when both head-angle tools are available. [Bridge gesture code](src/stackchan/tools.py)
- **Still photos.** Once yaw and pitch report idle, StackChan holds new head movements for 200 ms, checks both axes again, and captures a fresh frame. If the head stays busy for six seconds, the photo request fails. The uploader sends directly from the JPEG buffer in chunks of up to 4 KiB. Static network buffers use external RAM to leave room for the upload.
- **Firmware updates.** AI.AGENT still contacts the configured OTA URL for connection settings, server time, and activation. After a successful response it confirms the running firmware and skips any startup firmware offer, including one marked `"force": 1`. To install an offered update yourself, open **SETUP → Firmware → Check for Updates**.

### Build and install

Start in the root of this bridge repository with the ESP-IDF v6.1 environment active. Apply the patch to a fresh checkout of M5Stack’s firmware before fetching dependencies so the build picks up the XiaoZhi changes. These commands build the application for a robot that already has its factory assets.

```sh
saga_patch="$PWD/patches/stackchan-v1.6.2-saga.patch"
git clone https://github.com/m5stack/StackChan.git ../StackChan-firmware
cd ../StackChan-firmware
git checkout --detach 0808a479697b2ad8ce4d5edc3eba243ada8d39bc
git apply --check "$saga_patch" && git apply "$saga_patch"
cd firmware
python3 fetch_repos.py
printf '%s\n' CONFIG_FLASH_NONE_ASSETS=y > sdkconfig.defaults.local
idf.py reconfigure
ninja -C build lang_header
idf.py app
```

The application image is `firmware/build/stack-chan.bin`. A fresh configuration enables `CONFIG_SPIRAM_ALLOW_BSS_SEG_EXTERNAL_MEMORY`. If you reuse an existing `sdkconfig`, enable that setting before rebuilding.

On a configured robot, back up the flash and identify the running OTA slot before writing. Use ESP-IDF’s OTA tool to write the application image to the inactive slot, verify the write, then select that slot and reboot. Open **AI.AGENT** with the bridge running so the firmware can confirm the new slot. [M5Stack build guide](https://github.com/m5stack/StackChan/blob/0808a479697b2ad8ce4d5edc3eba243ada8d39bc/firmware/README.md) · [ESP-IDF OTA tool](https://github.com/espressif/esp-idf/blob/v6.1/components/app_update/otatool.py)

**Hardware check.** A StackChan running Saga 1.6.2 skipped a forced 1.6.1 test offer, confirmed its OTA slot, and connected to the local bridge. It completed a nod and a shake, then uploaded a 320 × 240 JPEG that the Mac decoded.

## Behind the story

The bridge handles XiaoZhi connections, and both backends share the same device tools. [Bridge](src/stackchan/server.py) · [Local](src/stackchan/local.py) · [Realtime](src/stackchan/realtime.py) · [Device tools](src/stackchan/tools.py) · [Console](src/stackchan/admin.py)

Run the tests on an Apple Silicon Mac without a robot, models, or API credits.

```sh
uv run --locked --extra local python -m unittest discover -s tests -v
```

After changing the settings models in `src/stackchan/settings.py`, regenerate the schema with `uv run --locked python -m stackchan.settings`.
