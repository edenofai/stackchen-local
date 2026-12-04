# StackChan phonetic lip-sync

In Local mode StackChan’s mouth shapes each sound as the speaker plays it. Kokoro already knows which phoneme it speaks when, so the bridge turns that timing into three mouth poses for every 120 ms of audio and sends them inside the audio packets. The [Saga firmware patch](../patches/stackchan-v1.6.2-saga.patch) draws the mouth from those poses, timed against the speaker. Realtime has no phoneme timing, so there the mouth opens and closes.

## 1. The face

AI.AGENT uses a new `saga` skin (`firmware/main/stackchan/avatar/skins/saga/`) in honey amber (`#FFC24A`) on black, whether idle, in Local or in Realtime. Other apps keep the stock white skin.

**Mouth.** One filled, anti-aliased outline. Sizes are pixels on the 320 × 240 display. The mouth is centred at (160, 146), and drop moves it down.

| Id | Pose | Sounds | Width × height | Drop | Mood gain |
| ---: | --- | --- | ---: | ---: | ---: |
| 0 | REST | Silence, punctuation | 76 × 4 | 0 | 1.00 |
| 1 | CLOSED | P, B, M | 76 × 4 | 0 | 1.00 |
| 2 | NARROW | Other consonants | 36 × 8 | 0 | 0.60 |
| 3 | EE | `i ɪ e j` | 88 × 14 | 0 | 0.72 |
| 4 | AH | `a ɑ æ ʌ ɔ` | 54 × 34 | 5 | 0.34 |
| 5 | OO | `u ʊ w y` | 25 × 27 | 3 | 0.05 |
| 6 | EH | `ɛ` | 65 × 25 | 4 | 0.56 |
| 7 | SCHWA | `ə ɚ ɜ` | 48 × 25 | 4 | 0.49 |
| 8 | OH | `o ø` | 39 × 33 | 5 | 0.12 |

The emotion bends, shifts and narrows the mouth, scaled by each pose’s mood gain, so a happy OO stays round. Happy lifts the corners 12 px, Sad lowers them 10 px, Angry presses the mouth 6 px narrower, and Sleepy is 12 px narrower and 3 px lower.

The mouth moves on a critically damped spring: 90 s⁻¹ toward a speech pose (87% of the way in 40 ms) and 32 s⁻¹ back to rest. P, B and M snap the lips shut at once, so a closure shows even when it lasts a single pose. The mouth updates every 20 ms and runs 60 ms ahead of the sound, as lips do.

**Eyes.** The stock eyes in amber, with the stock blink, breath and emotion looks.

**Thinking** (`doubtful`). The eyes snap to one look and hold it, with no blink, until the emotion changes: both dots up and aside at (99, 99) and (239, 99), open 95% and 82%, turned 5° outward, under two 3.4 px brows from (80, 82) past (88, 80) to (98, 86) and from (222, 90) past (232, 84) to (240, 86). The mouth rests at 52 × 4, 6 px right and 1 px low, tilted −1°. Speech through it keeps a fifth of that narrowing.

## 2. Timing from Kokoro

`Speech.synthesize` in [speech.py](../src/stackchan/speech.py) returns the PCM and its cues together. It runs Kokoro’s pipeline directly (`tts._get_pipeline(voice[0])(text, voice=voice)`), because `generate` throws the timing away. Each result carries its phonemes and one duration per sound, in units of 600 samples (25 ms at 24 kHz), plus one unit count at each end for the silence there. The audio is exactly 600 × the sum of the durations.

Every Kokoro voice gets phonetic shapes, since all languages share one phoneme vocabulary. If the timing ever fails to add up (a library change), that sentence falls back to loudness: SCHWA where the sound is audible, REST where it is not.

## 3. Phonemes to poses

[visemes.py](../src/stackchan/visemes.py) has no model dependency.

- `SOUNDS` gives a pose to every symbol Kokoro can speak. A test compares it with the model’s vocabulary, so a new symbol cannot slip through unclassified.
- Kokoro’s one-letter diphthongs glide between two poses, half the time each: `A` EH→EE, `I` AH→EE, `O` OH→OO, `Q` SCHWA→OO, `W` AH→OO, `Y` AH→EE.
- Stress marks give their time to the sound after them. Length, aspiration, palatalisation and tone marks give theirs to the sound before.
- Symbols outside the vocabulary are skipped, as Kokoro skips them.

`Device.play` in [device.py](../src/stackchan/device.py) keeps the cues on the same sample timeline as the PCM it queues. Each 120 ms frame has three 960-sample slots. A slot that holds the midpoint of a P, B or M is CLOSED. Otherwise it takes the pose that fills most of it. Because slots sit at fixed sample positions, the result does not depend on how the audio was split into sentences or calls. An interrupted reply drops its audio and cues together.

## 4. On the wire

The robot’s hello carries `features.saga_viseme_v1: true`. Only the Local backend echoes it back, and both ends require the literal boolean. Without the echo the audio is plain Opus, so Realtime and an older bridge are unaffected.

In a negotiated session every downlink audio payload starts with a big-endian 16-bit word `0x0ABC`: the poses for the first, second and last third of the frame. CLOSED, EE, OO is `01 35`, then the Opus data. The word is inside the payload, so the framing of WebSocket versions 1, 2 and 3 does not change. The firmware drops a packet whose word has a spare bit set or a pose above 8.

## 5. In the firmware

**Clock** (`stackchan/lipsync/viseme.h`). The speaker task tells a `VisemeClock` about each frame just before writing it to the codec: `start = max(now + 10 ms, end of the previous frame)`. Writes block on a 60 ms DMA ring, so a frame written while another plays starts exactly where that one ends, and after an underrun the next frame re-anchors itself. The clock keeps the last four frames. `ResetDecoder` clears it. Opening, closing or losing the audio channel turns lip-sync off until the next hello.

**Mouth** (`SagaMouth`). Each update asks the clock for the pose 60 ms ahead. The next frame’s poses can arrive after that lead has reached into it; the mouth then holds its pose until they do. With no posed speech playing, it is open (SCHWA) at weight 30 and above and closed otherwise. Because it follows the clock and not the speaking status, it keeps moving through the half second of audio that plays after `tts stop`.

The outline is filled into a 112 × 72 8-bit image that LVGL tints amber. It is redrawn only when the pose has moved a quarter pixel, and only the changed rows are sent to the display. The shape tables, spring and fill (`stackchan/lipsync/face.{h,cpp}`) are plain C++ and run in the host tests.

**Update task** (`hal.cpp`). While a voice session is active, the head and the mouth update every 20 ms. The rest of the face keeps the stock 120 ms cadence.

**Realtime.** The stock `SpeakingModifier` still toggles the mouth’s weight, which the mouth reads as open or closed and eases with the same spring. When lip-sync is negotiated, the modifier is not started.

## 6. Checks

- `uv run --locked --extra local python -m unittest discover -s tests` covers the pose table against Kokoro’s vocabulary, stress, tone and diphthong timing, the slot rule across slot and frame edges, the `01 35` packet, negotiation in Local and its absence in Realtime, and an interrupted reply.
- `cmake -S firmware/tests -B build/tests && cmake --build build/tests && ctest --test-dir build/tests` covers the same `01 35` packet, the clock (chained frames, underrun, reset), the pose table, the spring and the fill.
- Before flashing, run `python tools/verify_saga_image.py <image.bin>` as [AGENTS.md](../AGENTS.md) requires.

## 7. To judge on the robot

- **Picture lead.** `kLeadUs` in `saga.cpp` (60 ms). Raise it if the lips look late, lower it if they look early.
- **Output latency.** `kOutputLatencyUs` in `viseme.h` (10 ms) is the time from a codec write to sound after silence.
- **Mouth size.** The sizes above were approved on a monitor. If the mouth reads large at arm’s length, scale the widths and heights in `kShapes` in `face.cpp`.
