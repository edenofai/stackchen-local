# StackChan Voice Agent

![StackChan, The Local Agent Saga. A smiling robot towers over a keycap city at sunset.](docs/banners/pocket-kaiju-hero.webp)


A customized stack connects the factory **AI.AGENT** app on your M5Stack StackChan to your Mac. Run the agent locally on Apple Silicon or stream the conversation through OpenAI Realtime.

[Power up](#chapter-1-power-up) · [Choose a voice](#chapter-2-choose-a-voice) · [Connect the robot](#chapter-3-make-contact) · [Try a scene](#chapter-4-try-a-scene) · [Tune StackChan](#chapter-5-tune-stackchan) · [Stackchan Saga Patch](#chapter-6-stackchan-saga-patch)

## Chapter 1. Power up

You’ll need a Mac, Python 3.13 or newer, `uv`, and native Opus. On a fresh checkout, copy the example environment file into `.env`.

```sh
brew install uv opus ffmpeg
git clone https://github.com/edenofai/stackchen-local.git
cd stackchen-local
cp .env.example .env
```

Run `openssl rand -hex 24` and paste the result as `STACKCHAN_TOKEN` in `.env`. The same token goes in the robot’s connection URL. [Example environment file](.env.example)

## Chapter 2. Choose a voice

Run one bridge at a time. Stop the running bridge before switching modes.

### Local on Apple Silicon

Qwen3-ASR listens, an LM Studio model handles the conversation, and Kokoro speaks. Audio, photos, and reasoning stay on your Mac. Add `TAVILY_API_KEY` to send web searches to Tavily.

Start LM Studio’s server at `http://127.0.0.1:1234` from its **Developer** tab. The bridge uses the model named in `settings.json` under `local.model`. To switch, pick another model under **Local agent** in the [console](#chapter-5-tune-stackchan), which lists LM Studio’s models. Choose one with tool use, and a vision model for camera questions. **Reasoning**, also under **Local agent**, sets how much the model thinks before it replies. The default, `low`, makes it call its tools when asked, such as to nod, for about 2 s more per reply. `none` replies fastest but often only says it nodded. Reasoning settings work only with a **Discover** catalog model that honors them. [LM Studio server guide](https://lmstudio.ai/docs/developer/core/server)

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

   Over USB, follow **Method A**’s manual steps. Back up NVS first because the sample CSV replaces the partition, including saved Wi-Fi settings. Use your device’s reported partition size and put the full URL above in the `ota_url,data,string,...` row, including the token. Restore your original backup to undo the change. [USB setup guide](https://github.com/rudyll/stackchan-ai-server#method-a--write-nvs-key-recommended) · [Espressif partition tool](https://docs.espressif.com/projects/esp-idf/en/stable/esp32s3/api-guides/partition-tables.html#partition-tool-parttool-py)
   
3. For phonetic lip-sync in Local mode, nods, head shakes, and steadier photos, install the [Stackchan Saga Patch](#chapter-6-stackchan-saga-patch). You can use stock firmware for voice conversations.

4. Reconnect Wi-Fi if needed, open **AI.AGENT**, then tap the screen or say **“Hi, StackChan.”** It shows up as connected on the [console](#chapter-5-tune-stackchan)’s **Home** page. [M5Stack wake-up guide](https://docs.m5stack.com/en/StackChan#ai-agent)

## Chapter 4. Try a scene

| Say | What happens |
| --- | --- |
| “Smile, look left, and say hello.” | StackChan changes expression, turns its head, and speaks. |
| “Nod.” | `nod` tilts the head 8° and back twice. StackChan keeps talking while it moves. |
| “Shake your head.” | `shake_head` turns the head up to 8° to each side twice, then returns to its starting angle. |
| “What am I holding?” | StackChan takes one photo for the active model. The bridge handles the JPEG in memory. |
| “What’s the weather in New York?” | With web search enabled, StackChan looks it up and names a source. |
| “Good night, StackChan.” | StackChan says goodbye, turns to face forward, and closes the session. It faces forward again when it falls asleep. Two minutes of silence also ends the session. |

StackChan’s personality, including the gestures above, is in `prompts/personality.md`. In local mode, **Voice by language** in the console picks the Kokoro voice for each language. [Personality](prompts/personality.md) · [Kokoro voice catalog](https://huggingface.co/mlx-community/Kokoro-82M-bf16/blob/main/VOICES.md)

With the current Saga firmware, an awake **AI.AGENT** warns once at **20%, 10%, and 5%** as its battery drains. StackChan pulls a sad face and the bridge voices a fresh complaint with the measured charge. If it wakes at 8%, it gives one 8% warning and saves the last one for 5%. Plugging it in resets the warnings. StackChan waits for a gap in conversation and can request a line with the microphone closed. When the bridge is offline you still get the face, and StackChan keeps its usual sleep time. Edit **Low battery** on the console’s **Prompts** page to change the delivery.

In local mode, `memory.sqlite` keeps conversation history per robot. Reconnect within five minutes to resume the conversation. After five minutes disconnected, the bridge starts a fresh conversation and retains the earlier history in SQLite.

## Chapter 5. Tune StackChan

The bridge serves a console that shows how StackChan is doing and edits its prompts and settings. Start the bridge, open `http://127.0.0.1:12800/admin`, and enter `STACKCHAN_TOKEN`. The bridge prints this address when it starts. From another device, use your Mac’s LAN address. Opening `/admin#token=<STACKCHAN_TOKEN>` signs in directly.

- **Home** shows StackChan’s connection, battery, Wi-Fi, and firmware alongside the bridge’s active models and log. It refreshes when you return to it and once a minute while visible. The log shows the newest entries first. Use **Warnings and errors only** to filter it.

  ![StackChan Home showing example robot status, bridge configuration, and log entries.](docs/screenshots/console-home.webp)

- **Prompts** lets you edit **Personality** and **Low battery** for both modes and **Spoken replies** and **Memory summary** for Local mode. You can also edit their Markdown files in `prompts/`. Low-battery edits apply to the next reminder. Other edits apply from the next conversation. Under **Review**, select **Full system prompt** to open the read-only **System Prompt and Tools** preview. Select **Local** or **Realtime** and toggle **With web search** to inspect each setup. Tool instructions live in code. The bridge checks prompt files at startup and keeps the last valid text if an edit breaks a prompt while it’s running.

  ![StackChan console with the Personality editor open and the Full system prompt option under Review.](docs/screenshots/console-prompts.webp)

- **Settings** edits `settings.json`, including the server address, models, the local model’s reasoning, and voices. Under **Local speech**, enable **Show speech bubble** to display each sentence on StackChan’s screen as it speaks. The bubble is off by default. Robot timings and head limits stay in the code. The bridge reads `settings.json` at startup, so restart the bridge after saving. You can also edit the file by hand. VS Code shows each setting’s description from `settings.schema.json`.

Secrets stay in `.env`. Set `STACKCHAN_SETTINGS` to load a settings file from somewhere else. [Settings](settings.json) · [Prompts](prompts/)

## Chapter 6. Stackchan Saga Patch

![StackChan turns toward a red origami crane on a lamp-lit workbench.](docs/banners/saga-firmware.webp)

The Saga patch upgrades M5Stack StackChan 1.6.2. Install it once on the robot to use the features below. [Get the patch](patches/stackchan-v1.6.2-saga.patch)

- **An expressive face.** StackChan brings its emotions to life with a new face and expression set. When thinking, it gazes up and to the left, even while talking.
- **Low-battery wisecracks.** At 20%, 10%, and 5% battery, StackChan puts on a sad face and moves its mouth as it delivers a fresh, sarcastic plea for the charger. If you’re chatting, it waits for a pause.
- **Smoother movement.** StackChan eases into each movement and slows before changing direction. It keeps its own rhythm, even when Wi-Fi is slow.
- **Smoother speech.** StackChan gives speech playback priority over head movement and face animation. Once the head relaxes, it stops asking the servos whether they are moving.
- **A mouth that speaks.** StackChan shapes its mouth to each sound in Local mode, bringing its lips together for P, B, and M. The animation follows its voice and stops when interrupted. In Realtime, its mouth opens and closes as it speaks. 

<details>
<summary>Build and install the patch</summary>

For a robot with its factory assets installed, start in the root of this bridge repository with ESP-IDF v6.1 active.

```sh
saga_patch="$PWD/patches/stackchan-v1.6.2-saga.patch"
saga_check="$PWD/tools/verify_saga_image.py"
git clone https://github.com/m5stack/StackChan.git ../StackChan-firmware
cd ../StackChan-firmware
git checkout --detach 0808a479697b2ad8ce4d5edc3eba243ada8d39bc
git apply --check "$saga_patch" && git apply "$saga_patch"
cd firmware
python3 fetch_repos.py
printf '%s\n' CONFIG_FLASH_NONE_ASSETS=y > sdkconfig.defaults.local
idf.py reconfigure
ninja -C build lang_header
idf.py app && python "$saga_check" build/stack-chan.bin
```

The build checks the speech and servo fixes in the firmware sources. Before flashing, run the image check on the exact `.bin` you will install. It checks the image integrity and the voice fixes and prints the file’s SHA-256. If you reuse an existing `sdkconfig`, enable `CONFIG_SPIRAM_ALLOW_BSS_SEG_EXTERNAL_MEMORY` before building.

Back up the robot’s flash and identify its active firmware slot. Use ESP-IDF’s OTA tool to write the image to the other slot. Verify the write, select that slot, and reboot. With the bridge running, open **AI.AGENT** so the robot can confirm the installation. [M5Stack build guide](https://github.com/m5stack/StackChan/blob/0808a479697b2ad8ce4d5edc3eba243ada8d39bc/firmware/README.md) · [ESP-IDF OTA tool](https://github.com/espressif/esp-idf/blob/v6.1/components/app_update/otatool.py)

On hardware, we verified the flashed image by reading it back. StackChan negotiated lip-sync, played English and Mandarin replies with mouth cues, and returned to listening after each phrase. Earlier hardware checks covered skipping a forced update at startup, nodding, shaking the head, and sending a 320 × 240 photo to the Mac.

</details>

## Behind the story

The bridge handles XiaoZhi connections, and both backends share the same device tools. [Bridge](src/stackchan/server.py) · [Local](src/stackchan/local.py) · [Realtime](src/stackchan/realtime.py) · [Device tools](src/stackchan/tools.py) · [Console](src/stackchan/admin.py)

Run the bridge tests on an Apple Silicon Mac without a robot, models, or API credits.

```sh
uv run --locked --extra local python -m unittest discover -s tests -v
```

Run the firmware host tests from the root of the patched **StackChan firmware checkout**. They cover mouth timing after a playback stall, the final pose as the speaker buffer drains, and head movement.

```sh
cmake -S firmware/tests -B build/tests
cmake --build build/tests
ctest --test-dir build/tests --output-on-failure
```

After changing the settings models in `src/stackchan/settings.py`, regenerate the schema with `uv run --locked python -m stackchan.settings`.
