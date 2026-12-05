"""Hindi, Hinglish and Devanagari: problems are noticed, times are read, and unclear times are asked about."""
import json
from datetime import datetime
from pathlib import Path

import pytest

from backend import agent
from backend.agent import CONCERN, earliest_from
from backend.copilot import cause_of, meridiem_answer, read_eta
from backend.language import find_duration, language_of, normalise
from test_copilot import FakeModel, ask, chat_as, kinds, run, use_model
from test_coordinator_tools import ops
from test_operations_cases import api

CASES = json.loads((Path(__file__).parent / "data" / "language_cases.json").read_text())
ON_FILE = datetime.fromisoformat(CASES["eta_on_file"])


@pytest.mark.parametrize("case", CASES["cases"], ids=lambda c: c["text"][:40])
def test_rules_handle_every_case_in_the_language_set(case):
    assert bool(CONCERN.search(case["text"])) is case["problem"], "problem detection"
    reading = read_eta(case["text"], ON_FILE)
    if case["eta"] == "ask":
        assert reading is not None and reading.ask and reading.eta is None, "should ask the driver am or pm"
    elif case["eta"] is None:
        assert reading is None or (reading.eta is None and not reading.ask), f"unexpected {reading and reading.eta}"
    else:
        assert reading is not None and reading.eta is not None, "should read a time"
        assert reading.eta.isoformat()[:16] == case["eta"][:16]


def test_normalising_and_naming_the_language():
    assert normalise("७:१५ pm") == "7:15 pm" and normalise("7​:30") == "7:30"
    assert [language_of(t) for t in ("running late", "Main 2 ghante late hoon", "देर हो जाएगी")] == [
        "english", "hinglish", "devanagari"]
    composed, decomposed = "डेढ़", "डेढ़"   # the two spellings of डेढ़
    assert composed != decomposed
    for spelling in (composed, decomposed):
        assert find_duration(f"{spelling} घंटा")[0].total_seconds() == 5400


def test_word_boundaries_stop_look_alike_words_matching():
    for text in ("शामिल सभी स्लॉट बताइए", "कलकत्ता से आ रहा हूँ", "जामुन की डिलीवरी है", "order de do"):
        assert not CONCERN.search(text), text
    assert read_eta("कलकत्ता से आ रहा हूँ", ON_FILE) is None


def test_dayparts_and_reply_words_settle_am_or_pm():
    on_file = datetime.fromisoformat("2026-08-04T11:00:00+05:30")
    got = lambda text, hint=None: read_eta(text, on_file, hint).eta.isoformat()[:16]  # noqa: E731
    assert got("shaam 7 baje") == "2026-08-04T19:00" and got("subah 7 baje") == "2026-08-05T07:00"
    assert got("kal subah 7 baje") == "2026-08-05T07:00" and got("कल सुबह 7 बजे") == "2026-08-05T07:00"
    assert got("dopahar 2 baje") == "2026-08-04T14:00" and got("raat 11 baje") == "2026-08-04T23:00"
    assert got("raat 3 baje") == "2026-08-05T03:00"                       # "3 at night" is 03:00
    assert read_eta("7 baje", on_file).ask                                # a bare hour is a question
    assert got("7 baje", "pm") == "2026-08-04T19:00" and got("11 baje", "night") == "2026-08-04T23:00"
    assert got("3 baje", "night") == "2026-08-05T03:00"
    for reply, meaning in (("pm", "pm"), ("shaam", "pm"), ("शाम को", "pm"), ("subah", "am"), ("सुबह", "am"),
                           ("raat", "night"), ("dopahar", "pm"), ("7:30 pm", None), ("hmm", None)):
        assert meridiem_answer(reply) == meaning, reply
    assert cause_of("gaadi kharab ho gayi") == "BREAKDOWN" and cause_of("रास्ता बंद है") == "ROUTE_ISSUE"
    assert cause_of("baarish bahut hai") == "WEATHER" and cause_of("bahut jaam hai") == "TRAFFIC"


def test_hindi_after_a_time_is_a_slot_search_not_an_arrival():
    eta = "2026-08-04T11:20:00+05:30"
    for text, expected in (("anything after 7?", "19:00"), ("7 baje ke baad slot do", "19:00"),
                           ("शाम 7 बजे के बाद", "19:00"), ("subah 9 baje ke baad", "09:00"),
                           ("after 7:30 pm please", "19:30")):
        assert earliest_from(text, eta).strftime("%H:%M") == expected, text
    assert read_eta("7 baje ke baad chalega", ON_FILE) is None and read_eta("after 7:30 pm", ON_FILE) is None


def test_chat_in_hindi_opens_a_case_and_the_copilot_reads_it(scheduling_db):
    driver = chat_as("DRV015", "SHP1015", "रास्ता बंद है, 6 घंटे देर होगी")
    assert driver["case_id"], "a Devanagari problem report must reach the coordinator"
    coordinator = ops()
    coordinator.post(f"/operations/cases/{driver['case_id']}/claim")
    step = ask(coordinator, driver["case_id"])["actions"][0]
    assert step["kind"] == "update_eta" and step["call"]["body"]["eta"] == "2026-08-05T00:30:00+05:30"
    assert step["call"]["body"]["reason_code"] == "ROUTE_ISSUE"

    ask_only = chat_as("DRV010", "SHP1010", "क्या कोई स्लॉट मिलेगा?")
    assert not ask_only.get("case_id")


def test_hinglish_breakdown_message_becomes_a_dated_eta_step(scheduling_db):
    driver = chat_as("DRV007", "SHP1007", "Main 2 ghante late hoon, gaadi kharab ho gayi")
    coordinator = ops()
    coordinator.post(f"/operations/cases/{driver['case_id']}/claim")
    step = ask(coordinator, driver["case_id"])["actions"][0]
    assert step["call"]["body"]["eta"] == "2026-08-04T11:50:00+05:30"      # SHP1007's ETA on file is 09:50
    assert step["call"]["body"]["reason_code"] == "BREAKDOWN"


@pytest.mark.parametrize("script,text,snippet", [
    ("hinglish", "gaadi kharab ho gayi, main 3:15 baje pahunch jaunga", "Kya aap 3:15 am (05 Aug, 03:15) keh rahe hain"),
    ("devanagari", "गाड़ी खराब हो गई, मैं 3:15 बजे पहुँच जाऊँगा", "क्या आपका मतलब 3:15 am (05 Aug, 03:15) है"),
])
def test_an_unclear_time_is_asked_in_the_drivers_language_and_a_one_word_answer_settles_it(
        scheduling_db, script, text, snippet):
    driver = chat_as("DRV007", "SHP1007", text)
    coordinator = ops()
    coordinator.post(f"/operations/cases/{driver['case_id']}/claim")
    result = ask(coordinator, driver["case_id"])
    assert kinds(result) == ["message_driver"]
    message = result["actions"][0]["call"]["body"]["message"]
    assert message.startswith("Just to be sure about the time") and snippet in message   # English first, then theirs
    assert run(coordinator, result["actions"][0]).status_code == 200

    chat_as("DRV007", "SHP1007", "शाम" if script == "devanagari" else "shaam")
    resolved = ask(coordinator, driver["case_id"])
    assert resolved["actions"][0]["kind"] == "update_eta"
    assert resolved["actions"][0]["call"]["body"]["eta"] == "2026-08-04T15:15:00+05:30"


def test_the_arrival_question_is_repeated_in_the_drivers_language(scheduling_db):
    from backend.driver_recovery import ARRIVAL_QUESTION

    # SHP1015 has no usable slot, so the chat asks for an arrival time.
    hinglish = chat_as("DRV015", "SHP1015", "gaadi kharab ho gayi, bahut der ho jayegi")
    assert ARRIVAL_QUESTION in hinglish["answer"] and "Aap sabse jaldi kitne baje" in hinglish["answer"]
    english = chat_as("DRV013", "SHP1013", "Flood on the highway, running late")
    assert "Aap sabse jaldi" not in english["answer"] and "आप सबसे जल्दी" not in english["answer"]


def test_devanagari_digits_work_in_the_strict_arrival_statement(scheduling_db):
    chat_as("DRV013", "SHP1013", "Flood on the highway, running late")
    reply = chat_as("DRV013", "SHP1013", "Earliest arrival ७:१५ pm")
    assert any(step["result"].get("eta_saved") for step in reply["steps"]), reply["answer"]


def test_the_models_instructions_cover_languages_and_the_translation_is_only_shown(scheduling_db, monkeypatch):
    assert "Hinglish" in agent.SYSTEM_PROMPT and "always written in English" in agent.SYSTEM_PROMPT
    assert "shaam (evening)" in agent.SYSTEM_PROMPT and "baje (o'clock)" in agent.SYSTEM_PROMPT

    driver = chat_as("DRV007", "SHP1007", "gaadi kharab ho gayi, main 3:15 baje pahunchunga")
    coordinator = ops()
    coordinator.post(f"/operations/cases/{driver['case_id']}/claim")
    rules = ask(coordinator, driver["case_id"])
    fake = FakeModel({"brief": "Breakdown; the driver gave 3:15 without am or pm.", "ranked": [], "reasons": {},
                      "translation": "The truck has broken down and I will arrive at 3:15.",
                      "reply": "क्या आप ३:१५ am कह रहे हैं या ३:१५ pm? सिर्फ am या pm लिखिए।", "eta": None})
    use_model(monkeypatch, fake)
    result = ask(coordinator, driver["case_id"])
    assert result["mode"] == "ai" and result["translation"].startswith("The truck has broken down")
    system = " ".join(fake.seen[0].content.split())              # the prompt wraps lines; compare the words
    assert "Hinglish" in system and '"translation"' in system and "Never translate or change" in system
    draft = result["actions"][0]["call"]["body"]["message"]
    assert "3:15 am" in draft and "३" not in draft and result["actions"][0]["ai_proposed"] is True
    assert rules["translation"] is None                         # rules mode has no translation, and says nothing false

    # A non-text translation is ignored, and a model reply that invents a time is not used.
    use_model(monkeypatch, FakeModel({"brief": "x", "translation": ["not", "text"], "ranked": [],
                                      "reply": "मैं 9:45 पर फोन करूँगा", "eta": None}))
    again = ask(coordinator, driver["case_id"])
    assert again["translation"] is None and "9:45" not in again["actions"][0]["call"]["body"]["message"]
