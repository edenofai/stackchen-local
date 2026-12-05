"""Battery readings for low-battery notifications."""

import re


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


def replace_battery_tag(level, text):
    return text.replace(LEVEL_PLACEHOLDER, f"{LEVEL_WORDS[level]} percent")


def fill_battery_level(level, line):
    opening = SENTENCE_END.split(line, maxsplit=1)[0]
    if line.count(LEVEL_PLACEHOLDER) != 1 or LEVEL_PLACEHOLDER not in opening or PERCENTAGE.search(opening):
        raise ValueError("Local reminder must use the battery placeholder once in the opening sentence")
    return replace_battery_tag(level, line)


def correct_reading(level, transcript):
    opening = SENTENCE_END.split(transcript, maxsplit=1)[0]
    readings = PERCENTAGE.findall(opening)
    return len(readings) == 1 and readings[0].lower() in (str(level), LEVEL_WORDS[level])
