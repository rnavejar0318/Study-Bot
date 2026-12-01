#!/usr/bin/env python3
"""Study reminder bot -> Discord webhook.

Runs on GitHub Actions. Each cron entry in .github/workflows/remind.yml is one
"slot" (a Phoenix-time HH:MM). The script works out what should be sent in that
slot today and posts it. Everything it knows lives in data.json.

Local use:
  python3 remind.py --test                 send a test + today's briefing now
  python3 remind.py --dry-run 2026-12-02   print every message for a date (no sending)
  python3 remind.py --print-crons          print the cron lines for the workflow
"""
import argparse, datetime as dt, json, os, sys, urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

TZ = ZoneInfo("America/Phoenix")          # Arizona: no daylight saving, always UTC-7
DATA = json.loads((Path(__file__).parent / "data.json").read_text(encoding="utf-8"))
S = DATA["settings"]

NAME = {"PHY": "PHY 121", "MATH": "MAT 225", "MAT": "MAT 225", "E216": "ECE 216", "E105": "ECE 105",
        "COM": "COM 259", "SOS": "SOS 111", "REV": "Weekly review", "CATCH": "Catch-up", "APLUS": "A+ 1202"}
ICON = {"PHY": "🟥", "MATH": "🟦", "MAT": "🟦", "E216": "🟪", "E105": "🟩", "COM": "🟧", "SOS": "🌱",
        "REV": "🟨", "CATCH": "⬛", "APLUS": "🖥️"}
STUDY = {"PHY", "MATH", "E216", "E105", "COM", "SOS", "REV", "CATCH"}
DUE_KEY = {"MATH": "MAT"}  # schedule kind -> due-date class code


# ---------------- helpers ----------------
def hm(x):
    """float hours or 'HH:MM' -> minutes after midnight"""
    if isinstance(x, str):
        h, m = x.split(":"); return int(h) * 60 + int(m)
    return int(round(x * 60))

def fmt(mins):
    h, m = divmod(mins % 1440, 60)
    ap = "a" if h < 12 else "p"
    h12 = h % 12 or 12
    return f"{h12}{ap}" if m == 0 else f"{h12}:{m:02d}{ap}"

def nice(d):
    return f"{d:%a} {d:%b} {d.day}"

def phase(d):
    for p in DATA["phases"]:
        if p["start"] <= d.isoformat() <= p["end"]:
            return p
    return None

def class_over(kind, d):
    code = DUE_KEY.get(kind, kind)
    end = DATA["class_end"].get(code)
    return end is not None and d.isoformat() > end

def due_on(d):
    return DATA["due"].get(d.isoformat(), [])

def phy_topic(d):
    topic = None
    for start, t in DATA["phy_roadmap"]:
        if d.isoformat() >= start:
            topic = t
    return topic

def next_due_for(code, d, limit=4):
    """Next due day (>= d) for one class and its items."""
    for ds in sorted(DATA["due"]):
        if ds < d.isoformat():
            continue
        items = [i for i in DATA["due"][ds] if i["cls"] == code]
        if items:
            return dt.date.fromisoformat(ds), items[:limit], len(items)
    return None, [], 0


def day_blocks(d):
    """Study blocks for a date: list of dicts {start, end, kind, label}. Includes A+ sessions."""
    p = phase(d)
    out = []
    if p:
        for s, e, k, lab in DATA["schedules"][p["schedule"]][f"{d:%a}"]:
            if k not in STUDY:
                continue
            note = ""
            if class_over(k, d):
                note = f"{NAME[k]} is finished, so this block goes to PHY 121"
                k, lab = "PHY", "PHY 121"
            out.append({"start": hm(s), "end": hm(e), "kind": k, "label": lab.replace("MATH 225", "MAT 225"), "note": note})
    for a in DATA["aplus"]:
        if a["date"] == d.isoformat():
            out.append({"start": hm(a["start"]), "end": hm(a["end"]), "kind": "APLUS",
                        "label": "A+ 1202", "note": a["task"]})
    return sorted(out, key=lambda b: b["start"])


def block_hint(b, d):
    k = b["kind"]
    if k == "APLUS":
        return b["note"]
    if b["note"]:
        extra = b["note"]
    else:
        extra = ""
    if k == "PHY":
        if d.isoformat() < DATA["phy_start"]:
            t = phy_topic(d)
            return (extra + "\n" if extra else "") + f"Head start: **{t}**. Re-work old worksheet problems cold." if t else extra
        return (extra + "\n" if extra else "") + "PHY homework first, then worksheet problems cold."
    if k == "REV":
        return "Check off last week, read this week's due list, decide which class needs the Catch-up block."
    if k == "CATCH":
        return "Whatever's behind or due soonest. Nothing behind? Get ahead on the next Saturday pile."
    code = DUE_KEY.get(k, k)
    nd, items, n = next_due_for(code, d)
    if not nd:
        return extra
    lines = "\n".join(f"  ☐ {i['text']}" for i in items)
    more = f"\n  …+{n - len(items)} more" if n > len(items) else ""
    when = "TODAY" if nd == d else ("tomorrow" if nd == d + dt.timedelta(days=1) else nice(nd))
    return (extra + "\n" if extra else "") + f"Next due **{when}**:\n{lines}{more}"


# ---------------- message builders ----------------
def fmt_due_list(items):
    by = {}
    for i in items:
        by.setdefault(i["cls"], []).append(i)
    out = []
    for code, its in by.items():
        out.append(f"{ICON[code]} **{NAME[code]}**")
        out += [f"  ☐ {'**' if i['big'] else ''}{i['text']}{'**' if i['big'] else ''}" for i in its]
    return "\n".join(out)

def big_ahead(d, days=7):
    out = []
    for k in range(0, days + 1):
        x = d + dt.timedelta(days=k)
        for i in due_on(x):
            if i["big"]:
                out.append(f"⚠️ {nice(x)} — {NAME[i['cls']]}: {i['text']}")
    return out

def countdowns(d):
    out = []
    phy = dt.date.fromisoformat(DATA["phy_start"])
    if d < phy:
        out.append(f"PHY 121 starts in **{(phy - d).days} days**")
    for a in DATA["aplus"]:
        if "EXAM DAY" in a["task"]:
            x = dt.date.fromisoformat(a["date"])
            if d < x:
                out.append(f"A+ 1202 target exam in **{(x - d).days} days**")
    return out

def briefing(d):
    p = phase(d)
    bl = day_blocks(d)
    parts = [f"## ☀️ {d:%A}, {d:%b} {d.day}" + (f"  ·  {p['name']}" if p else "")]
    if bl:
        parts.append("**Today's blocks**\n" + "\n".join(
            f"{ICON[b['kind']]} {fmt(b['start'])}–{fmt(b['end'])}  {b['label']}"
            + (f" — {b['note']}" if b['kind'] == 'APLUS' else "") for b in bl))
    today = due_on(d)
    if today:
        parts.append(f"**📌 Due TODAY ({len(today)})**\n" + fmt_due_list(today))
    tom = due_on(d + dt.timedelta(days=1))
    if tom:
        parts.append(f"**Due tomorrow ({len(tom)})** — finish these today\n" + fmt_due_list(tom))
    if d.weekday() == 6:  # Sunday: whole week
        wk = []
        for k in range(1, 7):
            x = d + dt.timedelta(days=k)
            if due_on(x) and x != d + dt.timedelta(days=1):
                wk.append(f"__{nice(x)} — {len(due_on(x))} items__\n" + fmt_due_list(due_on(x)))
        if wk:
            parts.append("**🗓️ Rest of this week**\n" + "\n".join(wk))
    big = big_ahead(d)
    if big:
        parts.append("**Big stuff in the next 7 days**\n" + "\n".join(big))
    cd = countdowns(d)
    if cd:
        parts.append(" · ".join(cd))
    return "\n\n".join(parts)

def block_ping(b, d):
    mins = b["end"] - b["start"]
    dur = f"{mins // 60}h {mins % 60}m" if mins >= 60 and mins % 60 else (f"{mins // 60}h" if mins >= 60 else f"{mins}m")
    head = f"⏰ {ICON[b['kind']]} **{b['label']}** starts in {S['block_ping_minutes_before']} min ({fmt(b['start'])}–{fmt(b['end'])}, {dur}). Phone in the other room."
    hint = block_hint(b, d)
    return head + ("\n" + hint if hint else "")

def due_tomorrow_msg(d):
    tom = d + dt.timedelta(days=1)
    items = due_on(tom)
    msgs = []
    if items:
        msgs.append(f"## 📌 Due tomorrow, {nice(tom)} — {len(items)} items\nAnything not done tonight is at risk.\n\n" + fmt_due_list(items))
    x = d + dt.timedelta(days=3)
    bigs = [i for i in due_on(x) if i["big"]]
    if bigs:
        msgs.append("## ⚠️ 3 days out\n" + "\n".join(f"{NAME[i['cls']]}: **{i['text']}** — {nice(x)}" for i in bigs)
                    + "\nStart prepping now, not the night before.")
    return msgs


# ---------------- what fires when ----------------
def events_for(d):
    """[(minute_of_day, message), ...] for a date."""
    ev = []
    bl = day_blocks(d)
    if bl or due_on(d) or due_on(d + dt.timedelta(days=1)):
        first = bl[0]["start"] if bl else hm("08:00")
        ev.append((first - S["brief_minutes_before"], briefing(d)))
    for b in bl:
        ev.append((b["start"] - S["block_ping_minutes_before"], block_ping(b, d)))
    for m in due_tomorrow_msg(d):
        ev.append((hm(S["due_tomorrow_time"]), m))
    return ev

def date_range():
    start = dt.date.fromisoformat(DATA["phases"][0]["start"])
    end = dt.date.fromisoformat(DATA["phases"][-1]["end"])
    while start <= end:
        yield start
        start += dt.timedelta(days=1)

def all_slots():
    return sorted({m for d in date_range() for m, _ in events_for(d)})


# ---------------- sending ----------------
def send(text):
    url = os.environ.get("DISCORD_WEBHOOK")
    if not url:
        sys.exit("DISCORD_WEBHOOK is not set (add it as a GitHub Actions secret).")
    chunks, cur = [], ""
    for line in text.split("\n"):
        if len(cur) + len(line) + 1 > 1900:
            chunks.append(cur); cur = ""
        cur += line + "\n"
    if cur.strip():
        chunks.append(cur)
    for c in chunks:
        req = urllib.request.Request(url, data=json.dumps({"content": c}).encode(),
                                     headers={"Content-Type": "application/json", "User-Agent": "StudyBot/1.0"})
        urllib.request.urlopen(req, timeout=20).read()


def slot_from_cron(cron):
    """'55 21 * * *' (UTC) -> minute-of-day in Phoenix time"""
    m, h = cron.split()[:2]
    return (int(h) * 60 + int(m) - 7 * 60) % 1440

def local_date_for_slot(slot, now):
    """Date the slot belongs to, even if GitHub ran it a bit late (or past midnight)."""
    cand = now.replace(hour=slot // 60, minute=slot % 60, second=0, microsecond=0)
    if cand > now + dt.timedelta(minutes=2):
        cand -= dt.timedelta(days=1)
    return cand.date()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--slot", help="cron string that triggered this run")
    ap.add_argument("--test", action="store_true")
    ap.add_argument("--dry-run", metavar="YYYY-MM-DD")
    ap.add_argument("--print-crons", action="store_true")
    ap.add_argument("--tick", action="store_true", help="called every 5 min by an outside timer")
    a = ap.parse_args()

    if a.print_crons:
        for m in all_slots():
            u = (m + 7 * 60) % 1440
            print(f"    - cron: '{u % 60} {u // 60} * * *'   # {fmt(m)} Phoenix")
        return
    if a.dry_run:
        d = dt.date.fromisoformat(a.dry_run)
        for m, msg in sorted(events_for(d), key=lambda x: x[0]):
            print(f"===== {fmt(m)} =====\n{msg}\n")
        return
    now = dt.datetime.now(TZ)
    if a.tick:
        # Outside timer fires every 5 minutes; this run owns the 5-minute window it started in.
        slot = (now.hour * 60 + now.minute) // 5 * 5
        msgs = [msg for m, msg in events_for(now.date()) if m == slot]
        for msg in msgs:
            send(msg)
        print(f"{now:%Y-%m-%d %H:%M} window {fmt(slot)}: sent {len(msgs)} message(s)")
        return
    if a.test or not a.slot:
        send("✅ **Study bot is connected.** Here's what today's briefing looks like:")
        send(briefing(now.date()))
        return
    slot = slot_from_cron(a.slot)
    d = local_date_for_slot(slot, now)
    msgs = [msg for m, msg in events_for(d) if m == slot]
    for msg in msgs:
        send(msg)
    print(f"{d} {fmt(slot)}: sent {len(msgs)} message(s)")


if __name__ == "__main__":
    main()
