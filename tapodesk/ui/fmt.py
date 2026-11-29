"""Dutch date/size formatting that doesn't depend on the Windows locale."""
from __future__ import annotations

from datetime import datetime

DAYS = ["maandag", "dinsdag", "woensdag", "donderdag", "vrijdag", "zaterdag", "zondag"]
MONTHS = ["januari", "februari", "maart", "april", "mei", "juni", "juli", "augustus",
          "september", "oktober", "november", "december"]


def short_dt(d: datetime) -> str:
    """'za 28 nov  09:14:25'"""
    return f"{DAYS[d.weekday()][:2]} {d.day} {MONTHS[d.month - 1][:3]}  {d:%H:%M:%S}"


def long_dt(d: datetime) -> str:
    """'zaterdag 28 november 2026, 09:14:25'"""
    return f"{DAYS[d.weekday()]} {d.day} {MONTHS[d.month - 1]} {d.year}, {d:%H:%M:%S}"


def gb(n: int) -> str:
    return f"{n / 1e9:.1f} GB".replace(".", ",")


def sd_summary(sd) -> str:  # ontapo.SDCard
    if not sd.present:
        return "geen SD-kaart"
    state = {"normal": "in orde", "offline": "niet gevonden"}.get(sd.state, sd.state)
    parts = [state]
    if sd.total_bytes:
        parts.append(f"{gb(sd.total_bytes)} totaal, {gb(sd.free_bytes)} vrij ({sd.percent_used:.0f}% gebruikt)")
    if sd.loop_recording:
        parts.append("oudste beelden worden overschreven")
    return " · ".join(parts)
