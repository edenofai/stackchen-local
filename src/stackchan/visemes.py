"""Mouth shapes for lip-sync: Kokoro's phonemes and their durations become one pose per 40 ms of audio."""

from .audio import RATE, SAMPLES


REST, CLOSED, NARROW, EE, AH, OO, EH, SCHWA, OH = range(9)  # the pose ids the Saga firmware draws
UNIT = RATE // 40  # samples in one Kokoro duration unit (25 ms)
SLOT = SAMPLES // 3  # samples one pose is shown for (40 ms): three to an audio frame

# Every symbol in Kokoro's vocabulary, which all of its voices share.
SOUNDS = {symbol: pose for pose, symbols in (
    (REST, ';:,.!?—…"()“” '),
    (CLOSED, "pbm"),  # the lips meet
    (NARROW, "fvθðszʃʒɕʂçxhɣχʁʔtdnlkɡcqɟʈɖʦʨʧʤʣʥꭧŋɲɳɴɹɻrɾɽʎʝɰʋβɸST"),  # every other consonant
    (EE, "iɪejɨᵻ"),
    (EH, "ɛ"),
    (AH, "aɑæʌɐɔɒ"),
    (SCHWA, "əɚɜɤᵊɯ"),
    (OO, "uʊwyɥ"),
    (OH, "oøœ"),
) for symbol in symbols}
# Kokoro writes each English diphthong as one letter. The mouth moves from the first pose to the second.
GLIDES = {"A": (EH, EE), "I": (AH, EE), "O": (OH, OO), "Q": (SCHWA, OO), "W": (AH, OO), "Y": (AH, EE)}
BEFORE = "ˈˌ"  # stress marks: their time belongs to the sound that follows
AFTER = "ːʰʲ̃ᵝ↓→↗↘"  # length, aspiration, nasality and tone: their time belongs to the sound before
# Measured on Kokoro's audio: each sound is heard about 45 ms before its durations say. A break of up to 75 ms
# between two words is already the next word: its vowel sounding, or its stop closing (the lips shut there before
# a P, B or M). From 100 ms it is a real pause.
EARLY = RATE * 45 // 1000  # samples every pose is moved ahead, out of the silence that starts each result
GAP = 3 * UNIT  # the longest break between two sounds that is not a pause: its time goes to the next sound


def spans(phonemes, durations, vocab, samples):
    """Return a (pose, samples) run for each sound in one Kokoro result, in order and covering all its audio.

    Kokoro drops the symbols its vocabulary lacks, then predicts a duration for each one left and for the
    silence at either end. Returns None if timing is missing or does not account for the audio."""
    if hasattr(durations, "tolist"):
        durations = durations.tolist()
    if not isinstance(phonemes, str) or not isinstance(durations, (list, tuple)):
        return None
    symbols = [symbol for symbol in phonemes if symbol in vocab]
    if (len(durations) != len(symbols) + 2 or any(type(n) is not int or n <= 0 for n in durations)
            or sum(durations) * UNIT != samples):
        return None
    early = min(EARLY, durations[0] * UNIT)
    runs, pause, stress = [], durations[0] * UNIT - early, 0  # pause: silence not yet given to a run
    for symbol, units in zip(symbols, durations[1:-1]):
        if SOUNDS.get(symbol) == REST or (symbol in AFTER and (pause or not runs)):
            pause += units * UNIT
        elif symbol in AFTER:
            runs[-1][1] += units * UNIT
        elif symbol in BEFORE:
            stress += units * UNIT
        else:
            length, stress = units * UNIT + stress, 0
            if runs and pause <= GAP:  # a break between two words, not a pause
                length, pause = length + pause, 0
            if pause:
                runs.append([REST, pause])
                pause = 0
            if glide := GLIDES.get(symbol):
                runs += [[glide[0], length // 2], [glide[1], length - length // 2]]
            else:  # a symbol a newer vocabulary adds is most likely a consonant
                runs.append([SOUNDS.get(symbol, NARROW), length])
    runs.append([REST, pause + stress + durations[-1] * UNIT + early])
    return [tuple(run) for run in runs]


def frame(spans, start):
    """Return the cue word for the audio frame that starts at sample `start`: 0x0ABC, a pose for each 40 ms.

    spans are ordered (pose, first, last) in samples on the same timeline as start, last exclusive. A slot holding the
    middle of a lip closure shows the closure, however brief. Any other slot shows the pose that fills most of
    it, and samples no span covers are at rest."""
    word = 0
    for slot in range(start, start + SAMPLES, SLOT):
        filled, closed = [0] * 9, False
        for pose, first, last in spans:
            if first >= slot + SLOT:
                break
            filled[pose] += max(0, min(last, slot + SLOT) - max(first, slot))
            closed = closed or (pose == CLOSED and slot <= (first + last) // 2 < slot + SLOT)
        filled[REST] += SLOT - sum(filled)
        word = word << 4 | (CLOSED if closed else filled.index(max(filled)))
    return word
