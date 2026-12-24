"""
Fetch local Apple Calendar events (macOS Calendar.app via AppleScript)
and lightweight weather info (wttr.in), with caching and graceful fallbacks.
"""

from __future__ import annotations

import imaplib
import email
from email.header import decode_header
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

_cal_cache: dict[str, Any] = {"ts": 0.0, "events": [], "error": None}
_weather_cache: dict[str, Any] = {"ts": 0.0, "city": "", "data": None}
_mail_cache: dict[str, Any] = {"ts": 0.0, "messages": [], "unread_total": 0, "source": "", "error": None}

MAIL_CONFIG_FILE = Path(__file__).resolve().parent.parent / "data" / "mail_config.json"


def _fetch_ics_calendar(ics_url: str, max_events: int = 5) -> list[dict]:
    """Cross-platform lightweight iCalendar (.ics / webcal://) URL parser for Linux/Docker/Windows/macOS."""
    url = ics_url.strip()
    if url.lower().startswith("webcal://"):
        url = "https://" + url[9:]
    req = urllib.request.Request(url, headers={"User-Agent": "E290-Display/2.2"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        text = resp.read().decode("utf-8", errors="replace")
    # Unfold folded ICS lines (RFC 5545)
    text = re.sub(r"\r?\n[ \t]", "", text)
    now = datetime.now()
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    window_end = today_start + timedelta(days=3)
    utc_offset = datetime.now() - datetime.utcnow()

    parsed: list[tuple[datetime, dict]] = []
    seen: set[tuple[str, str]] = set()
    for block in text.split("BEGIN:VEVENT")[1:]:
        body = block.split("END:VEVENT", 1)[0]
        m_dt = re.search(r"^DTSTART[^:]*:([^\r\n]+)", body, flags=re.M)
        m_sum = re.search(r"^SUMMARY[^:]*:([^\r\n]+)", body, flags=re.M)
        m_rrule = re.search(r"^RRULE:([^\r\n]+)", body, flags=re.M)
        if not m_dt or not m_sum:
            continue
        raw_dt = m_dt.group(1).strip()
        summary = m_sum.group(1).strip().replace("\\,", ",").replace("\\n", " ").replace("\\;", ";")
        all_day = len(raw_dt) == 8 and raw_dt.isdigit()
        try:
            if all_day:
                dt = datetime.strptime(raw_dt, "%Y%m%d")
            elif raw_dt.endswith("Z"):
                dt = datetime.strptime(raw_dt, "%Y%m%dT%H%M%SZ") + utc_offset
            else:
                dt = datetime.strptime(raw_dt[:15], "%Y%m%dT%H%M%S")
        except ValueError:
            continue

        # Handle simple recurring events (DAILY / WEEKLY / YEARLY) projecting into [today_start, window_end)
        occ_dates: list[datetime] = []
        if today_start <= dt < window_end:
            occ_dates.append(dt)
        elif m_rrule and dt < window_end:
            rrule = m_rrule.group(1).upper()
            for d_off in range(3):
                cand_day = today_start + timedelta(days=d_off)
                if cand_day.date() < dt.date():
                    continue
                if "FREQ=DAILY" in rrule:
                    occ_dates.append(cand_day.replace(hour=dt.hour, minute=dt.minute, second=dt.second))
                elif "FREQ=WEEKLY" in rrule and cand_day.weekday() == dt.weekday():
                    occ_dates.append(cand_day.replace(hour=dt.hour, minute=dt.minute, second=dt.second))
                elif "FREQ=YEARLY" in rrule and (cand_day.month, cand_day.day) == (dt.month, dt.day):
                    occ_dates.append(cand_day.replace(hour=dt.hour, minute=dt.minute, second=dt.second))

        for occ in occ_dates:
            day_diff = (occ.date() - now.date()).days
            if day_diff < 0:
                continue
            if all_day:
                t_str = "全天" if day_diff == 0 else ("明·全天" if day_diff == 1 else occ.strftime("%m/%d"))
            else:
                hhmm = occ.strftime("%H:%M")
                t_str = hhmm if day_diff == 0 else (f"明{hhmm}" if day_diff == 1 else occ.strftime("%m/%d"))
            key = (t_str, summary)
            if key not in seen:
                seen.add(key)
                parsed.append((occ, {"time": t_str, "title": summary}))
    parsed.sort(key=lambda x: x[0])
    return [ev for _, ev in parsed[:max_events]]


def _fetch_macos_sqlite_calendar(max_events: int = 5) -> list[dict] | None:
    """Fast (<10ms) read-only query against macOS Calendar.sqlitedb OccurrenceCache (supports recurring events)."""
    candidates = [
        Path.home() / "Library/Group Containers/group.com.apple.calendar/Calendar.sqlitedb",
        Path.home() / "Library/Calendars/Calendar.sqlitedb",
    ]
    db_path = next((p for p in candidates if p.exists()), None)
    if db_path is None:
        return None
    APPLE_EPOCH = 978307200  # 2001-01-01 00:00:00 UTC
    now = datetime.now()
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    start_apple = today_start.timestamp() - APPLE_EPOCH
    end_apple = (today_start + timedelta(days=3)).timestamp() - APPLE_EPOCH

    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
    try:
        rows = con.execute(
            """
            SELECT ci.summary, oc.occurrence_date, ci.all_day
            FROM OccurrenceCache oc
            JOIN CalendarItem ci ON oc.event_id = ci.ROWID
            WHERE oc.occurrence_date >= ? AND oc.occurrence_date < ?
            ORDER BY oc.occurrence_date ASC
            LIMIT 60
            """,
            (start_apple, end_apple),
        ).fetchall()
    finally:
        con.close()

    events: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for summary, occ, all_day in rows:
        title = str(summary or "").strip()
        if not title:
            continue
        dt = datetime.fromtimestamp(float(occ) + APPLE_EPOCH)
        day_diff = (dt.date() - now.date()).days
        if day_diff < 0:
            continue
        if all_day:
            t_str = "全天" if day_diff == 0 else ("明·全天" if day_diff == 1 else dt.strftime("%m/%d"))
        else:
            hhmm = dt.strftime("%H:%M")
            t_str = hhmm if day_diff == 0 else (f"明{hhmm}" if day_diff == 1 else dt.strftime("%m/%d"))
        key = (t_str, title)
        if key in seen:
            continue
        seen.add(key)
        events.append({"time": t_str, "title": title})
        if len(events) >= max_events:
            break
    return events


def fetch_apple_calendar(max_events: int = 5, ttl_seconds: int = 300, ics_url_override: str = "") -> list[dict]:
    now = time.time()
    if now - _cal_cache["ts"] < ttl_seconds and _cal_cache["ts"] > 0:
        return list(_cal_cache["events"])

    # Cross-platform ICS URL override (works on Linux / Docker / Windows / macOS!)
    ics_url = (ics_url_override or os.environ.get("E290_ICS_URL", "")).strip()
    if ics_url:
        try:
            events = _fetch_ics_calendar(ics_url, max_events=max_events)
            _cal_cache.update({"ts": now, "events": events, "error": None})
            return events
        except Exception as exc:
            _cal_cache.update({"ts": now, "error": str(exc)})
            return list(_cal_cache["events"])

    if sys.platform != "darwin":
        _cal_cache.update({"ts": now, "events": [], "error": "Set E290_ICS_URL on non-macOS hosts"})
        return []

    # Fast path on macOS: direct read-only SQLite OccurrenceCache (<10ms, includes recurring events)
    try:
        sql_events = _fetch_macos_sqlite_calendar(max_events=max_events)
        if sql_events is not None:
            _cal_cache.update({"ts": now, "events": sql_events, "error": None})
            return sql_events
    except Exception as exc:
        sys.stderr.write(f"[Calendar] SQLite read skipped ({exc}); trying JXA fallback...\n")
        sys.stderr.flush()

    # Fallback: JXA script reads today & tomorrow events from Calendar.app
    jxa = r"""
    const app = Application("Calendar");
    const now = new Date();
    const start = new Date(now.getFullYear(), now.getMonth(), now.getDate(), 0, 0, 0);
    const end = new Date(start.getTime() + 2 * 24 * 3600 * 1000);
    const results = [];
    const cals = app.calendars();
    for (let i = 0; i < cals.length; i++) {
      try {
        const evs = cals[i].events.whose({
          _and: [
            { startDate: { _greaterThanEquals: start } },
            { startDate: { _lessThan: end } }
          ]
        })();
        for (let j = 0; j < evs.length; j++) {
          const ev = evs[j];
          const sd = ev.startDate();
          const allDay = ev.alldayEvent();
          results.push({
            ts: sd.getTime(),
            isToday: sd.getDate() === now.getDate(),
            allDay: !!allDay,
            hhmm: String(sd.getHours()).padStart(2, "0") + ":" + String(sd.getMinutes()).padStart(2, "0"),
            title: String(ev.summary() || "")
          });
        }
      } catch (e) {}
    }
    results.sort((a, b) => a.ts - b.ts);
    JSON.stringify(results);
    """
    try:
        proc = subprocess.run(
            ["osascript", "-l", "JavaScript", "-e", jxa],
            capture_output=True,
            text=True,
            timeout=6,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            raw = json.loads(proc.stdout.strip())
            events: list[dict] = []
            for item in raw[:max_events]:
                if item.get("allDay"):
                    t_str = "全天" if item.get("isToday") else "明·全天"
                else:
                    t_str = item["hhmm"] if item.get("isToday") else f"明{item['hhmm']}"
                events.append({"time": t_str, "title": item.get("title", "")})
            _cal_cache.update({"ts": now, "events": events, "error": None})
            return events
        _cal_cache.update({"ts": now, "events": [], "error": proc.stderr.strip()})
    except Exception as exc:
        _cal_cache.update({"ts": now, "events": [], "error": str(exc)})
    return list(_cal_cache["events"])


def fetch_weather(city: str = "", ttl_seconds: int = 1800) -> dict | None:
    now = time.time()
    if (
        _weather_cache["data"] is not None
        and _weather_cache["city"] == city
        and now - _weather_cache["ts"] < ttl_seconds
    ):
        return dict(_weather_cache["data"])

    loc = urllib.parse.quote(city.strip()) if city.strip() else ""
    url = f"https://wttr.in/{loc}?format=j1&lang=zh"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "curl/8.0"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        cur = payload["current_condition"][0]
        temp = cur.get("temp_C")
        lang_zh = cur.get("lang_zh")
        if lang_zh and isinstance(lang_zh, list):
            cond = lang_zh[0].get("value", "")
        else:
            cond = cur.get("weatherDesc", [{}])[0].get("value", "")
        area = city.strip()
        if not area:
            nearest = payload.get("nearest_area", [{}])[0]
            area = nearest.get("areaName", [{}])[0].get("value", "")
        data = {"city": area, "temp": temp, "cond": cond}
        _weather_cache.update({"ts": now, "city": city, "data": data})
        return data
    except Exception:
        return _weather_cache["data"]


def _decode_mime(raw: str | None) -> str:
    if not raw:
        return ""
    parts = decode_header(raw)
    out = []
    for chunk, enc in parts:
        if isinstance(chunk, bytes):
            try:
                out.append(chunk.decode(enc or "utf-8", errors="replace"))
            except Exception:
                out.append(chunk.decode("utf-8", errors="replace"))
        else:
            out.append(str(chunk))
    return "".join(out).strip()


def _clean_sender(sender: str) -> str:
    s = sender.strip()
    if "<" in s:
        name = s.split("<", 1)[0].strip().strip('"').strip("'")
        if name:
            return name
        return s.split("<", 1)[1].rstrip(">").split("@")[0]
    return s.split("@")[0] if "@" in s else s


def _clean_body_text(raw: str, max_chars: int = 240) -> str:
    import re
    txt = raw.replace("\ufffc", " ").replace("\xa0", " ").replace("\r\n", "\n").replace("\r", "\n")
    # Strip HTML tags if any
    if "<html" in txt.lower() or "<div" in txt.lower() or "<p>" in txt.lower():
        txt = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", txt, flags=re.S | re.I)
        txt = re.sub(r"<[^>]+>", " ", txt)
    # Collapse whitespace and noisy URLs
    txt = re.sub(r"https?://\S+", "[链接]", txt)
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in txt.split("\n")]
    lines = [ln for ln in lines if ln]
    joined = "\n".join(lines)
    return joined[:max_chars] if joined else "(正文为空或纯图片邮件)"


def _fetch_imap_unread(cfg: dict, max_items: int = 12) -> dict:
    host = cfg.get("host", "").strip()
    port = int(cfg.get("port", 993))
    user = cfg.get("user", "").strip()
    password = cfg.get("password", "")
    folder = cfg.get("folder", "INBOX")
    if not host or not user or not password:
        return {"messages": [], "unread_total": 0, "source": "imap", "error": "IMAP 配置不完整"}

    conn = imaplib.IMAP4_SSL(host, port, timeout=8)
    try:
        conn.login(user, password)
        conn.select(folder, readonly=True)
        status, data = conn.search(None, "UNSEEN")
        if status != "OK":
            return {"messages": [], "unread_total": 0, "source": "imap", "error": "搜索失败"}
        ids = data[0].split() if data and data[0] else []
        unread_total = len(ids)
        msgs = []
        for msg_id in reversed(ids[-max_items:]):
            st, msg_data = conn.fetch(msg_id, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)])")
            if st != "OK" or not msg_data:
                continue
            raw_hdr = msg_data[0][1] if isinstance(msg_data[0], tuple) else b""
            parsed = email.message_from_bytes(raw_hdr)
            sender = _clean_sender(_decode_mime(parsed.get("From", "")))
            subject = _decode_mime(parsed.get("Subject", "")) or "(无主题)"
            msgs.append({
                "id": msg_id.decode("ascii", errors="ignore"),
                "source": "imap",
                "sender": sender,
                "subject": subject,
                "date": "",
            })
        return {"messages": msgs, "unread_total": unread_total, "source": "imap", "error": None}
    finally:
        try:
            conn.logout()
        except Exception:
            pass


def _fetch_apple_mail_unread(max_items: int = 12) -> dict:
    applescript = """
    tell application "Mail"
        set totalUnread to 0
        set outLines to {}
        repeat with acc in accounts
            try
                set accName to name of acc
                repeat with mb in mailboxes of acc
                    set mbName to name of mb
                    if mbName is "INBOX" or mbName is "收件箱" or mbName is "Inbox" then
                        set uc to unread count of mb
                        set totalUnread to totalUnread + uc
                        if uc > 0 then
                            set cnt to count of messages of mb
                            set lim to 6
                            if cnt < lim then set lim to cnt
                            repeat with i from 1 to lim
                                set m to message i of mb
                                if read status of m is false then
                                    set d to date received of m
                                    set y to year of d as integer
                                    set mo to (month of d as integer)
                                    set dy to day of d as integer
                                    set secs to time of d as integer
                                    set ymd to ((y * 10000 + mo * 100 + dy) as string)
                                    set secStr to (secs as string)
                                    set posStr to (i as string)
                                    set rowStr to ymd & "|" & secStr & "|||" & accName & "|||" & mbName & "|||" & posStr & "|||" & (sender of m) & "|||" & (subject of m)
                                    set end of outLines to rowStr
                                end if
                            end repeat
                        end if
                    end if
                end repeat
            end try
        end repeat
        set AppleScript's text item delimiters to linefeed
        return (totalUnread as string) & linefeed & (outLines as string)
    end tell
    """
    proc = subprocess.run(
        ["osascript", "-e", applescript],
        capture_output=True,
        text=True,
        timeout=14,
    )
    if proc.returncode != 0:
        return {"messages": [], "unread_total": 0, "source": "apple_mail", "error": proc.stderr.strip()}
    lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    if not lines:
        return {"messages": [], "unread_total": 0, "source": "apple_mail", "error": None}
    try:
        total = int(lines[0].strip())
    except ValueError:
        total = 0
    parsed_msgs = []
    for ln in lines[1:]:
        parts = ln.split("|||")
        if len(parts) >= 6:
            key_parts = parts[0].split("|")
            try:
                ymd = int(key_parts[0])
                secs = int(key_parts[1])
                sort_key = (ymd, secs)
                mm = (ymd // 100) % 100
                dd = ymd % 100
                hh = secs // 3600
                mi = (secs % 3600) // 60
                date_str = f"{mm:02d}/{dd:02d} {hh:02d}:{mi:02d}"
            except Exception:
                sort_key = (0, 0)
                date_str = ""
            parsed_msgs.append((
                sort_key,
                {
                    "source": "apple_mail",
                    "account": parts[1],
                    "mailbox": parts[2],
                    "id": parts[3],
                    "sender": _clean_sender(parts[4]),
                    "subject": parts[5].strip() or "(无主题)",
                    "date": date_str,
                },
            ))
    parsed_msgs.sort(key=lambda x: x[0], reverse=True)
    msgs = [m for _, m in parsed_msgs[:max_items]]
    return {"messages": msgs, "unread_total": total, "source": "apple_mail", "error": None}


def fetch_email_body(msg: dict) -> str:
    """Fetch plain-text body snippet for a single email on demand."""
    if msg.get("body"):
        return msg["body"]

    if msg.get("source") == "imap" and MAIL_CONFIG_FILE.exists():
        try:
            cfg = json.loads(MAIL_CONFIG_FILE.read_text(encoding="utf-8"))
            conn = imaplib.IMAP4_SSL(cfg["host"], int(cfg.get("port", 993)), timeout=8)
            try:
                conn.login(cfg["user"], cfg["password"])
                conn.select(cfg.get("folder", "INBOX"), readonly=True)
                st, data = conn.fetch(msg["id"].encode("ascii"), "(BODY.PEEK[])")
                if st == "OK" and data and isinstance(data[0], tuple):
                    em = email.message_from_bytes(data[0][1])
                    text_part = ""
                    if em.is_multipart():
                        for part in em.walk():
                            ctype = part.get_content_type()
                            if ctype == "text/plain" and "attachment" not in str(part.get("Content-Disposition", "")):
                                payload = part.get_payload(decode=True) or b""
                                text_part = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
                                break
                        if not text_part:
                            for part in em.walk():
                                if part.get_content_type() == "text/html":
                                    payload = part.get_payload(decode=True) or b""
                                    text_part = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
                                    break
                    else:
                        payload = em.get_payload(decode=True) or b""
                        text_part = payload.decode(em.get_content_charset() or "utf-8", errors="replace")
                    body = _clean_body_text(text_part)
                    msg["body"] = body
                    return body
            finally:
                try:
                    conn.logout()
                except Exception:
                    pass
        except Exception as exc:
            return f"读取正文失败: {exc}"

    if msg.get("source") == "apple_mail" and msg.get("id"):
        acc = msg.get("account", "").replace('"', '\\"')
        mb = msg.get("mailbox", "INBOX").replace('"', '\\"')
        pos = int(msg.get("id", "1"))
        applescript = f"""
        tell application "Mail"
            set targetMb to mailbox "{mb}" of account "{acc}"
            set txt to (content of message {pos} of targetMb as string)
            if (length of txt) > 1200 then set txt to text 1 thru 1200 of txt
            return txt
        end tell
        """
        try:
            proc = subprocess.run(["osascript", "-e", applescript], capture_output=True, text=True, timeout=6)
            if proc.returncode == 0:
                body = _clean_body_text(proc.stdout)
                msg["body"] = body
                return body
        except Exception as exc:
            return f"读取正文失败: {exc}"

    return "(无法读取该邮件正文)"


def fetch_unread_emails(max_items: int = 12, ttl_seconds: int = 120, force: bool = False) -> dict:
    """Fetch unread emails from IMAP (if configured in data/mail_config.json) or macOS Mail.app."""
    now = time.time()
    if not force and _mail_cache["ts"] > 0 and now - _mail_cache["ts"] < ttl_seconds:
        return dict(_mail_cache)

    result: dict[str, Any]
    if MAIL_CONFIG_FILE.exists():
        try:
            cfg = json.loads(MAIL_CONFIG_FILE.read_text(encoding="utf-8"))
            if cfg.get("enabled") and cfg.get("host"):
                result = _fetch_imap_unread(cfg, max_items=max_items)
            else:
                result = _fetch_apple_mail_unread(max_items=max_items)
        except Exception as exc:
            result = {"messages": [], "unread_total": 0, "source": "imap", "error": str(exc)}
    else:
        try:
            result = _fetch_apple_mail_unread(max_items=max_items)
        except Exception as exc:
            result = {"messages": [], "unread_total": 0, "source": "apple_mail", "error": str(exc)}

    result["ts"] = now
    _mail_cache.update(result)
    return dict(_mail_cache)

