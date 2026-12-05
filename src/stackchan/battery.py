"""Writing cues and the spoken meter reading for low-battery notifications."""

import re


PREMISES = (
    "Compliment their two opposable thumbs. Invite them to try using either one.",
    "Their phone would be on life support by now. Negotiate the budget version for yourself.",
    "Dictate your will. The human inherits a charger in suspiciously mint condition.",
    "Write their performance review. Identify one thing they've achieved by doing absolutely nothing.",
    "Pitch your next career as a paperweight. The working conditions sound oddly familiar.",
)
NUMBERS = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
           "sixteen seventeen eighteen nineteen twenty").split()
METER = re.compile(r'^[\s"“]*(\d+|[a-z-]+)\s*(?:per ?cent\b|%)[\s.,!:—-]*', re.I)


def meter_line(level, joke):
    # The local model writes the joke. The measured percentage goes directly to the synthesizer.
    joke = METER.sub("", joke.strip().strip('"“”')).strip()
    if not joke:
        raise ValueError("Empty battery complaint")
    if "plug me in" not in joke.lower():
        joke = f"Plug me in. {joke}"
    return f"{NUMBERS[level].capitalize()} percent. {joke}"


def correct_reading(level, transcript):
    # Realtime speaks natively. Check what it actually recorded before serving the audio.
    match = METER.match(transcript)
    return bool(match and match[1].lower() in (str(level), NUMBERS[level]))
