"""Calm light styling shared by the driver app and the operations inbox."""
import os
from datetime import datetime
from html import escape
from zoneinfo import ZoneInfo

import streamlit as st


IST = ZoneInfo("Asia/Kolkata")
# Screens check for changes this often. 0 turns auto-refresh off (the tests do this).
REFRESH = int(os.getenv("SETUHAUL_UI_REFRESH_SECONDS", "15")) or None
ACCENT = "#0b6e8f"

CSS = """
<style>
:root { --ink:#14283a; --muted:#5f7385; --line:#e1e9ef; --teal:#0b7a99; --teal-dark:#075f79; --teal-soft:#e4f4f9;
        --shadow:0 1px 2px rgba(20,40,58,.05), 0 6px 18px rgba(20,40,58,.06); }
html, body, .stApp { font-family: "Inter", "SF Pro Text", "Segoe UI", system-ui, -apple-system, sans-serif; }
.stApp { background: radial-gradient(1100px 420px at 8% -8%, #dff2f8 0%, rgba(223,242,248,0) 70%),
                     radial-gradient(900px 380px at 100% 0%, #e9f1fb 0%, rgba(233,241,251,0) 65%), #f4f8fb;
         color: var(--ink); }
.stApp [data-testid="stHeader"] { background: transparent; }
.block-container { max-width: 1240px; padding-top: 2.2rem; padding-bottom: 3rem; }
h1, h2, h3 { color: var(--ink); letter-spacing: -0.02em; font-weight: 750; }
h1 { background: linear-gradient(90deg, #0b7a99, #2b5fb3); -webkit-background-clip: text; background-clip: text;
     -webkit-text-fill-color: transparent; }
[data-testid="stVerticalBlockBorderWrapper"] { background: #fff; border: 1px solid var(--line) !important;
     border-radius: 16px; box-shadow: var(--shadow); transition: box-shadow .2s ease, transform .2s ease; }
[data-testid="stVerticalBlockBorderWrapper"]:hover { box-shadow: 0 2px 4px rgba(20,40,58,.06), 0 12px 28px rgba(20,40,58,.09); }
.stButton > button, .stFormSubmitButton > button { border-radius: 10px; font-weight: 600; border: 1px solid var(--line);
     transition: all .15s ease; }
.stButton > button:hover, .stFormSubmitButton > button:hover { border-color: var(--teal); color: var(--teal-dark);
     transform: translateY(-1px); box-shadow: 0 4px 12px rgba(11,122,153,.15); }
.stButton > button[kind="primary"], .stFormSubmitButton > button[kind="primary"] {
     background: linear-gradient(135deg, #0e8aab, #0b6e8f); border: 0; color: #fff;
     box-shadow: 0 4px 12px rgba(11,110,143,.28); }
.stButton > button[kind="primary"]:hover, .stFormSubmitButton > button[kind="primary"]:hover {
     background: linear-gradient(135deg, #0b7a99, #075f79); color: #fff; box-shadow: 0 6px 16px rgba(11,110,143,.36); }
[data-testid="stChatMessage"] { border-radius: 16px; background: #fff; border: 1px solid var(--line);
     box-shadow: 0 1px 2px rgba(20,40,58,.04); padding: .8rem 1rem; }
[data-testid="stChatMessage"]:has([data-testid="stChatMessageAvatarUser"]) { background: var(--teal-soft); border-color: #cde9f2; }
[data-testid="stChatInput"] { border-radius: 14px; box-shadow: var(--shadow); }
[data-baseweb="input"], [data-baseweb="select"] > div, [data-baseweb="textarea"] { border-radius: 10px !important; }
[data-baseweb="input"]:focus-within, [data-baseweb="textarea"]:focus-within { border-color: var(--teal) !important;
     box-shadow: 0 0 0 3px rgba(11,122,153,.15) !important; }
[data-testid="stSegmentedControl"] button[aria-checked="true"], [data-testid="stSegmentedControl"] button[data-selected="true"] {
     background: var(--teal-soft); color: var(--teal-dark); font-weight: 700; }
[data-testid="stExpander"] { border-radius: 14px; border-color: var(--line); background: #fff; }
[data-testid="stSidebar"] { background: #fff; border-right: 1px solid var(--line); }
.sh-bar { display:flex; justify-content:space-between; align-items:center; color:#fff; border-radius:16px;
          padding:14px 22px; margin-bottom:16px; background: linear-gradient(120deg, #0b6e8f 0%, #1a88a8 55%, #3b79c3 100%);
          box-shadow: 0 8px 22px rgba(11,110,143,.25); }
.sh-bar b { color:#fff; font-size:1.12rem; letter-spacing:-.01em; }
.sh-bar span, .sh-bar .sh-muted { color: rgba(255,255,255,.85); }
.sh-chip { display:inline-block; padding:2px 10px; border-radius:99px; font-size:.72rem; font-weight:700; margin-right:4px;
           letter-spacing:.01em; }
.sh-pink { background:#fde4ec; color:#b0174f; } .sh-amber { background:#fdf0d3; color:#935f00; }
.sh-ok { background:#dff3e8; color:#1d7447; } .sh-teal { background:var(--teal-soft); color:var(--teal-dark); }
.sh-grey { background:#edf1f5; color:#4d6275; }
.sh-tiles { display:grid; grid-template-columns: repeat(4, minmax(0,1fr)); gap:10px; margin:10px 0 6px; }
.sh-tile { background:linear-gradient(180deg,#fff,#f6fafc); border:1px solid var(--line); border-radius:12px; padding:10px 12px;
           border-top:3px solid #7fc6da; }
.sh-tile span { display:block; font-size:.68rem; color:var(--muted); text-transform:uppercase; letter-spacing:.06em; }
.sh-tile b { font-size:1rem; color:var(--ink); }
.sh-muted { color:var(--muted); font-size:.85rem; }
.sh-note { background:#fff1f5; border-left:4px solid #e0457b; border-radius:10px; padding:10px 14px; margin:8px 0; font-size:.88rem; }
.sh-board { border-collapse:separate; border-spacing:4px; width:100%; font-size:.74rem; }
.sh-board th { color:#334155; font-weight:700; text-align:center; }
.sh-board td { height:34px; border-radius:8px; text-align:center; min-width:40px; font-weight:700; transition: transform .1s ease; }
.sh-board td:not(.dock):not(.sh-none):hover { transform: scale(1.06); }
.sh-board td.dock { text-align:left; color:var(--ink); min-width:100px; background:transparent; }
.sh-board tr.dim td:not(.dock) { opacity:.45; }
.sh-free { background:#bbf0cf; color:#14532d; }
.sh-fit { background:linear-gradient(135deg,#22c3dc,#0899b8); color:#fff; box-shadow:0 0 0 2px #0e7490 inset; }
.sh-booked { background:#9db0c3; color:#fff; }
.sh-held { background:#fcd052; color:#78350f; }
.sh-blocked { background: repeating-linear-gradient(45deg,#f58fbf,#f58fbf 5px,#fcd6e8 5px,#fcd6e8 10px); color:#831843; }
.sh-none { background:#f1f5f9; }
.sh-mine { box-shadow:0 0 0 3px #e11d48 inset; }
.sh-legend span { margin-right:14px; font-size:.75rem; color:var(--muted); }
.sh-legend i { display:inline-block; width:12px; height:10px; border-radius:3px; vertical-align:middle; margin-right:4px; }
</style>
"""


def mark_page_run():
    """Call just before a watcher. It lets the watcher tell a page run (a click, a form submit, which it
    must never interrupt) from its own timer (when refreshing is exactly what it is for)."""
    st.session_state["_page_run"] = True


def during_page_run() -> bool:
    return bool(st.session_state.pop("_page_run", False))


def apply():
    st.markdown(CSS, unsafe_allow_html=True)


def html(markup: str):
    st.markdown(markup, unsafe_allow_html=True)


def chip(text: str, tone: str = "teal") -> str:
    return f'<span class="sh-chip sh-{tone}">{escape(text)}</span>'


URGENCY_TONE = {"emergency": "pink", "urgent": "pink", "time_sensitive": "amber", "routine": "grey"}


def urgency_chip(urgency: str) -> str:
    return chip(urgency.replace("_", " ").capitalize(), URGENCY_TONE.get(urgency, "grey"))


def when(value: str | None, with_day: bool = True) -> str:
    if not value:
        return "Unverified"
    local = datetime.fromisoformat(value).astimezone(IST)
    return local.strftime("%d %b, %H:%M IST" if with_day else "%H:%M IST")


def tiles(items: list[tuple[str, str]]) -> str:
    cells = "".join(f'<div class="sh-tile"><span>{escape(k)}</span><b>{escape(v)}</b></div>' for k, v in items)
    return f'<div class="sh-tiles">{cells}</div>'


def dock_board(board: dict, for_load: bool = True) -> str:
    """One table per day: docks down the side, slot start times across, coloured by state."""
    docks = board["docks"]
    by_day = {}
    for slot in board["slots"]:
        by_day.setdefault(slot["local_date"], []).append(slot)
    parts = []
    for day in sorted(by_day):
        slots = by_day[day]
        times = sorted({slot["local_start"] for slot in slots})
        cells = {(slot["dock_id"], slot["local_start"]): slot for slot in slots}
        label = datetime.fromisoformat(day).strftime("%a %d %b")
        rows = [f'<tr><th style="text-align:left">{label}</th>' + "".join(f"<th>{t}</th>" for t in times) + "</tr>"]
        for dock in docks:
            dim = "" if dock["compatible"] else ' class="dim"'
            name = f'{dock["dock_code"]} · {dock["dock_type"].title()}'
            row = [f'<tr{dim}><td class="dock">{escape(name)}</td>']
            for t in times:
                slot = cells.get((dock["dock_id"], t))
                if not slot:
                    row.append('<td class="sh-none"></td>')
                    continue
                css = "sh-fit" if slot["fits"] else f'sh-{slot["state"]}'
                if slot["fits"]:
                    mark = f'✓ {slot["local_start"]}'
                elif slot["state"] == "booked" and slot.get("booked_shipment"):
                    mark = slot["booked_shipment"].removeprefix("SHP")
                elif slot["state"] == "held":
                    mark = "held"
                else:
                    mark = ""
                if slot["is_current_booking"]:
                    css += " sh-mine"
                    mark = "now"
                tip = escape(slot["window"] + (" · fits" if slot["fits"] else " · " + "; ".join(slot["reasons"])))
                row.append(f'<td class="{css}" title="{tip}">{mark}</td>')
            rows.append("".join(row) + "</tr>")
        parts.append(f'<table class="sh-board">{"".join(rows)}</table>')
    legend = ('<div class="sh-legend">'
              + ('<span><i class="sh-fit"></i>Fits this load</span>'
                 '<span><i class="sh-free"></i>Free (doesn\'t fit this load)</span>' if for_load else
                 '<span><i class="sh-free"></i>Free</span>')
              + '<span><i class="sh-booked"></i>Booked (load no.)</span><span><i class="sh-held"></i>Held</span>'
              '<span><i class="sh-blocked"></i>Blocked</span>'
              + ('<span><i class="sh-mine" style="background:#fff"></i>This load\'s current booking</span>'
                 if for_load else '') + '</div>')
    return "".join(parts) + legend
