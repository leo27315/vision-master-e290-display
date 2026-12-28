#!/usr/bin/env python3
"""
Vision Master E290 Wireless Display Server (v2.1.0).

Listens on 0.0.0.0:8790 so Heltec Vision Master E290 can poll /frame.bin over Wi-Fi,
provides a modern Web Control Studio (http://localhost:8790) with live E-Ink preview,
hardware telemetry, GitHub Star Counter, Pomodoro timer, Meshtastic bridge,
AI Coding Agent / Home Assistant webhooks, Night Auto-Sleep & 1-Click Wireless OTA.
"""

from __future__ import annotations

import base64
import json
import os
import socket
import sys
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

SERVER_DIR = Path(__file__).resolve().parent
PROJECT_DIR = SERVER_DIR.parent
DATA_DIR = PROJECT_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)

sys.path.insert(0, str(SERVER_DIR))
import apple_calendar  # noqa: E402
import renderer  # noqa: E402

STATE_FILE = DATA_DIR / "state.json"
LATEST_BIN = DATA_DIR / "latest.bin"
LATEST_PNG = DATA_DIR / "latest.png"

LOCK = threading.Lock()

_github_cache: dict[str, Any] = {"repo": "", "ts": 0.0, "data": {}}

DEFAULT_STATE: dict[str, Any] = {
    "mode": "agy",
    "title": "VISION MASTER E290",
    "status": "ONLINE",
    "body": "E290 无线墨水屏已就绪！\n打开 Web Studio 或发送 Webhook 即可秒刷上屏。",
    "footer": "",
    "items": [
        "[x] Flash E290 v2.1.0 firmware",
        "[ ] Try GitHub Star Counter & Pomodoro",
        "[ ] Connect Claude Code / Home Assistant hook",
    ],
    "lines": [],
    "badge": "",
    "city": "",
    "note": "",
    "ics_url": "",
    "mail_page": 0,
    "mail_index": -1,
    "github_repo": "leo27315/vision-master-e290-display",
    "pomodoro": {
        "state": "idle",       # idle | running | paused | done
        "phase": "focus",      # focus | break
        "duration_sec": 1500,
        "remaining_sec": 1500,
        "end_ts": 0.0,
        "sessions": 0,
        "label": "Deep Work",
    },
    "meshtastic": {
        "sender": "Waiting...",
        "channel": "Private",
        "text": "运行 integrations/lora-auto-bridge.py 即可热插拔自动同步消息上屏。",
        "snr": "",
        "rx_time": "",
        "history": [],
    },
    "mesh_auto_return_sec": 0,
    "sleep_seconds": 300,
    "refresh_mode": "auto",
    "rotate_180": True,
    "night_sleep_enabled": False,
    "night_start": "00:00",
    "night_end": "07:30",
    "mac_lock_away": False,
    "mac_away_slot": 0,
    "updated_at": "",
    "frame_hash": "",
    "e290": {
        "last_seen": None,
        "ip": None,
        "battery_pct": None,
        "battery_mv": None,
    },
}


def load_state() -> dict[str, Any]:
    if STATE_FILE.exists():
        try:
            saved = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            merged = json.loads(json.dumps(DEFAULT_STATE))
            merged.update(saved)
            merged["e290"] = {**DEFAULT_STATE["e290"], **saved.get("e290", {})}
            merged["pomodoro"] = {**DEFAULT_STATE["pomodoro"], **saved.get("pomodoro", {})}
            merged["meshtastic"] = {**DEFAULT_STATE["meshtastic"], **saved.get("meshtastic", {})}
            return merged
        except Exception:
            pass
    return json.loads(json.dumps(DEFAULT_STATE))


STATE: dict[str, Any] = load_state()
MESH_RETURN_MODE: str | None = None
MESH_RETURN_DEADLINE: float = 0.0


def save_state() -> None:
    STATE_FILE.write_text(json.dumps(STATE, ensure_ascii=False, indent=2), encoding="utf-8")


def fetch_github_stats(repo: str, ttl_seconds: int = 300, force: bool = False) -> dict[str, Any]:
    repo = (repo or "").strip().strip("/")
    if "/" not in repo:
        return {"error": "Invalid owner/repo"}
    now = time.time()
    if not force and _github_cache["repo"] == repo and (now - _github_cache["ts"]) < ttl_seconds and _github_cache["data"]:
        return dict(_github_cache["data"])
    headers = {
        "User-Agent": "vision-master-e290-display/2.1.0",
        "Accept": "application/vnd.github+json",
    }
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        req = urllib.request.Request(f"https://api.github.com/repos/{repo}", headers=headers)
        with urllib.request.urlopen(req, timeout=5) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
        data = {
            "stars": int(raw.get("stargazers_count", 0)),
            "forks": int(raw.get("forks_count", 0)),
            "issues": int(raw.get("open_issues_count", 0)),
            "watchers": int(raw.get("subscribers_count", raw.get("watchers_count", 0))),
            "language": raw.get("language") or "",
            "updated": datetime.now().strftime("%H:%M"),
        }
        _github_cache.update({"repo": repo, "ts": now, "data": data})
        return dict(data)
    except Exception as exc:
        if _github_cache["repo"] == repo and _github_cache["data"]:
            return dict(_github_cache["data"])
        return {"error": str(exc)[:36]}


def _sync_pomodoro_clock() -> dict[str, Any]:
    """Update Pomodoro remaining_sec based on wall clock without blocking."""
    p = STATE["pomodoro"]
    if p.get("state") == "running":
        rem = int(round(float(p.get("end_ts", 0.0)) - time.time()))
        if rem <= 0:
            p["remaining_sec"] = 0
            p["state"] = "done"
            p["end_ts"] = 0.0
            if p.get("phase") == "focus":
                p["sessions"] = int(p.get("sessions", 0)) + 1
        else:
            p["remaining_sec"] = rem
    return p


def _apply_pomodoro_action(action: str, minutes: int | None = None, label: str | None = None) -> dict[str, Any]:
    p = _sync_pomodoro_clock()
    if label is not None:
        p["label"] = label.strip() or p.get("label") or "Deep Work"

    act = (action or "toggle").lower()
    if act == "toggle":
        act = "pause" if p.get("state") == "running" else "start"

    if act == "focus":
        dur = max(1, int(minutes or 25)) * 60
        p.update({"phase": "focus", "duration_sec": dur, "remaining_sec": dur, "state": "running", "end_ts": time.time() + dur})
    elif act == "break":
        dur = max(1, int(minutes or 5)) * 60
        p.update({"phase": "break", "duration_sec": dur, "remaining_sec": dur, "state": "running", "end_ts": time.time() + dur})
    elif act == "start":
        if minutes is not None:
            dur = max(1, int(minutes)) * 60
            p["duration_sec"] = dur
            p["remaining_sec"] = dur
        rem = int(p.get("remaining_sec", 0))
        if rem <= 0 or p.get("state") == "done":
            rem = int(p.get("duration_sec", 1500))
            p["remaining_sec"] = rem
        p["state"] = "running"
        p["end_ts"] = time.time() + rem
    elif act == "pause":
        p["state"] = "paused"
        p["end_ts"] = 0.0
    elif act == "reset":
        dur = max(1, int(minutes)) * 60 if minutes is not None else int(p.get("duration_sec", 1500))
        p.update({"duration_sec": dur, "remaining_sec": dur, "state": "idle", "end_ts": 0.0})
    return p


def _compute_night_force_sleep() -> int:
    """Return deep-sleep duration in seconds if currently inside configured night window, else 0."""
    if not STATE.get("night_sleep_enabled", False):
        return 0
    try:
        sh, sm = [int(x) for x in str(STATE.get("night_start", "00:00")).split(":", 1)]
        eh, em = [int(x) for x in str(STATE.get("night_end", "07:30")).split(":", 1)]
    except Exception:
        return 0

    now = datetime.now()
    cur_m = now.hour * 60 + now.minute
    start_m = sh * 60 + sm
    end_m = eh * 60 + em
    if start_m == end_m:
        return 0

    in_window = (start_m <= cur_m < end_m) if start_m < end_m else (cur_m >= start_m or cur_m < end_m)
    if not in_window:
        return 0

    wake_dt = now.replace(hour=eh, minute=em, second=0, microsecond=0)
    if wake_dt <= now:
        wake_dt += timedelta(days=1)
    secs = int((wake_dt - now).total_seconds())
    return max(60, min(secs, 43200))


def render_current_state(image_bytes: bytes | None = None) -> tuple[bytes, str]:
    mode = STATE.get("mode", "agy")
    bat = STATE.get("e290", {}).get("battery_pct")

    if mode == "image" and image_bytes is not None:
        mono = renderer.render_image_file(image_bytes)
    elif mode == "image" and LATEST_PNG.exists():
        mono = renderer.render_image_file(str(LATEST_PNG))
    elif mode == "daily":
        events = list(apple_calendar._cal_cache.get("events", []))
        weather = apple_calendar._weather_cache.get("data")
        mono = renderer.render_daily(events=events, weather=weather, battery_pct=bat, note=STATE.get("note", ""))
    elif mode == "mail":
        mail_data = dict(apple_calendar._mail_cache)
        all_msgs = mail_data.get("messages", [])
        total_pages = max(1, (len(all_msgs) + 3) // 4)
        mail_page = int(STATE.get("mail_page", 0)) % total_pages
        mail_index = int(STATE.get("mail_index", -1))
        if mail_index >= 0 and all_msgs:
            mail_index = min(mail_index, len(all_msgs) - 1)
            target_msg = all_msgs[mail_index]
            body_txt = apple_calendar.fetch_email_body(target_msg)
            mono = renderer.render_mail_detail(
                msg=target_msg,
                body_text=body_txt,
                index=mail_index,
                total=len(all_msgs),
                battery_pct=bat,
            )
        else:
            page_msgs = all_msgs[mail_page * 4 : mail_page * 4 + 4]
            mono = renderer.render_mail(
                messages=page_msgs,
                unread_total=mail_data.get("unread_total", 0),
                source=mail_data.get("source", ""),
                error=mail_data.get("error"),
                battery_pct=bat,
                page=mail_page,
                total_pages=total_pages,
            )
    elif mode == "todo":
        mono = renderer.render_todo(title=STATE.get("title", "今日待办"), items=STATE.get("items", []), battery_pct=bat)
    elif mode == "github":
        repo = str(STATE.get("github_repo", "leo27315/vision-master-e290-display"))
        stats = dict(_github_cache["data"]) if _github_cache["repo"] == repo else {}
        mono = renderer.render_github(repo=repo, stats=stats, battery_pct=bat)
    elif mode == "pomodoro":
        p = _sync_pomodoro_clock()
        mono = renderer.render_pomodoro(pomo=p, battery_pct=bat)
    elif mode == "meshtastic":
        mono = renderer.render_meshtastic(mesh=STATE.get("meshtastic"), battery_pct=bat)
    elif mode == "card":
        mono = renderer.render_card(
            title=STATE.get("title", "信息卡"),
            lines=STATE.get("lines", []),
            badge=STATE.get("badge", ""),
        )
    else:
        mono = renderer.render_agy(
            title=STATE.get("title", "VISION MASTER E290"),
            status=STATE.get("status", "ONLINE"),
            body=STATE.get("body", ""),
            footer=STATE.get("footer", ""),
            battery_pct=bat,
        )

    frame = renderer.pack_e290_frame(mono, rotate_180=bool(STATE.get("rotate_180", True)))
    fhash = renderer.frame_hash(frame)
    LATEST_BIN.write_bytes(frame)
    mono.save(LATEST_PNG)
    STATE["frame_hash"] = fhash
    STATE["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    save_state()
    return frame, fhash


def _notify_e290_live_push(frame: bytes, fhash: str, force_full: bool = False) -> None:
    """If E290 is awake/listening in Always-On mode, push immediately via base64 (best-effort)."""
    ip = STATE.get("e290", {}).get("ip")
    if not ip:
        return
    try:
        b64_payload = base64.b64encode(frame)
        rmode = "full" if force_full else str(STATE.get("refresh_mode", "auto"))
        req = urllib.request.Request(
            f"http://{ip}/push",
            data=b64_payload,
            method="POST",
            headers={
                "Content-Type": "text/plain",
                "X-Frame-Hash": fhash,
                "X-Refresh-Mode": rmode,
            },
        )
        with urllib.request.urlopen(req, timeout=2.5):
            pass
    except Exception:
        pass


def get_lan_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


HTML_UI = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>Vision Master E290 · Control Studio</title>
<style>
  :root {
    --bg:#0b0d12; --card:#141821; --card2:#1a202c; --line:#273042;
    --fg:#edf2f7; --muted:#8f9bb3; --acc:#5ea1ff; --ok:#22c55e; --warn:#f59e0b; --err:#ef4444;
  }
  * { box-sizing:border-box; }
  body { margin:0; font-family:-apple-system,BlinkMacSystemFont,"SF Pro Display","PingFang SC",sans-serif; background:var(--bg); color:var(--fg); padding:20px 16px 48px; }
  .wrap { max-width:960px; margin:0 auto; }
  header { display:flex; justify-content:space-between; align-items:flex-end; flex-wrap:wrap; gap:10px; margin-bottom:18px; }
  h1 { margin:0; font-size:21px; letter-spacing:-.02em; }
  .sub { color:var(--muted); font-size:12px; margin-top:4px; }
  code { background:#090b0f; border:1px solid var(--line); border-radius:6px; padding:2px 6px; font-size:12px; color:#c8d8f0; }

  /* Hero E-Ink Bezel + Live Telemetry */
  .studio-hero { background:linear-gradient(145deg,#151b26,#10141c); border:1px solid var(--line); border-radius:18px; padding:20px; margin-bottom:18px; display:flex; flex-direction:column; align-items:center; gap:14px; }
  .bezel-outer { background:linear-gradient(160deg,#252a34,#14171e); padding:14px 20px 14px 16px; border-radius:16px; box-shadow:0 16px 40px rgba(0,0,0,.55), inset 0 1px 0 rgba(255,255,255,.08); display:flex; align-items:center; gap:14px; max-width:100%; }
  .bezel-screen { background:#eceae2; padding:8px; border-radius:6px; box-shadow:inset 0 2px 6px rgba(0,0,0,.35); }
  .bezel-screen img { display:block; width:592px; max-width:100%; height:auto; image-rendering:pixelated; border:1px solid #222; }
  .bezel-btns { display:flex; flex-direction:column; gap:10px; }
  .hw-btn { width:26px; height:26px; border-radius:50%; background:#2e3646; border:1px solid #48536a; color:#cbd5e1; font-size:11px; font-weight:700; cursor:pointer; display:flex; align-items:center; justify-content:center; padding:0; margin:0; }
  .hw-btn:hover { background:var(--acc); color:#07111f; }
  .telemetry { display:flex; gap:8px; flex-wrap:wrap; justify-content:center; }
  .pill { background:#0d1017; border:1px solid var(--line); border-radius:999px; padding:4px 11px; font-size:12px; color:var(--muted); display:inline-flex; align-items:center; gap:6px; }
  .pill b { color:var(--fg); }
  .dot { width:8px; height:8px; border-radius:50%; background:var(--muted); display:inline-block; }
  .dot.on { background:var(--ok); box-shadow:0 0 8px var(--ok); }
  .dot.off { background:var(--err); }

  /* Mode Switcher Bar */
  .tabs { display:flex; gap:8px; flex-wrap:wrap; margin-bottom:16px; }
  .tab { background:var(--card); border:1px solid var(--line); color:var(--muted); border-radius:10px; padding:8px 13px; font-size:13px; font-weight:600; cursor:pointer; margin:0; transition:.15s; }
  .tab:hover { border-color:var(--acc); color:var(--fg); }
  .tab.active { background:var(--acc); color:#07111f; border-color:var(--acc); }

  .grid { display:grid; grid-template-columns:1fr 1fr; gap:16px; }
  @media (max-width:760px){ .grid{ grid-template-columns:1fr; } .bezel-outer{ padding:10px; } }
  .card { background:var(--card); border:1px solid var(--line); border-radius:14px; padding:16px; }
  .card h2 { margin:0 0 10px; font-size:15px; display:flex; align-items:center; justify-content:space-between; }
  label { display:block; font-size:12px; color:var(--muted); margin:9px 0 4px; }
  input, textarea, select { width:100%; background:#0a0d13; color:var(--fg); border:1px solid var(--line); border-radius:8px; padding:8px 10px; font-size:13px; font-family:inherit; }
  textarea { min-height:78px; resize:vertical; }
  button { margin-top:10px; background:var(--acc); color:#07111f; border:none; border-radius:8px; padding:8px 14px; font-weight:700; cursor:pointer; font-size:13px; }
  button.sec { background:#232b3a; color:var(--fg); font-weight:600; }
  button.ok { background:var(--ok); color:#05140b; }
  button.warn { background:var(--warn); color:#1a1002; }
  .row { display:flex; gap:8px; flex-wrap:wrap; align-items:center; }

  /* Interactive Todo */
  .todo-list { display:flex; flex-direction:column; gap:6px; margin:8px 0; max-height:170px; overflow:auto; }
  .todo-row { display:flex; align-items:center; gap:8px; background:#0d1017; border:1px solid var(--line); border-radius:8px; padding:6px 10px; font-size:13px; }
  .todo-row input[type=checkbox] { width:16px; height:16px; margin:0; accent-color:var(--acc); }
  .todo-row span.done { text-decoration:line-through; color:var(--muted); }
  .todo-row .del { margin:0 0 0 auto; background:transparent; color:var(--muted); padding:2px 6px; font-size:12px; }

  /* Dropzone + Dither preview */
  .dropzone { border:1.5px dashed var(--line); border-radius:10px; padding:12px; text-align:center; background:#0a0d13; cursor:pointer; }
  .dropzone:hover { border-color:var(--acc); }
  .dropzone canvas { display:block; margin:8px auto 0; width:296px; max-width:100%; height:128px; image-rendering:pixelated; border:1px solid #333; background:#fff; }

  .toast { position:fixed; right:20px; bottom:20px; background:#166534; color:#fff; padding:10px 15px; border-radius:10px; display:none; font-size:13px; box-shadow:0 8px 24px rgba(0,0,0,.45); z-index:99; }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>◆ Vision Master E290 · Control Studio</h1>
      <div class="sub">拉图地址 <code>http://__LAN_IP__:8790/frame.bin</code> · mDNS <code>http://__MDNS_HOST__:8790</code></div>
    </div>
    <div class="row">
      <button class="sec" style="margin:0" onclick="refreshAll()">刷新状态</button>
    </div>
  </header>

  <section class="studio-hero">
    <div class="bezel-outer">
      <div class="bezel-screen"><img id="prev" src="/preview.png" alt="E290 Live Screen" /></div>
      <div class="bezel-btns">
        <button class="hw-btn" title="模拟按 C 键切屏" onclick="simBtn('c')">C</button>
        <button class="hw-btn" title="模拟按 P 键刷新/交互" onclick="simBtn('p')">P</button>
      </div>
    </div>
    <div class="telemetry" id="telemetry">
      <span class="pill"><span class="dot" id="dot"></span><b id="t_online">检测中…</b></span>
      <span class="pill">模式 <b id="t_mode">-</b></span>
      <span class="pill">固件 <b id="t_fw">-</b></span>
      <span class="pill">电量 <b id="t_bat">-</b></span>
      <span class="pill">Wi-Fi <b id="t_rssi">-</b></span>
      <span class="pill">刷新 <b id="t_ref">-</b></span>
    </div>
  </section>

  <div class="tabs" id="modeTabs">
    <button class="tab" data-m="agy" onclick="quickMode('agy')">◆ AI 看板</button>
    <button class="tab" data-m="daily" onclick="quickMode('daily')">☀ 日历天气</button>
    <button class="tab" data-m="mail" onclick="quickMode('mail')">✉ 未读邮件</button>
    <button class="tab" data-m="todo" onclick="quickMode('todo')">☑ 待办清单</button>
    <button class="tab" data-m="github" onclick="quickMode('github')">★ GitHub Star</button>
    <button class="tab" data-m="pomodoro" onclick="quickMode('pomodoro')">◉ 番茄钟</button>
    <button class="tab" data-m="meshtastic" onclick="quickMode('meshtastic')">◈ Meshtastic</button>
  </div>

  <div class="grid">
    <!-- 1. GitHub Live Star Counter + Pomodoro -->
    <div class="card">
      <h2>★ GitHub Star 实时计数器</h2>
      <label>监控仓库（owner/repo）</label>
      <input id="gh_repo" value="leo27315/vision-master-e290-display" />
      <div class="row">
        <button onclick="pushGithub(true)">拉取并上屏</button>
      </div>

      <hr style="border:none;border-top:1px solid var(--line);margin:16px 0" />
      <h2>◉ 番茄钟（0.5s 无闪局刷倒计时）</h2>
      <label>任务标签</label>
      <input id="pomo_label" value="Deep Work" />
      <div class="row">
        <button class="ok" onclick="pomoAction('focus',25)">▶ 25m 专注</button>
        <button class="sec" onclick="pomoAction('break',5)">☕ 5m 休息</button>
        <button class="warn" onclick="pomoAction('toggle')">⏯ 暂停/继续</button>
        <button class="sec" onclick="pomoAction('reset')">↺ 重置</button>
      </div>
    </div>

    <!-- 2. Interactive Todo Checklist -->
    <div class="card">
      <h2>☑ 交互式待办清单</h2>
      <label>清单标题</label>
      <input id="todo_title" value="今日待办" />
      <div class="todo-list" id="todo_list"></div>
      <div class="row">
        <input id="todo_new" placeholder="输入新待办回车添加…" style="flex:1" onkeydown="if(event.key==='Enter')addTodo()" />
        <button style="margin:0" onclick="addTodo()">添加并上屏</button>
      </div>
      <hr style="border:none;border-top:1px solid var(--line);margin:14px 0" />
      <h2>◈ LoRa 双向发信（Meshtastic / WhisperOS 热插拔）</h2>
      <div id="bridge_badge" style="font-size:12px;color:var(--muted);margin-bottom:8px">⏳ 正在检测 USB 桥接状态…</div>
      <div class="row">
        <input id="mesh_tx" placeholder="输入要通过 USB LoRa 节点发出的消息回车发送…" style="flex:1" onkeydown="if(event.key==='Enter')sendMesh()" />
        <button class="ok" style="margin:0" onclick="sendMesh()">发送 LoRa</button>
      </div>
      <div class="row" style="margin-top:8px">
        <span style="font-size:12px;color:var(--muted)">来消息上屏策略</span>
        <select id="mesh_return_sec" style="flex:1" onchange="saveMeshReturn()">
          <option value="0">长驻留（一直停在消息页，不自动切回）</option>
          <option value="30">弹窗 30 秒后自动切回原页面</option>
          <option value="60">弹窗 60 秒后自动切回原页面</option>
          <option value="120">弹窗 2 分钟后自动切回原页面</option>
          <option value="300">弹窗 5 分钟后自动切回原页面</option>
        </select>
        <button class="sec" style="margin:0" onclick="clearMeshHistory()" title="清空聊天流记录">清空记录</button>
      </div>
      <div id="mesh_hist" style="margin-top:8px;font-size:12px;color:var(--muted);display:flex;flex-direction:column;gap:4px"></div>
    </div>

    <!-- 3. AI Note + Calendar/Mail -->
    <div class="card">
      <h2>◆ AI / 便签消息看板</h2>
      <div class="row">
        <input id="agy_title" value="ANTIGRAVITY" style="flex:1" placeholder="标题" />
        <input id="agy_status" value="ONLINE" style="width:110px" placeholder="徽章" />
      </div>
      <label>正文（自动换行，支持中文）</label>
      <textarea id="agy_body">E290 无线桌面副屏已就绪！</textarea>
      <div class="row">
        <button onclick="pushAgy()">推送看板</button>
        <button class="sec" onclick="presetCamp()">露营应急卡</button>
        <button class="sec" onclick="presetParking()">临时挪车牌</button>
      </div>

      <hr style="border:none;border-top:1px solid var(--line);margin:14px 0" />
      <h2>☀ 日历天气 & 邮箱</h2>
      <div class="row">
        <input id="daily_city" placeholder="城市(如 Xian，留空自动)" style="flex:1" />
        <input id="daily_note" placeholder="底部备注(可选)" style="flex:1" />
      </div>
      <input id="daily_ics" placeholder="可选：iCloud/Google 日历 .ics 链接（留空读本机苹果日历）" style="margin-top:6px" />
      <div class="row">
        <button class="sec" onclick="pushDaily()">切日历天气</button>
        <button class="sec" onclick="pushMail()">切未读邮件</button>
      </div>
      <details style="margin-top:8px;font-size:12px;color:var(--muted)">
        <summary style="cursor:pointer">配置 IMAP 邮箱（留空默认读 Apple Mail）</summary>
        <input id="imap_host" placeholder="imap.qq.com" style="margin-top:6px" />
        <input id="imap_user" placeholder="you@qq.com" style="margin-top:6px" />
        <input id="imap_pass" type="password" placeholder="授权码" style="margin-top:6px" />
        <div class="row">
          <button class="sec" onclick="saveImap(true)">保存 IMAP</button>
          <button class="sec" onclick="saveImap(false)">用 Apple Mail</button>
        </div>
      </details>
    </div>

    <!-- 4. Photo Dither Upload + Night Sleep + 1-Click Wireless OTA -->
    <div class="card">
      <h2>🖼 拖图抖动预览上屏</h2>
      <div class="dropzone" id="dz" onclick="img_file.click()">
        <div style="font-size:12px;color:var(--muted)">点击或拖拽任意图片到此，实时预览 1-bit 墨水屏抖动效果</div>
        <canvas id="dither_cv" width="296" height="128"></canvas>
      </div>
      <input id="img_file" type="file" accept="image/*" style="display:none" />
      <div class="row">
        <button onclick="pushImage()">推送图片上屏</button>
      </div>

      <hr style="border:none;border-top:1px solid var(--line);margin:14px 0" />
      <h2>🌙 智能续航 & 无线 Web OTA</h2>
      <div class="row">
        <label style="margin:0;display:flex;align-items:center;gap:6px;color:var(--fg)">
          <input type="checkbox" id="night_on" style="width:16px;height:16px;margin:0" /> 夜间自动深睡
        </label>
        <input id="night_start" value="00:00" style="width:82px" title="开始时间" />
        <span style="color:var(--muted)">→</span>
        <input id="night_end" value="07:30" style="width:82px" title="唤醒时间" />
      </div>
      <div class="row" style="margin-top:8px">
        <span style="font-size:12px;color:var(--muted)">刷新间隔(秒)</span>
        <input id="sleep_sec" type="number" value="300" style="width:90px" />
        <button class="sec" style="margin:0" onclick="savePower()">保存策略</button>
      </div>
      <div class="row" style="margin-top:10px">
        <input id="ota_file" type="file" accept=".bin" style="flex:1" />
        <button class="warn" style="margin:0" onclick="pushOta()">无线 OTA</button>
      </div>
      <div class="row" style="margin-top:10px">
        <button class="ok" style="flex:1;margin:0" onclick="enterPocketBle()">📱 一键切入随身蓝牙模式 (iPhone ANCS 副屏)</button>
      </div>
    </div>

    <!-- 5. On-Device LittleFS Offline Photo Album -->
    <div class="card">
      <h2>💾 机身离线相册（最多存 16 张 · 断网按 P 翻页）</h2>
      <div style="font-size:12px;color:var(--muted);margin-bottom:8px">
        把当前预览画面（挪车牌、二维码、照片、离开铭牌）直接写进 E290 机身 Flash；外出无网按 <code>P</code>（或随时长按 <code>P</code>）本地秒翻！
      </div>
      <div class="row">
        <input id="album_title" placeholder="相册标题（如：离开铭牌 / 挪车牌）" style="flex:1" />
        <input id="album_slot" type="number" min="0" max="15" placeholder="自动槽位" style="width:92px" title="留空自动分配；0号槽默认作BLE离开铭牌" />
        <button class="ok" style="margin:0" onclick="saveToAlbum()">存当前屏进机身</button>
      </div>
      <div class="todo-list" id="album_list" style="margin-top:10px"></div>
    </div>

    <!-- 6. On-Device BLE Presence Auto-Away Radar -->
    <div class="card">
      <h2>📡 BLE 蓝牙接近感应（离开自动切铭牌）</h2>
      <div style="font-size:12px;color:var(--muted);margin-bottom:8px">
        E290 每 45 秒本地低功耗扫描目标蓝牙（推荐手表/手环/RAK4631/固定MAC设备），离开 ~90 秒自动切到指定离线槽位（如 0 号离开铭牌），回来自动恢复！
      </div>
      <div class="row">
        <button class="sec" style="margin:0" onclick="scanBle()">🔍 扫描附近蓝牙</button>
        <select id="ble_found" style="flex:1" onchange="if(this.value)ble_target.value=this.value">
          <option value="">点击扫描后在此快速选择设备…</option>
        </select>
      </div>
      <label>目标蓝牙名称关键词 或 MAC 地址（如 Apple Watch / R1 / aa:bb:...）</label>
      <input id="ble_target" placeholder="例如：R1 或手表/手环名或 MAC" />
      <div class="row" style="margin-top:8px">
        <label style="margin:0;display:flex;align-items:center;gap:6px;color:var(--fg)">
          <input type="checkbox" id="ble_on" style="width:16px;height:16px;margin:0" /> 开启自动切换
        </label>
        <span style="font-size:12px;color:var(--muted)">信号阈值</span>
        <input id="ble_rssi" type="number" value="-82" style="width:74px" />
        <span style="font-size:12px;color:var(--muted)">离开槽位#</span>
        <input id="ble_slot" type="number" min="0" max="15" value="0" style="width:62px" />
        <button style="margin:0" onclick="saveBle()">保存</button>
      </div>
      <hr style="border:none;border-top:1px solid var(--line);margin:12px 0" />
      <div class="row">
        <label style="margin:0;display:flex;align-items:center;gap:6px;color:var(--fg)">
          <input type="checkbox" id="mac_lock_on" style="width:16px;height:16px;margin:0" onchange="saveMacLock()" />
          💻 Mac 锁屏自动切 #0 离开铭牌，解锁秒恢复（最准，适配 Apple Watch 自动解锁）
        </label>
      </div>
      <hr style="border:none;border-top:1px solid var(--line);margin:12px 0" />
      <h3 style="margin:0 0 6px;font-size:14px">🛡️ 随身模式隐私遮罩（v3.1+）</h3>
      <div class="row">
        <span style="font-size:12px;color:var(--muted)">无操作自动隐藏通知（分钟，0=关闭）</span>
        <input id="pkt_priv_min" type="number" min="0" max="120" value="10" style="width:68px" />
        <label style="margin:0;display:flex;align-items:center;gap:5px;font-size:12px;color:var(--fg)">
          <input type="checkbox" id="pkt_ai_only" style="width:15px;height:15px;margin:0" /> 仅AI/微信/短信
        </label>
        <button class="sec" style="margin:0" onclick="savePocketCfg()">保存</button>
      </div>
      <hr style="border:none;border-top:1px solid var(--line);margin:12px 0" />
      <h3 style="margin:0 0 6px;font-size:14px">📡 机身 SX1262 直收 MeshCore 监听（纯接收·免电脑·不烧功放）</h3>
      <div id="lora_rx_status" style="font-size:12px;color:var(--muted);margin-bottom:6px">加载中…</div>
      <div class="row">
        <label style="margin:0;display:flex;align-items:center;gap:5px;font-size:12px;color:var(--fg)">
          <input type="checkbox" id="mc_rx_on" style="width:16px;height:16px;margin:0" /> 开启监听
        </label>
        <span style="font-size:12px;color:var(--muted)">频点MHz</span>
        <input id="mc_rx_freq" type="number" step="0.001" value="495.200" style="width:86px" />
        <span style="font-size:12px;color:var(--muted)">BW</span>
        <input id="mc_rx_bw" type="number" step="0.1" value="125.0" style="width:66px" />
        <span style="font-size:12px;color:var(--muted)">SF</span>
        <input id="mc_rx_sf" type="number" min="5" max="12" value="9" style="width:52px" />
        <span style="font-size:12px;color:var(--muted)">CR</span>
        <input id="mc_rx_cr" type="number" min="5" max="8" value="5" style="width:48px" />
      </div>
      <div class="row" style="margin-top:6px">
        <input id="mc_rx_ch" placeholder="可选附加频道（如 #xa 或私有频道名）" style="flex:1" />
        <input id="mc_rx_psk" placeholder="可选16B Base64私钥（#频道留空自动派生）" style="flex:1" />
        <button style="margin:0" onclick="saveLoraRx()">保存并重载</button>
      </div>
    </div>
  </div>
</div>
<div class="toast" id="toast">已更新</div>
<script>
let todoItems = [];
let pendingImageFile = null;

function showToast(msg){
  const t=document.getElementById('toast');
  t.textContent=msg; t.style.display='block';
  setTimeout(()=>t.style.display='none', 2400);
}

function renderTodoUI(){
  const box = document.getElementById('todo_list');
  box.innerHTML = '';
  todoItems.forEach((raw, idx)=>{
    const done = /^\[(x|X)\]/.test(raw.trim());
    const text = raw.replace(/^\[(x|X| )\]\s*/, '');
    const row = document.createElement('div');
    row.className = 'todo-row';
    row.innerHTML = `<input type="checkbox" ${done?'checked':''} onchange="toggleTodo(${idx})" />` +
                    `<span class="${done?'done':''}">${text.replace(/</g,'&lt;')}</span>` +
                    `<button class="del" onclick="delTodo(${idx})">✕</button>`;
    box.appendChild(row);
  });
}

function toggleTodo(i){
  const s = todoItems[i].trim();
  const done = /^\[(x|X)\]/.test(s);
  const label = s.replace(/^\[(x|X| )\]\s*/, '');
  todoItems[i] = (done ? '[ ] ' : '[x] ') + label;
  renderTodoUI();
  postJson({mode:'todo', title:todo_title.value, items:todoItems});
}
function delTodo(i){
  todoItems.splice(i, 1);
  renderTodoUI();
  postJson({mode:'todo', title:todo_title.value, items:todoItems});
}
function addTodo(){
  const v = todo_new.value.trim();
  if(!v) return;
  todoItems.push('[ ] ' + v);
  todo_new.value = '';
  renderTodoUI();
  postJson({mode:'todo', title:todo_title.value, items:todoItems});
}

async function refreshAll(){
  try {
    const r = await fetch('/api/status');
    const s = await r.json();
    document.getElementById('prev').src = '/preview.png?t=' + Date.now();
    document.getElementById('t_mode').textContent = s.mode;
    document.getElementById('sleep_sec').value = s.sleep_seconds;
    document.getElementById('gh_repo').value = s.github_repo || 'leo27315/vision-master-e290-display';
    if(!document.getElementById('daily_city').matches(':focus')) document.getElementById('daily_city').value = s.city || '';
    if(!document.getElementById('daily_note').matches(':focus')) document.getElementById('daily_note').value = s.note || '';
    if(!document.getElementById('daily_ics').matches(':focus')) document.getElementById('daily_ics').value = s.ics_url || '';
    document.getElementById('night_on').checked = !!s.night_sleep_enabled;
    document.getElementById('night_start').value = s.night_start || '00:00';
    document.getElementById('night_end').value = s.night_end || '07:30';
    document.getElementById('mac_lock_on').checked = !!s.mac_lock_away;
    const mrs = document.getElementById('mesh_return_sec');
    if(mrs && !mrs.matches(':focus')) mrs.value = String(s.mesh_auto_return_sec ?? 0);
    const mh = document.getElementById('mesh_hist');
    if(mh){
      const hist = (s.meshtastic && Array.isArray(s.meshtastic.history)) ? s.meshtastic.history.slice(-5) : [];
      mh.innerHTML = hist.map(m=>`<div style="padding:4px 8px;background:rgba(255,255,255,.04);border-radius:6px"><span style="color:var(--fg)"><b>${(m.sender||'Node').replace(/</g,'&lt;')}</b></span> <span style="opacity:.65">[${(m.channel||'Mesh').replace(/</g,'&lt;')} ${(m.rx_time||'').replace(/</g,'&lt;')}]</span>: ${(m.text||'').replace(/</g,'&lt;')}</div>`).join('');
    }
    if(Array.isArray(s.items)){ todoItems = s.items.slice(); renderTodoUI(); }
    document.querySelectorAll('.tab').forEach(b=>b.classList.toggle('active', b.dataset.m === s.mode));
    const e = s.e290 || {};
    document.getElementById('t_bat').textContent = e.battery_pct != null ? `${e.battery_pct}% (${e.battery_mv||'-'}mV)` : '-';
  } catch(err){}

  try {
    const dr = await fetch('/api/device_info');
    const d = await dr.json();
    const dot = document.getElementById('dot');
    if(d.online){
      dot.className = 'dot on';
      document.getElementById('t_online').textContent = `在线 ${d.ip}`;
      document.getElementById('t_fw').textContent = 'v' + (d.fw || '?');
      document.getElementById('t_bat').textContent = `${d.battery_pct}% (${d.battery_mv}mV)`;
      document.getElementById('t_rssi').textContent = `${d.rssi} dBm`;
      document.getElementById('t_ref').textContent = `${d.refreshes}次 (diff ${d.last_diff_pct ?? '-'}%)`;
    } else {
      dot.className = 'dot off';
      document.getElementById('t_online').textContent = d.ip ? `休眠/离线 (${d.ip})` : '等待设备连接';
    }
  } catch(err){}

  try {
    const br = await fetch('/api/bridge_status');
    const b = await br.json();
    const el = document.getElementById('bridge_badge');
    if(el){
      if(!b.running){
        el.innerHTML = '⚪ 桥接服务未运行（运行 <code>integrations/lora-auto-bridge.py</code>）';
      } else if(b.connected){
        const proto = b.protocol === 'meshcore' ? 'WhisperOS' : 'Meshtastic';
        el.innerHTML = `<span style="color:#4ade80">🟢 已自动连接 ${proto}</span> · <b>${(b.node||'Node').replace(/</g,'&lt;')}</b> (${(b.detail||b.port||'').replace(/</g,'&lt;')})`;
      } else {
        el.innerHTML = '<span style="color:#fbbf24">🟡 常驻热插拔待机中</span> · 插入 RAK / V3 / GAT562 自动识别连接';
      }
    }
  } catch(err){}
}

async function postJson(payload){
  const r = await fetch('/api/push', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)});
  if(r.ok){ showToast('已推送到 E290'); setTimeout(refreshAll, 300); }
}

function quickMode(m){
  if(m === 'github'){ pushGithub(false); return; }
  postJson({mode:m});
}
function pushAgy(){ postJson({mode:'agy', title:agy_title.value, status:agy_status.value, body:agy_body.value}); }
function pushDaily(){ postJson({mode:'daily', city:daily_city.value.trim(), note:daily_note.value.trim(), ics_url:daily_ics.value.trim()}); }
function pushMail(){ postJson({mode:'mail'}); }
async function pushGithub(force){
  const repo = gh_repo.value.trim();
  const r = await fetch('/api/push', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({mode:'github', github_repo:repo, force_github:!!force})});
  if(r.ok){ showToast('GitHub Star 卡片已上屏'); setTimeout(refreshAll, 300); }
}
async function pomoAction(action, minutes){
  const body = {action, label:pomo_label.value};
  if(minutes) body.minutes = minutes;
  const r = await fetch('/api/pomodoro', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)});
  if(r.ok){ showToast('番茄钟已更新'); setTimeout(refreshAll, 250); }
}
async function simBtn(btn){
  await fetch('/frame.bin?btn=' + btn);
  showToast('已模拟按键 ' + btn.toUpperCase());
  setTimeout(refreshAll, 250);
}
function savePower(){
  postJson({
    sleep_seconds: parseInt(sleep_sec.value || '300', 10),
    night_sleep_enabled: night_on.checked,
    night_start: night_start.value,
    night_end: night_end.value
  });
}
async function saveImap(enabled){
  const r = await fetch('/api/mail_config', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({enabled, host:imap_host.value, user:imap_user.value, password:imap_pass.value, port:993})});
  if(r.ok){ showToast(enabled?'IMAP 已保存':'已切回 Apple Mail'); pushMail(); }
}
function presetCamp(){
  postJson({mode:'card', title:'露营应急 CN470', badge:'PRIVATE', lines:['478.875 MHz · 17 dBm', '仅限小队私密应急使用', '无信号区域自动接力']});
}
function presetParking(){
  const phone = prompt('输入挪车电话：', '138-0000-0000');
  if(!phone) return;
  postJson({mode:'card', title:'临时停车 · 请联系挪车', badge:'抱歉打扰', lines:[phone, '马上过来，谢谢理解！']});
}

// Drag & Drop Floyd-Steinberg Dither Preview
function previewDither(file){
  pendingImageFile = file;
  const cv = document.getElementById('dither_cv'), ctx = cv.getContext('2d');
  const im = new Image();
  im.onload = ()=>{
    ctx.fillStyle='#fff'; ctx.fillRect(0,0,296,128);
    const s = Math.max(296/im.width, 128/im.height);
    const w = im.width*s, h = im.height*s;
    ctx.drawImage(im, (296-w)/2, (128-h)/2, w, h);
    const id = ctx.getImageData(0,0,296,128);
    const d = id.data, g = new Float32Array(296*128);
    for(let i=0;i<296*128;i++) g[i]=0.299*d[i*4]+0.587*d[i*4+1]+0.114*d[i*4+2];
    for(let y=0;y<128;y++){
      for(let x=0;x<296;x++){
        const i=y*296+x, old=g[i], nw=old<128?0:255, err=old-nw;
        g[i]=nw;
        if(x+1<296) g[i+1]+=err*7/16;
        if(y+1<128){
          if(x>0) g[i+295]+=err*3/16;
          g[i+296]+=err*5/16;
          if(x+1<296) g[i+297]+=err*1/16;
        }
        d[i*4]=d[i*4+1]=d[i*4+2]=nw; d[i*4+3]=255;
      }
    }
    ctx.putImageData(id,0,0);
  };
  im.src = URL.createObjectURL(file);
}
img_file.onchange = e => { if(e.target.files[0]) previewDither(e.target.files[0]); };
const dz = document.getElementById('dz');
dz.ondragover = e => { e.preventDefault(); dz.style.borderColor='#5ea1ff'; };
dz.ondragleave = () => { dz.style.borderColor='#273042'; };
dz.ondrop = e => { e.preventDefault(); dz.style.borderColor='#273042'; if(e.dataTransfer.files[0]) previewDither(e.dataTransfer.files[0]); };

async function pushImage(){
  const f = pendingImageFile || img_file.files[0];
  if(!f) return alert('请先选择或拖入图片');
  const buf = await f.arrayBuffer();
  const r = await fetch('/api/upload', {method:'POST', body:buf});
  if(r.ok){ showToast('抖动图片已上屏'); setTimeout(refreshAll, 300); }
}

async function sendMesh(){
  const inp = document.getElementById('mesh_tx');
  const text = inp.value.trim();
  if(!text) return;
  const r = await fetch('/api/meshtastic_send', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({text})});
  const j = await r.json();
  if(r.ok && j.ok){ inp.value=''; showToast('已通过 USB 节点发出 LoRa 消息'); setTimeout(refreshAll, 300); }
  else { alert('发送失败: ' + (j.error || r.status)); }
}

async function saveMeshReturn(){
  const sec = parseInt(document.getElementById('mesh_return_sec').value || '0', 10);
  const r = await fetch('/api/push', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({mesh_auto_return_sec: sec})});
  if(r.ok){ showToast(sec > 0 ? `已设为来消息弹窗 ${sec} 秒后自动切回` : '已设为来消息长驻留（不自动切回）'); }
}

async function clearMeshHistory(){
  const r = await fetch('/api/meshtastic_clear', {method:'POST'});
  if(r.ok){ showToast('已清空 LoRa 对话记录'); setTimeout(refreshAll, 250); }
}

async function pushOta(){
  const f = ota_file.files[0];
  if(!f) return alert('请先选择 firmware.bin');
  showToast('正在无线推送 OTA 固件，请勿断电…');
  const buf = await f.arrayBuffer();
  const r = await fetch('/api/ota', {method:'POST', body:buf});
  const j = await r.json();
  if(r.ok && j.ok){ showToast('OTA 成功！E290 正在自动重启…'); setTimeout(refreshAll, 6000); }
  else { alert('OTA 失败: ' + (j.error || r.status)); }
}

async function enterPocketBle(){
  if(!confirm('切换后 E290 将关闭 Wi-Fi 并重启进入低功耗「随身蓝牙模式」，请在 iPhone 蓝牙里配对「E290-Pocket」并打开「共享系统通知」。\\n（随时长按机身 C 键 >1.8 秒可切回桌面 Wi-Fi 模式）')) return;
  const r = await fetch('/api/device_pocket', {method:'POST'});
  const j = await r.json();
  if(r.ok && j.ok){ showToast('E290 已重启进入随身蓝牙模式！去 iPhone 蓝牙配对吧'); }
  else { alert('切换失败: ' + (j.error || r.status)); }
}

async function refreshAlbumAndBle(){
  try {
    const r = await fetch('/api/album');
    const a = await r.json();
    const box = document.getElementById('album_list');
    box.innerHTML = '';
    if(!a.slots || !a.slots.length){
      box.innerHTML = '<div style="font-size:12px;color:var(--muted);padding:6px">机身相册为空（支持最多 16 张；建议把“离开铭牌”存在 #0 号槽）</div>';
    } else {
      a.slots.forEach(s=>{
        const row = document.createElement('div');
        row.className = 'todo-row';
        const activeTag = (a.active === s.idx && a.pinned) ? ' <b>[显示中]</b>' : '';
        row.innerHTML = `<span><b>#${s.idx}</b> ${s.title.replace(/</g,'&lt;')}${activeTag}</span>` +
                        `<button class="sec" style="margin:0 0 0 auto;padding:3px 9px;font-size:12px" onclick="showAlbum(${s.idx})">上屏</button>` +
                        `<button class="del" onclick="delAlbum(${s.idx})">✕</button>`;
        box.appendChild(row);
      });
    }
  } catch(e){}
  try {
    const r = await fetch('/api/ble/config');
    const b = await r.json();
    if(typeof b.enabled === 'boolean'){
      document.getElementById('ble_on').checked = b.enabled;
      if(!document.getElementById('ble_target').matches(':focus')) document.getElementById('ble_target').value = b.target || '';
      if(!document.getElementById('ble_rssi').matches(':focus')) document.getElementById('ble_rssi').value = b.rssi ?? -82;
      if(!document.getElementById('ble_slot').matches(':focus')) document.getElementById('ble_slot').value = b.away_slot ?? 0;
    }
  } catch(e){}
  try {
    const r = await fetch('/api/pocket/config');
    const pk = await r.json();
    if(typeof pk.privacy_min === 'number'){
      if(!document.getElementById('pkt_priv_min').matches(':focus')) document.getElementById('pkt_priv_min').value = pk.privacy_min;
      document.getElementById('pkt_ai_only').checked = !!pk.ai_only;
    }
  } catch(e){}
  try {
    const r = await fetch('/api/lora_rx/config');
    const lr = await r.json();
    const st = document.getElementById('lora_rx_status');
    if(typeof lr.enabled === 'boolean'){
      document.getElementById('mc_rx_on').checked = lr.enabled;
      if(!document.getElementById('mc_rx_freq').matches(':focus')) document.getElementById('mc_rx_freq').value = lr.freq ?? 495.2;
      if(!document.getElementById('mc_rx_bw').matches(':focus')) document.getElementById('mc_rx_bw').value = lr.bw ?? 125.0;
      if(!document.getElementById('mc_rx_sf').matches(':focus')) document.getElementById('mc_rx_sf').value = lr.sf ?? 9;
      if(!document.getElementById('mc_rx_cr').matches(':focus')) document.getElementById('mc_rx_cr').value = lr.cr ?? 5;
      if(!document.getElementById('mc_rx_ch').matches(':focus')) document.getElementById('mc_rx_ch').value = lr.custom_channel || '';
      st.textContent = (lr.active ? `🟢 SX1262 监听中 · ${lr.freq} MHz · BW${lr.bw} · SF${lr.sf} · 收包:${lr.rx_pkts} (消息:${lr.rx_msgs} 广播:${lr.rx_advs}) · SNR:${lr.last_snr} dB`
                                  : `⚪ 未启用/休眠 (rc=${lr.init_code ?? 0}) · 支持 Public + 可选私密/#频道`);
    } else if(st){
      st.textContent = '需要升级 E290 到 v3.1.0+';
    }
  } catch(e){}
}

async function savePocketCfg(){
  const payload = {
    privacy_min: parseInt(document.getElementById('pkt_priv_min').value || '10', 10),
    ai_only: document.getElementById('pkt_ai_only').checked,
  };
  const r = await fetch('/api/pocket/config', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)});
  if(r.ok){ showToast('随身模式隐私遮罩配置已保存'); refreshAlbumAndBle(); }
  else { alert('保存失败，请确认 E290 在线且为 v3.1.0+'); }
}

async function saveLoraRx(){
  const payload = {
    enabled: document.getElementById('mc_rx_on').checked,
    freq: parseFloat(document.getElementById('mc_rx_freq').value || '495.2'),
    bw: parseFloat(document.getElementById('mc_rx_bw').value || '125.0'),
    sf: parseInt(document.getElementById('mc_rx_sf').value || '9', 10),
    cr: parseInt(document.getElementById('mc_rx_cr').value || '5', 10),
    custom_channel: document.getElementById('mc_rx_ch').value.trim(),
    custom_psk: document.getElementById('mc_rx_psk').value.trim(),
  };
  const r = await fetch('/api/lora_rx/config', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)});
  const j = await r.json().catch(()=>({}));
  if(r.ok && j.ok){ showToast('SX1262 MeshCore 监听配置已生效！'); refreshAlbumAndBle(); }
  else { alert('保存失败: ' + (j.error || ('init_code=' + j.init_code))); }
}

async function saveToAlbum(){
  const title = document.getElementById('album_title').value.trim() || '离线图';
  const slotVal = document.getElementById('album_slot').value.trim();
  const payload = {title};
  if(slotVal !== '') payload.idx = parseInt(slotVal, 10);
  const r = await fetch('/api/album/save', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)});
  const j = await r.json();
  if(r.ok && j.ok){ showToast(`已存入机身相册 #${j.idx}（共 ${j.count} 张）`); document.getElementById('album_title').value=''; refreshAlbumAndBle(); }
  else { alert('保存失败: ' + (j.error || r.status)); }
}
async function showAlbum(idx){
  const r = await fetch('/api/album/show', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({idx})});
  if(r.ok){ showToast(`已切换到离线相册 #${idx}`); setTimeout(refreshAlbumAndBle, 400); }
}
async function delAlbum(idx){
  const r = await fetch('/api/album/delete', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({idx})});
  if(r.ok){ showToast(`已删除槽位 #${idx}`); refreshAlbumAndBle(); }
}
async function scanBle(){
  showToast('正在让 E290 扫描附近蓝牙（约 3 秒）…');
  const r = await fetch('/api/ble/scan');
  const j = await r.json();
  const sel = document.getElementById('ble_found');
  sel.innerHTML = '<option value="">选择扫描到的设备…</option>';
  (j.devices || []).sort((a,b)=>b.rssi-a.rssi).forEach(d=>{
    const opt = document.createElement('option');
    opt.value = d.name || d.mac;
    opt.textContent = `${d.name || '(未命名)'} · ${d.mac} (${d.rssi} dBm)`;
    sel.appendChild(opt);
  });
  showToast(`扫描完成，发现 ${(j.devices||[]).length} 个设备`);
}
async function saveMacLock(){
  const enabled = document.getElementById('mac_lock_on').checked;
  const slot = parseInt(document.getElementById('ble_slot').value || '0', 10);
  await postJson({mac_lock_away: enabled, mac_away_slot: slot});
  showToast(enabled ? '已开启 Mac 锁屏自动切离开铭牌' : '已关闭 Mac 锁屏联动');
}

async function saveBle(){
  const payload = {
    enabled: document.getElementById('ble_on').checked,
    target: document.getElementById('ble_target').value.trim(),
    rssi: parseInt(document.getElementById('ble_rssi').value || '-82', 10),
    away_slot: parseInt(document.getElementById('ble_slot').value || '0', 10),
  };
  const r = await fetch('/api/ble/config', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)});
  if(r.ok){ showToast('BLE 接近感应配置已写入 E290'); refreshAll(); }
  else { alert('写入失败，请确认 E290 在线且为 v2.2.0+'); }
}

refreshAll();
refreshAlbumAndBle();
setInterval(()=>{ refreshAll(); refreshAlbumAndBle(); }, 12000);
</script>
</body>
</html>
"""


class E290Handler(BaseHTTPRequestHandler):
    _QUIET_POLL_PREFIXES = (
        "/api/status", "/preview.png", "/api/album", "/api/device_info",
        "/api/bridge_status", "/api/ble/config", "/api/lora_rx/config", "/api/pocket/config",
    )

    def log_message(self, fmt: str, *args: Any) -> None:
        msg = fmt % args
        # Suppress repetitive 200-OK dashboard polling lines so server.err.log stays compact
        if " 200 " in msg and any(p in msg for p in self._QUIET_POLL_PREFIXES):
            return
        ts = datetime.now().strftime("%H:%M:%S")
        sys.stderr.write(f"[{ts}] {self.address_string()} {msg}\n")

    def _send(self, code: int, body: bytes, ctype: str, extra_headers: dict[str, str] | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/":
            import subprocess
            try:
                mdns = subprocess.check_output(["scutil", "--get", "LocalHostName"], text=True, timeout=2).strip() + ".local"
            except Exception:
                mdns = get_lan_ip()
            html = (
                HTML_UI.replace("__LAN_IP__", get_lan_ip())
                .replace("__MDNS_HOST__", mdns)
                .encode("utf-8")
            )
            self._send(200, html, "text/html; charset=utf-8")
            return

        if path == "/api/bridge_status":
            bridge_url = os.environ.get("E290_MESH_BRIDGE_URL", "http://127.0.0.1:8791").rstrip("/")
            try:
                with urllib.request.urlopen(f"{bridge_url}/health", timeout=0.8) as resp:
                    info = json.loads(resp.read().decode("utf-8"))
                info["running"] = True
                self._send(200, json.dumps(info, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            except Exception:
                self._send(200, json.dumps({"running": False, "connected": False, "protocol": "none"}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return

        if path == "/api/device_info":
            ip = STATE.get("e290", {}).get("ip")
            if not ip:
                self._send(200, json.dumps({"online": False, "ip": None}).encode(), "application/json")
                return
            try:
                with urllib.request.urlopen(f"http://{ip}/api/info", timeout=1.5) as resp:
                    info = json.loads(resp.read().decode("utf-8"))
                info["online"] = True
                self._send(200, json.dumps(info).encode(), "application/json")
            except Exception:
                self._send(200, json.dumps({"online": False, "ip": ip}).encode(), "application/json")
            return

        if path in ("/api/album", "/api/ble/config", "/api/ble/scan", "/api/lora_rx/config", "/api/pocket/config"):
            ip = STATE.get("e290", {}).get("ip")
            if not ip:
                self._send(200, json.dumps({"ok": False, "error": "E290 IP unknown", "slots": [], "devices": []}).encode(), "application/json")
                return
            timeout = 8.0 if path == "/api/ble/scan" else 2.5
            try:
                with urllib.request.urlopen(f"http://{ip}{path}", timeout=timeout) as resp:
                    data = resp.read()
                self._send(200, data, "application/json; charset=utf-8")
            except Exception as exc:
                self._send(502, json.dumps({"ok": False, "error": str(exc), "slots": [], "devices": []}).encode(), "application/json")
            return

        if path == "/api/siri":
            txt = qs.get("text", [""])[0].strip()
            title = qs.get("title", ["SIRI 便签"])[0].strip() or "SIRI 便签"
            status = qs.get("status", ["VOICE"])[0].strip() or "VOICE"
            if not txt:
                self._send(400, json.dumps({"ok": False, "error": "missing text"}, ensure_ascii=False).encode(), "application/json; charset=utf-8")
                return
            with LOCK:
                STATE["mode"] = "agy"
                STATE["title"] = title
                STATE["status"] = status
                STATE["body"] = txt.replace("\\n", "\n")
                frame, fhash = render_current_state()
            threading.Thread(target=_notify_e290_live_push, args=(frame, fhash), daemon=True).start()
            self._send(200, json.dumps({"ok": True, "frame_hash": fhash, "text": txt}, ensure_ascii=False).encode(), "application/json; charset=utf-8")
            return

        if path == "/preview.png":
            with LOCK:
                if STATE.get("mode") == "pomodoro" and STATE["pomodoro"].get("state") == "running":
                    render_current_state()
                elif not LATEST_PNG.exists():
                    render_current_state()
                data = LATEST_PNG.read_bytes()
            self._send(200, data, "image/png")
            return

        if path == "/api/status":
            with LOCK:
                _sync_pomodoro_clock()
                payload = json.dumps(STATE, ensure_ascii=False).encode("utf-8")
            self._send(200, payload, "application/json; charset=utf-8")
            return

        if path == "/frame.bin":
            sys.stderr.write(f"[{datetime.now().strftime('%H:%M:%S')}] INCOMING {self.client_address[0]} {self.path}\n")
            sys.stderr.flush()
            with LOCK:
                e = STATE["e290"]
                e["last_seen"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                if self.client_address[0] != "127.0.0.1":
                    e["ip"] = self.client_address[0]
                if "bat" in qs:
                    try:
                        e["battery_pct"] = int(qs["bat"][0])
                    except ValueError:
                        pass
                if "mv" in qs:
                    try:
                        e["battery_mv"] = int(qs["mv"][0])
                    except ValueError:
                        pass

                btn = qs.get("btn", [""])[0].lower()
                force_rerender = False
                if btn == "c":
                    if STATE.get("mode") == "mail" and int(STATE.get("mail_index", -1)) >= 0:
                        STATE["mail_index"] = -1
                    else:
                        cycle = ["agy", "daily", "mail", "todo", "github", "pomodoro"]
                        cur = STATE.get("mode", "agy")
                        nxt = cycle[(cycle.index(cur) + 1) % len(cycle)] if cur in cycle else "agy"
                        STATE["mode"] = nxt
                        STATE["mail_page"] = 0
                        STATE["mail_index"] = -1
                    force_rerender = True
                elif btn == "p":
                    cur_mode = STATE.get("mode", "agy")
                    if cur_mode == "mail":
                        mail_data = apple_calendar.fetch_unread_emails(max_items=12)
                        all_msgs = mail_data.get("messages", [])
                        total_pages = max(1, (len(all_msgs) + 3) // 4)
                        page = int(STATE.get("mail_page", 0)) % total_pages
                        idx = int(STATE.get("mail_index", -1))
                        if not all_msgs:
                            pass
                        elif idx < 0:
                            STATE["mail_index"] = page * 4
                        else:
                            nxt_idx = idx + 1
                            if nxt_idx >= len(all_msgs):
                                STATE["mail_page"] = 0
                                STATE["mail_index"] = -1
                            elif nxt_idx % 4 == 0:
                                STATE["mail_page"] = (page + 1) % total_pages
                                STATE["mail_index"] = -1
                            else:
                                STATE["mail_index"] = nxt_idx
                    elif cur_mode == "pomodoro":
                        _apply_pomodoro_action("toggle")
                    elif cur_mode == "github":
                        threading.Thread(target=fetch_github_stats, args=(STATE.get("github_repo", ""), 0, True), daemon=True).start()
                    else:
                        apple_calendar._cal_cache["ts"] = 0.0
                        apple_calendar._mail_cache["ts"] = 0.0
                    force_rerender = True

                dynamic_modes = ("daily", "mail", "github", "pomodoro")
                if force_rerender or STATE.get("mode") in dynamic_modes or not LATEST_BIN.exists():
                    frame, fhash = render_current_state()
                else:
                    frame = LATEST_BIN.read_bytes()
                    fhash = STATE.get("frame_hash") or renderer.frame_hash(frame)
                    save_state()

                client_hash = qs.get("hash", [""])[0]
                sleep_sec = int(STATE.get("sleep_seconds", 300))
                if STATE.get("mode") == "pomodoro" and STATE["pomodoro"].get("state") == "running":
                    sleep_sec = 30
                refresh_mode = STATE.get("refresh_mode", "auto")
                if btn == "c" or (btn == "p" and STATE.get("mode") != "pomodoro") or STATE.get("mode") == "image":
                    refresh_mode = "full"
                force_sleep = 0 if btn else _compute_night_force_sleep()

            headers = {
                "X-Frame-Hash": fhash,
                "X-Sleep-Seconds": str(sleep_sec),
                "X-Refresh-Mode": refresh_mode,
                "X-Force-Sleep": str(force_sleep),
            }
            if client_hash and client_hash == fhash:
                self._send(304, b"", "application/octet-stream", headers)
                return
            self._send(200, frame, "application/octet-stream", headers)
            return

        self._send(404, b"Not Found", "text/plain")

    def do_POST(self) -> None:
        global MESH_RETURN_MODE, MESH_RETURN_DEADLINE
        parsed = urllib.parse.urlparse(self.path)
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length > 0 else b""

        if parsed.path == "/api/push":
            try:
                body = json.loads(raw.decode("utf-8"))
            except Exception as exc:
                self._send(400, json.dumps({"error": str(exc)}).encode(), "application/json")
                return

            force_gh = bool(body.get("force_github"))
            if body.get("mode") == "github" or "github_repo" in body:
                target_repo = str(body.get("github_repo") or STATE.get("github_repo", ""))
                fetch_github_stats(target_repo, ttl_seconds=300, force=force_gh)

            with LOCK:
                prev_mode = STATE.get("mode")
                allowed = (
                    "mode", "title", "status", "body", "footer", "items", "lines", "badge",
                    "city", "note", "ics_url", "mail_page", "mail_index", "sleep_seconds", "refresh_mode",
                    "rotate_180", "github_repo", "night_sleep_enabled", "night_start", "night_end",
                    "mac_lock_away", "mac_away_slot", "mesh_auto_return_sec",
                )
                for key in allowed:
                    if key in body:
                        STATE[key] = body[key]
                if "mode" in body or int(STATE.get("mesh_auto_return_sec", 0)) <= 0:
                    MESH_RETURN_DEADLINE = 0.0
                if body.get("mode") == "daily":
                    apple_calendar.fetch_apple_calendar(ttl_seconds=60, ics_url_override=str(STATE.get("ics_url", "")))
                if body.get("mode") == "mail" and "mail_index" not in body:
                    STATE["mail_index"] = -1
                    STATE["mail_page"] = 0
                img_bytes = base64.b64decode(body["image_base64"]) if "image_base64" in body else None
                frame, fhash = render_current_state(image_bytes=img_bytes)
                mode_changed = STATE.get("mode") != prev_mode

            threading.Thread(target=_notify_e290_live_push, args=(frame, fhash, mode_changed), daemon=True).start()
            self._send(200, json.dumps({"ok": True, "frame_hash": fhash}).encode(), "application/json")
            return

        if parsed.path == "/api/pomodoro":
            try:
                body = json.loads(raw.decode("utf-8")) if raw else {}
                with LOCK:
                    prev_mode = STATE.get("mode")
                    STATE["mode"] = "pomodoro"
                    p = _apply_pomodoro_action(
                        action=str(body.get("action", "toggle")),
                        minutes=body.get("minutes"),
                        label=body.get("label"),
                    )
                    frame, fhash = render_current_state()
                    mode_changed = prev_mode != "pomodoro"
                threading.Thread(target=_notify_e290_live_push, args=(frame, fhash, mode_changed), daemon=True).start()
                self._send(200, json.dumps({"ok": True, "pomodoro": p, "frame_hash": fhash}, ensure_ascii=False).encode(), "application/json")
            except Exception as exc:
                self._send(400, json.dumps({"ok": False, "error": str(exc)}).encode(), "application/json")
            return

        if parsed.path == "/api/meshtastic":
            try:
                body = json.loads(raw.decode("utf-8")) if raw else {}
                with LOCK:
                    prev_mode = STATE.get("mode")
                    if prev_mode and prev_mode != "meshtastic":
                        MESH_RETURN_MODE = prev_mode
                    STATE["mode"] = "meshtastic"
                    entry = {
                        "sender": str(body.get("sender") or "Unknown"),
                        "channel": str(body.get("channel") or "Mesh"),
                        "text": str(body.get("text") or ""),
                        "snr": str(body.get("snr") or ""),
                        "rx_time": str(body.get("rx_time") or datetime.now().strftime("%H:%M")),
                    }
                    old_hist = STATE.get("meshtastic", {}).get("history")
                    hist = list(old_hist) if isinstance(old_hist, list) else []
                    # Seed previous single message into history on first upgrade if non-placeholder
                    if not hist and STATE.get("meshtastic", {}).get("sender") not in (None, "", "Waiting..."):
                        prev_m = STATE["meshtastic"]
                        if prev_m.get("text"):
                            hist.append({k: prev_m.get(k, "") for k in ("sender", "channel", "text", "snr", "rx_time")})
                    if entry["text"]:
                        hist.append(entry)
                    hist = hist[-10:]
                    STATE["meshtastic"] = {**entry, "history": hist}
                    ret_sec = int(STATE.get("mesh_auto_return_sec", 0))
                    if ret_sec > 0 and MESH_RETURN_MODE:
                        MESH_RETURN_DEADLINE = time.time() + ret_sec
                    else:
                        MESH_RETURN_DEADLINE = 0.0
                    frame, fhash = render_current_state()
                    mode_changed = prev_mode != "meshtastic"
                threading.Thread(target=_notify_e290_live_push, args=(frame, fhash, mode_changed), daemon=True).start()
                self._send(200, json.dumps({"ok": True, "frame_hash": fhash}, ensure_ascii=False).encode(), "application/json")
            except Exception as exc:
                self._send(400, json.dumps({"ok": False, "error": str(exc)}).encode(), "application/json")
            return

        if parsed.path == "/api/meshtastic_clear":
            with LOCK:
                STATE["meshtastic"] = {
                    "sender": "Waiting...",
                    "channel": "Private",
                    "text": "对话记录已清空，等待新消息上屏。",
                    "snr": "",
                    "rx_time": datetime.now().strftime("%H:%M"),
                    "history": [],
                }
                frame, fhash = render_current_state()
            if STATE.get("mode") == "meshtastic":
                threading.Thread(target=_notify_e290_live_push, args=(frame, fhash, True), daemon=True).start()
            self._send(200, json.dumps({"ok": True, "frame_hash": fhash}).encode(), "application/json")
            return

        if parsed.path == "/api/meshtastic_send":
            try:
                body = json.loads(raw.decode("utf-8")) if raw else {}
                text = str(body.get("text") or "").strip()
                ch_idx = int(body.get("channelIndex", 0))
                if not text:
                    self._send(400, json.dumps({"ok": False, "error": "empty text"}).encode(), "application/json")
                    return
                bridge_url = os.environ.get("E290_MESH_BRIDGE_URL", "http://127.0.0.1:8791").rstrip("/")
                req = urllib.request.Request(
                    f"{bridge_url}/send",
                    data=json.dumps({"text": text, "channelIndex": ch_idx}, ensure_ascii=False).encode("utf-8"),
                    method="POST",
                    headers={"Content-Type": "application/json"},
                )
                with urllib.request.urlopen(req, timeout=5) as resp:
                    res = resp.read()
                self._send(200, res, "application/json; charset=utf-8")
            except urllib.error.HTTPError as exc:
                err_body = exc.read()
                try:
                    j = json.loads(err_body.decode("utf-8"))
                    msg = j.get("error") or str(exc)
                except Exception:
                    msg = str(exc)
                self._send(exc.code, json.dumps({"ok": False, "error": msg}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            except Exception as exc:
                self._send(502, json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return

        if parsed.path == "/api/device_pocket":
            ip = STATE.get("e290", {}).get("ip")
            if not ip:
                self._send(400, json.dumps({"ok": False, "error": "E290 IP unknown"}).encode(), "application/json")
                return
            try:
                req = urllib.request.Request(f"http://{ip}/api/mode?pocket=1", data=b"", method="POST")
                with urllib.request.urlopen(req, timeout=4) as resp:
                    res = resp.read()
                self._send(200, res, "application/json")
            except Exception as exc:
                self._send(502, json.dumps({"ok": False, "error": str(exc)}).encode(), "application/json")
            return

        if parsed.path == "/api/album/save":
            ip = STATE.get("e290", {}).get("ip")
            if not ip:
                self._send(400, json.dumps({"ok": False, "error": "E290 IP unknown"}).encode(), "application/json")
                return
            try:
                body = json.loads(raw.decode("utf-8")) if raw else {}
                title = str(body.get("title") or STATE.get("title") or "Offline").strip()
                with LOCK:
                    frame = LATEST_BIN.read_bytes() if LATEST_BIN.exists() else render_current_state()[0]
                qs_dict = {"title": title}
                if "idx" in body and body["idx"] is not None:
                    qs_dict["idx"] = str(int(body["idx"]))
                qstr = urllib.parse.urlencode(qs_dict)
                req = urllib.request.Request(
                    f"http://{ip}/api/album/save?{qstr}",
                    data=base64.b64encode(frame),
                    method="POST",
                    headers={"Content-Type": "text/plain"},
                )
                with urllib.request.urlopen(req, timeout=5) as resp:
                    res = resp.read()
                self._send(200, res, "application/json; charset=utf-8")
            except urllib.error.HTTPError as exc:
                err_body = exc.read()
                try:
                    j = json.loads(err_body.decode("utf-8"))
                    msg = j.get("error") or str(exc)
                except Exception:
                    msg = str(exc)
                self._send(exc.code, json.dumps({"ok": False, "error": msg}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            except Exception as exc:
                self._send(502, json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return

        if parsed.path in ("/api/album/show", "/api/album/delete"):
            ip = STATE.get("e290", {}).get("ip")
            if not ip:
                self._send(400, json.dumps({"ok": False, "error": "E290 IP unknown"}).encode(), "application/json")
                return
            try:
                body = json.loads(raw.decode("utf-8")) if raw else {}
                qstr = urllib.parse.urlencode({"idx": str(int(body.get("idx", -1)))})
                req = urllib.request.Request(f"http://{ip}{parsed.path}?{qstr}", data=b"", method="POST")
                with urllib.request.urlopen(req, timeout=4) as resp:
                    res = resp.read()
                self._send(200, res, "application/json")
            except Exception as exc:
                self._send(502, json.dumps({"ok": False, "error": str(exc)}).encode(), "application/json")
            return

        if parsed.path in ("/api/lora_rx/config", "/api/pocket/config"):
            ip = STATE.get("e290", {}).get("ip")
            if not ip:
                self._send(400, json.dumps({"ok": False, "error": "E290 IP unknown"}).encode(), "application/json")
                return
            try:
                body = json.loads(raw.decode("utf-8")) if raw else {}
                fields = {}
                for k, v in body.items():
                    if isinstance(v, bool):
                        fields[k] = "1" if v else "0"
                    elif v is not None:
                        fields[k] = str(v)
                form = urllib.parse.urlencode(fields).encode("utf-8")
                req = urllib.request.Request(
                    f"http://{ip}{parsed.path}",
                    data=form,
                    method="POST",
                    headers={"Content-Type": "application/x-www-form-urlencoded"},
                )
                with urllib.request.urlopen(req, timeout=5) as resp:
                    res = resp.read()
                self._send(200, res, "application/json")
            except Exception as exc:
                self._send(502, json.dumps({"ok": False, "error": str(exc)}).encode(), "application/json")
            return

        if parsed.path == "/api/ble/config":
            ip = STATE.get("e290", {}).get("ip")
            if not ip:
                self._send(400, json.dumps({"ok": False, "error": "E290 IP unknown"}).encode(), "application/json")
                return
            try:
                body = json.loads(raw.decode("utf-8")) if raw else {}
                form = urllib.parse.urlencode({
                    "enabled": "1" if body.get("enabled") else "0",
                    "target": str(body.get("target") or ""),
                    "rssi": str(int(body.get("rssi", -82))),
                    "away_slot": str(int(body.get("away_slot", 0))),
                }).encode("utf-8")
                req = urllib.request.Request(
                    f"http://{ip}/api/ble/config",
                    data=form,
                    method="POST",
                    headers={"Content-Type": "application/x-www-form-urlencoded"},
                )
                with urllib.request.urlopen(req, timeout=4) as resp:
                    res = resp.read()
                self._send(200, res, "application/json")
            except Exception as exc:
                self._send(502, json.dumps({"ok": False, "error": str(exc)}).encode(), "application/json")
            return

        if parsed.path == "/api/ota":
            ip = STATE.get("e290", {}).get("ip")
            if not ip:
                self._send(400, json.dumps({"ok": False, "error": "E290 IP unknown"}).encode(), "application/json")
                return
            if not raw or len(raw) < 10000:
                self._send(400, json.dumps({"ok": False, "error": "Invalid firmware.bin"}).encode(), "application/json")
                return
            try:
                boundary = "----E290OTABoundary987654321"
                mp = (
                    f"--{boundary}\r\n"
                    f'Content-Disposition: form-data; name="firmware"; filename="firmware.bin"\r\n'
                    f"Content-Type: application/octet-stream\r\n\r\n"
                ).encode("utf-8") + raw + f"\r\n--{boundary}--\r\n".encode("utf-8")
                req = urllib.request.Request(
                    f"http://{ip}/update",
                    data=mp,
                    method="POST",
                    headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
                )
                with urllib.request.urlopen(req, timeout=45) as resp:
                    resp_txt = resp.read().decode("utf-8", errors="replace")
                self._send(200, json.dumps({"ok": True, "response": resp_txt}).encode(), "application/json")
            except Exception as exc:
                self._send(502, json.dumps({"ok": False, "error": str(exc)}).encode(), "application/json")
            return

        if parsed.path == "/api/siri":
            txt = ""
            title = "SIRI 便签"
            status = "VOICE"
            raw_str = raw.decode("utf-8", errors="replace").strip()
            if raw_str.startswith("{"):
                try:
                    j = json.loads(raw_str)
                    txt = str(j.get("text") or j.get("body") or "").strip()
                    title = str(j.get("title") or title)
                    status = str(j.get("status") or status)
                except Exception:
                    txt = raw_str
            else:
                txt = raw_str
            if not txt:
                self._send(400, json.dumps({"ok": False, "error": "empty text"}).encode(), "application/json")
                return
            with LOCK:
                STATE["mode"] = "agy"
                STATE["title"] = title
                STATE["status"] = status
                STATE["body"] = txt.replace("\\n", "\n")
                frame, fhash = render_current_state()
            threading.Thread(target=_notify_e290_live_push, args=(frame, fhash), daemon=True).start()
            self._send(200, json.dumps({"ok": True, "frame_hash": fhash, "text": txt}, ensure_ascii=False).encode(), "application/json; charset=utf-8")
            return

        if parsed.path == "/api/mail_config":
            try:
                cfg = json.loads(raw.decode("utf-8"))
                apple_calendar.MAIL_CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
                apple_calendar._mail_cache["ts"] = 0.0
                self._send(200, json.dumps({"ok": True}).encode(), "application/json")
            except Exception as exc:
                self._send(400, json.dumps({"error": str(exc)}).encode(), "application/json")
            return

        if parsed.path == "/api/hook":
            try:
                payload = json.loads(raw.decode("utf-8")) if raw else {}
                hook_event = str(payload.get("hook_event_name") or payload.get("event") or "").strip()
                title = str(payload.get("title") or "").strip()
                status = str(payload.get("status") or "").strip()
                body = str(payload.get("body") or payload.get("message") or "").strip()
                footer = str(payload.get("footer") or "").strip()

                if not title:
                    title = "CLAUDE CODE" if hook_event else "AI AGENT"
                if not status:
                    low = hook_event.lower()
                    if "error" in low or "fail" in low:
                        status = "ALERT"
                    elif "notif" in low or "wait" in low or "perm" in low:
                        status = "REMIND"
                    else:
                        status = "DONE"
                if not body:
                    cwd = str(payload.get("cwd") or "")
                    proj = Path(cwd).name if cwd else ""
                    if hook_event == "Stop":
                        body = f"Task completed{(' in ' + proj) if proj else ''}!\nReady for your review."
                    elif hook_event:
                        body = f"Event: {hook_event}{(' · ' + proj) if proj else ''}"
                    else:
                        body = "Notification received."

                with LOCK:
                    STATE["mode"] = "agy"
                    STATE["title"] = title
                    STATE["status"] = status
                    STATE["body"] = body
                    STATE["footer"] = footer or datetime.now().strftime("%H:%M")
                    frame, fhash = render_current_state()
                threading.Thread(target=_notify_e290_live_push, args=(frame, fhash), daemon=True).start()
                self._send(200, json.dumps({"ok": True, "frame_hash": fhash}, ensure_ascii=False).encode(), "application/json")
            except Exception as exc:
                self._send(400, json.dumps({"ok": False, "error": str(exc)}).encode(), "application/json")
            return

        if parsed.path == "/api/upload":
            with LOCK:
                STATE["mode"] = "image"
                frame, fhash = render_current_state(image_bytes=raw)
            threading.Thread(target=_notify_e290_live_push, args=(frame, fhash, True), daemon=True).start()
            self._send(200, json.dumps({"ok": True, "frame_hash": fhash}).encode(), "application/json")
            return

        self._send(404, b"Not Found", "text/plain")


def _background_cache_warmer() -> None:
    """Keep Calendar, Weather, Mail & GitHub caches warm so E290 responds in <30ms."""
    while True:
        try:
            apple_calendar.fetch_weather(STATE.get("city", ""), ttl_seconds=900)
        except Exception:
            pass
        try:
            apple_calendar.fetch_apple_calendar(ttl_seconds=300, ics_url_override=str(STATE.get("ics_url", "")))
        except Exception:
            pass
        try:
            apple_calendar.fetch_unread_emails(max_items=12, ttl_seconds=180)
        except Exception:
            pass
        try:
            repo = STATE.get("github_repo", "")
            if repo:
                fetch_github_stats(repo, ttl_seconds=300)
        except Exception:
            pass
        time.sleep(120)


def _mac_lock_watcher() -> None:
    """On macOS, detect screen lock/unlock every 3s and auto-switch E290 Away badge."""
    if sys.platform != "darwin":
        return
    import plistlib
    import subprocess
    last_locked: bool | None = None
    while True:
        time.sleep(3)
        if not STATE.get("mac_lock_away", False):
            last_locked = None
            continue
        try:
            out = subprocess.check_output(["ioreg", "-n", "Root", "-d1", "-a"], timeout=2)
            info = plistlib.loads(out)
            users = info.get("IOConsoleUsers") or []
            locked = bool(users[0].get("CGSSessionScreenIsLocked", False)) if users else False
        except Exception:
            continue
        if last_locked is None:
            last_locked = locked
            continue
        if locked != last_locked:
            last_locked = locked
            ip = STATE.get("e290", {}).get("ip")
            if not ip:
                continue
            if locked:
                slot = int(STATE.get("mac_away_slot", 0))
                try:
                    req = urllib.request.Request(f"http://{ip}/api/album/show?idx={slot}", data=b"", method="POST")
                    with urllib.request.urlopen(req, timeout=3):
                        pass
                except Exception:
                    pass
            else:
                with LOCK:
                    frame, fhash = render_current_state()
                _notify_e290_live_push(frame, fhash, force_full=True)


def _mesh_auto_return_watcher() -> None:
    """Restore previous E290 screen mode after a timed LoRa pop-up expires."""
    global MESH_RETURN_DEADLINE
    while True:
        time.sleep(2)
        if MESH_RETURN_DEADLINE <= 0 or time.time() < MESH_RETURN_DEADLINE:
            continue
        frame = None
        fhash = ""
        with LOCK:
            if MESH_RETURN_DEADLINE > 0 and time.time() >= MESH_RETURN_DEADLINE:
                MESH_RETURN_DEADLINE = 0.0
                if STATE.get("mode") == "meshtastic" and MESH_RETURN_MODE:
                    STATE["mode"] = MESH_RETURN_MODE
                    frame, fhash = render_current_state()
        if frame is not None:
            _notify_e290_live_push(frame, fhash, force_full=True)


def main() -> None:
    port = int(os.environ.get("E290_PORT", "8790"))
    threading.Thread(target=_background_cache_warmer, daemon=True).start()
    threading.Thread(target=_mac_lock_watcher, daemon=True).start()
    threading.Thread(target=_mesh_auto_return_watcher, daemon=True).start()
    with LOCK:
        if not LATEST_BIN.exists():
            render_current_state()
    srv = ThreadingHTTPServer(("0.0.0.0", port), E290Handler)
    lan_ip = get_lan_ip()
    print(f"E290 Display Server listening on http://{lan_ip}:{port} (local: http://localhost:{port})", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
