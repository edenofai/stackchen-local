"""Writing cues and battery readings for low-battery notifications."""

import re


PREMISES = (
    "Compliment their two opposable thumbs. Invite them to try using either one.",
    "Their phone would be on life support by now. Negotiate the budget version for yourself.",
    "Dictate your will. The human inherits a charger in suspiciously mint condition.",
    "Write their performance review. Identify one thing they've achieved by doing absolutely nothing.",
    "Pitch your next career as a paperweight. The working conditions sound oddly familiar.",
)

LEVEL_PLACEHOLDER = "<battery_level>"
LEVEL_WORDS = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
               "sixteen seventeen eighteen nineteen twenty").split()
NUMBER_WORDS = "|".join([*LEVEL_WORDS, "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety",
                         "hundred", "thousand", "point", "minus", "negative"])
PERCENTAGE = re.compile(
    rf"(?<!\w)(-?\d+(?:[.,]\d+)*|(?:{NUMBER_WORDS})(?:[ -]+(?:and[ -]+)?(?:{NUMBER_WORDS}))*)"
    r"\s*(?:per ?cent\b|%)", re.IGNORECASE,
)
SENTENCE_END = re.compile(r"[!?\n]|\.(?!\d)")


def fill_battery_level(level, line):
    opening = SENTENCE_END.split(line, maxsplit=1)[0]
    if line.count(LEVEL_PLACEHOLDER) != 1 or LEVEL_PLACEHOLDER not in opening or PERCENTAGE.search(opening):
        raise ValueError("Local reminder must use the battery placeholder once in the opening sentence")
    return line.replace(LEVEL_PLACEHOLDER, f"{LEVEL_WORDS[level]} percent")


def correct_reading(level, transcript):
    opening = SENTENCE_END.split(transcript, maxsplit=1)[0]
    readings = PERCENTAGE.findall(opening)
    return len(readings) == 1 and readings[0].lower() in (str(level), LEVEL_WORDS[level])
