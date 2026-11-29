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
.stApp { background: #f5f8fa; color: #172836; }
.stApp [data-testid="stHeader"] { background: transparent; }
.block-container { max-width: 1240px; padding-top: 2.2rem; padding-bottom: 3rem; }
h1, h2, h3 { color: #172836; letter-spacing: -0.01em; }
[data-testid="stVerticalBlockBorderWrapper"] { background: #fff; border-color: #e3e9ee !important; border-radius: 14px; }
.stButton > button[kind="primary"], .stFormSubmitButton > button[kind="primary"] { background: #0b6e8f; border-color: #0b6e8f; }
.stButton > button, .stFormSubmitButton > button { border-radius: 8px; }
[data-testid="stChatMessage"] { border-radius: 12px; background: #fff; border: 1px solid #e3e9ee; }
.sh-bar { display:flex; justify-content:space-between; align-items:center; background:#fff; border:1px solid #e3e9ee;
          border-radius:14px; padding:12px 18px; margin-bottom:14px; }
.sh-bar b { color:#0b6e8f; font-size:1.05rem; }
.sh-chip { display:inline-block; padding:1px 9px; border-radius:99px; font-size:.72rem; font-weight:700; margin-right:4px; }
.sh-pink { background:#fde7ee; color:#b0174f; } .sh-amber { background:#fbf1dc; color:#9a6408; }
.sh-ok { background:#e5f4ec; color:#237a4f; } .sh-teal { background:#e6f3f7; color:#0b6e8f; }
.sh-grey { background:#eef1f4; color:#51667a; }
.sh-tiles { display:grid; grid-template-columns: repeat(4, minmax(0,1fr)); gap:8px; margin:8px 0 4px; }
.sh-tile { background:#f5f8fa; border:1px solid #e3e9ee; border-radius:10px; padding:8px 10px; }
.sh-tile span { display:block; font-size:.7rem; color:#5d7080; text-transform:uppercase; letter-spacing:.04em; }
.sh-tile b { font-size:.95rem; }
.sh-muted { color:#5d7080; font-size:.85rem; }
.sh-note { background:#fde7ee; border-radius:10px; padding:9px 12px; margin:6px 0; font-size:.88rem; }
.sh-board { border-collapse:separate; border-spacing:4px; width:100%; font-size:.74rem; }
.sh-board th { color:#334155; font-weight:700; text-align:center; }
.sh-board td { height:32px; border-radius:7px; text-align:center; min-width:40px; font-weight:700; }
.sh-board td.dock { text-align:left; color:#172836; min-width:100px; background:transparent; }
.sh-board tr.dim td:not(.dock) { opacity:.45; }
.sh-free { background:#86efac; color:#14532d; }
.sh-fit { background:#06b6d4; color:#fff; box-shadow:0 0 0 2px #0e7490 inset; }
.sh-booked { background:#94a3b8; color:#fff; }
.sh-held { background:#fbbf24; color:#78350f; }
.sh-blocked { background: repeating-linear-gradient(45deg,#f472b6,#f472b6 5px,#fbcfe8 5px,#fbcfe8 10px); color:#831843; }
.sh-none { background:#f1f5f9; }
.sh-mine { box-shadow:0 0 0 3px #e11d48 inset; }
.sh-legend span { margin-right:12px; font-size:.75rem; color:#5d7080; }
.sh-legend i { display:inline-block; width:12px; height:10px; border-radius:3px; vertical-align:middle; margin-right:4px; }
</style>
"""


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
