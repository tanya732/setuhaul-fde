"""Hindi, Hinglish (Hindi in Roman letters) and Devanagari words for the rules that read driver messages.

One place for the vocabulary, so the chat's problem detection, the "after 7" search and the copilot's
ETA reader agree. Scope: Hindi, Hinglish and Devanagari (so also Marathi words written in Devanagari
that happen to match). Punjabi, Gujarati, Tamil and other scripts are not covered by the rules; they
need `llm` mode, whose prompt asks the model to answer in the driver's own language.

Vocabulary is plain words a driver would plausibly type, checked by tests/test_languages.py. It is
deliberately conservative: a missed word means a human reads the message anyway, while a wrong match
could save a wrong time.
"""
import re
import unicodedata
from datetime import timedelta

DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
ZERO_WIDTH = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff"))
DEVANAGARI = re.compile(r"[\u0900-\u097f]")


def nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def normalise(text: str) -> str:
    """Devanagari digits to 0-9, composed Unicode, no zero-width characters."""
    return nfc(text).translate(DEVANAGARI_DIGITS).translate(ZERO_WIDTH)


def roman(words: str) -> str:
    return r"\b(?:" + words + r")\b"


def devanagari(words: str) -> str:
    # \b misbehaves next to Devanagari vowel signs, so these match as plain substrings.
    return nfc(words)


def dev_word(word: str) -> str:
    """A Devanagari word that must not be part of a longer one (शाम, but not शामिल)."""
    return r"(?<![\u0900-\u097f])" + nfc(word) + r"(?![\u0900-\u097f])"


# ---------------------------------------------------------------- is the driver reporting a problem?

HINGLISH_PROBLEM = re.compile(roman(
    r"der|deri|lait|kharab\w*|kharaab\w*|phat\s+(?:gaya|gayi|gai|gaye)|puncture|takkar|hadsa\w*|jaam|baarish|barish|"
    r"baadh|toofan|tufan|kohra|challan|dikkat|pareshani\w*|problem|atak\w*|phans\w*|"
    r"ruk\s+(?:gaya|gayi|gai|gaye)|ruka\s+hua|bimar\w*|tabiyat|"
    r"(?:nahi|nahin)\s+pahunch\w*|pahunch\w*\s+(?:nahi|nahin)|time\s+lag\w*|der\s+lag\w*|"
    r"(?:rasta|raasta|road|highway|sadak|gaadi|gadi|truck|engine|ac|fridge)\s+(?:\w+\s+)?band"
), re.IGNORECASE)

DEVANAGARI_PROBLEM = re.compile(devanagari(
    r"देर|लेट|खराब|खराबी|टायर|पंक्चर|पंचर|फट\s*गय|एक्सीडेंट|दुर्घटना|टक्कर|जाम(?!ुन)|"
    r"(?:रास्ता|सड़क|गाड़ी|इंजन)\s*(?:\S+\s+)?बंद|बारिश|बाढ़|तूफान|कोहरा|पुलिस|दिक्कत|परेशानी|समस्या|"
    r"फंस|अटक|रुक\s*गय|बीमार|तबीयत|इंजन|ब्रेक|ट्रैफिक|ट्रैफ़िक|हड़ताल|(?:पहुँच|पहुंच)\s*नहीं|नहीं\s*(?:पहुँच|पहुंच)"
))


class AnyOf:
    """Search several patterns over normalised text, behaving like one compiled pattern."""

    def __init__(self, *patterns: re.Pattern):
        self.patterns = patterns

    def search(self, text: str):
        text = normalise(text)
        return next((m for p in self.patterns if (m := p.search(text))), None)


# ---------------------------------------------------------------- durations: "2 ghante", "dedh ghanta", "6 घंटे"

AMOUNTS = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "twelve": 12,
    "ek": 1, "do": 2, "teen": 3, "char": 4, "chaar": 4, "paanch": 5, "panch": 5, "chhe": 6, "chhah": 6, "che": 6,
    "saat": 7, "aath": 8, "nau": 9, "das": 10, "gyarah": 11, "barah": 12, "dedh": 1.5, "dhai": 2.5, "dhaai": 2.5,
    "aadha": 0.5, "adha": 0.5,
}
AMOUNTS_DEVANAGARI = {nfc(k): v for k, v in {
    "एक": 1, "दो": 2, "तीन": 3, "चार": 4, "पाँच": 5, "पांच": 5, "छह": 6, "छः": 6, "छे": 6, "सात": 7, "आठ": 8,
    "नौ": 9, "दस": 10, "ग्यारह": 11, "बारह": 12, "डेढ़": 1.5, "ढाई": 2.5, "आधा": 0.5,
}.items()}


def _alternatives(words) -> str:
    return "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))


DURATION_ROMAN = re.compile(
    rf"\b(\d+(?:\.\d+)?|{_alternatives(AMOUNTS)})\s*"
    r"(hours?|hrs?|h|ghant[aeo]\w*|minutes?|mins?|min|days?|din)\b", re.IGNORECASE)
DURATION_DEVANAGARI = re.compile(
    rf"(\d+(?:\.\d+)?|{_alternatives(AMOUNTS_DEVANAGARI)})\s*(घंट[ाेो]|घण्ट[ाेो]|मिनट|दिन)")
HALF_HOUR = re.compile(r"\bhalf\s+(?:an?\s+)?hour\b", re.IGNORECASE)


def find_duration(text: str) -> tuple[timedelta, str] | None:
    """A delay such as "about 6 hours", "2 ghante" or "6 घंटे", as (length, the words matched)."""
    text = normalise(text)
    if HALF_HOUR.search(text):
        return timedelta(minutes=30), "half an hour"
    for pattern, table in ((DURATION_ROMAN, AMOUNTS), (DURATION_DEVANAGARI, AMOUNTS_DEVANAGARI)):
        match = pattern.search(text)
        if match:
            raw = match.group(1).lower()
            amount = float(table.get(raw, raw))
            unit = match.group(2).lower()
            delta = (timedelta(days=amount) if unit[0] in "dद" else
                     timedelta(minutes=amount) if unit[0] in "mम" else timedelta(hours=amount))
            return delta, match.group(0)
    return None


# ---------------------------------------------------------------- times of day: "shaam ko 7 baje", "सुबह 7 बजे"

def _daypart(romanised: str, *devanagari_words: str) -> re.Pattern:
    return re.compile(roman(romanised) + "|" + "|".join(dev_word(w) for w in devanagari_words), re.IGNORECASE)


DAYPARTS = {
    "morning": _daypart(r"morning|subah|subha|savere", "सुबह", "सवेरे"),
    "afternoon": _daypart(r"afternoon|dopahar|dophar|dupahar", "दोपहर"),
    "evening": _daypart(r"evening|shaam|sham", "शाम"),
    "night": _daypart(r"night|tonight|raat|raatri", "रात"),
}
TOMORROW = re.compile(roman(r"tomorrow|kal") + "|" + dev_word("कल"), re.IGNORECASE)
BAJE = re.compile(r"(?<![\d:.])(\d{1,2})(?::([0-5]\d))?\s*(?:\b(?:baje|bje)\b|बजे)", re.IGNORECASE)
# "saade saat baje" = 7:30, "sava saat baje" = 7:15, "paune saat baje" = 6:45
FRACTION_BAJE = re.compile(
    r"(?:\b(saade|sade|sava|paune)\b|(" + nfc("साढ़े|साढे|सवा|पौने") + r"))\s+(\d{1,2}|"
    + _alternatives({**AMOUNTS, **AMOUNTS_DEVANAGARI}) + r")\s*(?:\b(?:baje|bje)\b|बजे)", re.IGNORECASE)
FRACTION_MINUTES = {nfc(k): v for k, v in {
    "saade": 30, "sade": 30, "साढ़े": 30, "साढे": 30, "sava": 15, "सवा": 15, "paune": -15, "पौने": -15}.items()}


PREFERENCE_BEFORE = re.compile(r"\b(?:after|before)\s+$", re.IGNORECASE)
PREFERENCE_AFTER = re.compile(r"\s*(?:(?:baje|bje|बजे)\s*)?(?:ke\s+baad|se\s+pehle|के\s+बाद|से\s+पहले)", re.IGNORECASE)


def is_preference(text: str, match: re.Match) -> bool:
    """"After 7:30" or "7 baje ke baad" says which slots the driver wants, not when the truck arrives."""
    return bool(PREFERENCE_BEFORE.search(text[:match.start()]) or PREFERENCE_AFTER.match(text, match.end()))


def mentions(text: str, pattern: re.Pattern) -> list[re.Match]:
    return [m for m in pattern.finditer(text) if not is_preference(text, m)]


def daypart(text: str) -> str | None:
    text = normalise(text)
    return next((name for name, pattern in DAYPARTS.items() if pattern.search(text)), None)


def meridiem_for(part: str | None, hour12: int) -> str | None:
    """am or pm for a part of the day. "At night" depends on the hour: 7:30 night is 19:30, 1:30 night is 01:30."""
    if part is None:
        return None
    if part == "morning":
        return "am"
    if part in {"afternoon", "evening"}:
        return "pm"
    return "pm" if 6 <= hour12 <= 11 else "am"


def fraction_time(text: str) -> tuple[int, int, str] | None:
    """(hour on a 12-hour dial, minute, the words) for "saade saat baje" and friends."""
    match = FRACTION_BAJE.search(normalise(text))
    if not match:
        return None
    word = nfc((match.group(1) or match.group(2)).lower())
    raw = match.group(3).lower()
    hour = int(raw) if raw.isdigit() else int(({**AMOUNTS, **AMOUNTS_DEVANAGARI}).get(raw, 0))
    if not 1 <= hour <= 12:
        return None
    minutes = FRACTION_MINUTES[word]
    if minutes < 0:                       # paune: a quarter to the hour
        return (hour - 1) or 12, 60 + minutes, match.group(0)
    return hour, minutes, match.group(0)


# ---------------------------------------------------------------- which language is this?

HINGLISH_MARKERS = re.compile(roman(
    r"hai|hain|hoon|hun|gaya|gayi|raha|rahi|mein|mujhe|aap|nahi|nahin|baje|ghante|ghanta|kharab|gaadi|gadi|"
    r"raasta|rasta|pahunch\w*|jaunga|jaungi|chahiye|milega|kya|kitne|abhi|subah|shaam|raat|dopahar|baad|pehle|der"
), re.IGNORECASE)


def language_of(text: str) -> str:
    """"devanagari", "hinglish" or "english": enough to pick the language of a short follow-up question."""
    if DEVANAGARI.search(text):
        return "devanagari"
    return "hinglish" if HINGLISH_MARKERS.search(text) else "english"


QUESTIONS = {
    "arrival": {
        "hinglish": "Aap sabse jaldi kitne baje tak pahunch sakte hain? Aise likhein: “Earliest arrival 7:15 pm” "
                    "ya “Earliest arrival 19:15”.",
        "devanagari": "आप सबसे जल्दी कितने बजे तक पहुँच सकते हैं? ऐसे लिखें: “Earliest arrival 7:15 pm” "
                      "या “Earliest arrival 19:15”।",
    },
    "ampm": {
        "hinglish": "Kya aap {shown} am ({am}) keh rahe hain ya {shown} pm ({pm})? Kripya sirf am ya pm likh kar bataiye.",
        "devanagari": "क्या आपका मतलब {shown} am ({am}) है या {shown} pm ({pm})? कृपया सिर्फ़ am या pm लिखकर बताइए।",
    },
}


def with_local_line(english: str, kind: str, driver_text: str, **values) -> str:
    """The English question, plus the same question in the driver's language when they wrote Hindi or Hinglish."""
    local = QUESTIONS[kind].get(language_of(driver_text))
    return english if not local else english + "\n" + local.format(**values)
