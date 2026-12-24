#!/usr/bin/env python3
"""
Antigravity E290 Wireless Display Server.

Listens on 0.0.0.0:8790 so Heltec Vision Master E290 can poll /frame.bin over Wi-Fi,
and provides a local Web UI (http://localhost:8790) + JSON API for Antigravity CLI/Skill.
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
from datetime import datetime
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

DEFAULT_STATE: dict[str, Any] = {
    "mode": "agy",
    "title": "ANTIGRAVITY",
    "status": "ONLINE",
    "body": "E290 无线墨水屏已连接！\n在 Antigravity 对话里说一句即可推上屏。",
    "footer": "",
    "items": [],
    "lines": [],
    "badge": "",
    "city": "",
    "note": "",
    "mail_page": 0,
    "mail_index": -1,
    "sleep_seconds": 300,
    "refresh_mode": "auto",
    "rotate_180": True,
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
            merged = dict(DEFAULT_STATE)
            merged.update(saved)
            merged["e290"] = {**DEFAULT_STATE["e290"], **saved.get("e290", {})}
            return merged
        except Exception:
            pass
    return json.loads(json.dumps(DEFAULT_STATE))


STATE: dict[str, Any] = load_state()


def save_state() -> None:
    STATE_FILE.write_text(json.dumps(STATE, ensure_ascii=False, indent=2), encoding="utf-8")


def render_current_state(image_bytes: bytes | None = None) -> tuple[bytes, str]:
    mode = STATE.get("mode", "agy")
    bat = STATE.get("e290", {}).get("battery_pct")

    if mode == "image" and image_bytes is not None:
        mono = renderer.render_image_file(image_bytes)
    elif mode == "image" and LATEST_PNG.exists():
        mono = renderer.render_image_file(str(LATEST_PNG))
    elif mode == "daily":
        # Non-blocking: read cached Calendar & Weather so E290 responds in <30ms
        events = list(apple_calendar._cal_cache.get("events", []))
        weather = apple_calendar._weather_cache.get("data")
        mono = renderer.render_daily(events=events, weather=weather, battery_pct=bat, note=STATE.get("note", ""))
    elif mode == "mail":
        # Non-blocking: read cached unread mail (background warmer refreshes every 2 min)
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
    elif mode == "card":
        mono = renderer.render_card(
            title=STATE.get("title", "信息卡"),
            lines=STATE.get("lines", []),
            badge=STATE.get("badge", ""),
        )
    else:
        mono = renderer.render_agy(
            title=STATE.get("title", "ANTIGRAVITY"),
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


def _notify_e290_live_push(frame: bytes, fhash: str) -> None:
    """If E290 is awake/listening in Always-On mode, push immediately via base64 (best-effort)."""
    ip = STATE.get("e290", {}).get("ip")
    if not ip:
        return
    try:
        b64_payload = base64.b64encode(frame)
        req = urllib.request.Request(
            f"http://{ip}/push",
            data=b64_payload,
            method="POST",
            headers={
                "Content-Type": "text/plain",
                "X-Frame-Hash": fhash,
                "X-Refresh-Mode": str(STATE.get("refresh_mode", "auto")),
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
<title>Antigravity · E290 墨水屏控制台</title>
<style>
  :root { --bg:#0f1115; --card:#171a21; --line:#2a2f3a; --fg:#e8ecf2; --muted:#9aa3b2; --acc:#5ea1ff; }
  * { box-sizing:border-box; }
  body { margin:0; font-family:-apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif; background:var(--bg); color:var(--fg); padding:24px; }
  .wrap { max-width:860px; margin:0 auto; }
  h1 { margin:0 0 6px; font-size:20px; }
  .sub { color:var(--muted); font-size:13px; margin-bottom:20px; }
  .preview-box { background:var(--card); border:1px solid var(--line); border-radius:14px; padding:18px; display:flex; flex-direction:column; align-items:center; gap:12px; margin-bottom:20px; }
  .eink-bezel { background:#e7e5df; padding:14px; border-radius:10px; box-shadow:0 8px 24px rgba(0,0,0,.45); }
  .eink-bezel img { display:block; width:592px; max-width:100%; height:auto; image-rendering:pixelated; border:1px solid #333; }
  .meta { display:flex; gap:16px; flex-wrap:wrap; font-size:12px; color:var(--muted); }
  .grid { display:grid; grid-template-columns:1fr 1fr; gap:16px; }
  @media (max-width:720px){ .grid{ grid-template-columns:1fr; } }
  .card { background:var(--card); border:1px solid var(--line); border-radius:12px; padding:16px; }
  .card h2 { margin:0 0 12px; font-size:15px; }
  label { display:block; font-size:12px; color:var(--muted); margin:8px 0 4px; }
  input, textarea, select { width:100%; background:#0c0e12; color:var(--fg); border:1px solid var(--line); border-radius:8px; padding:8px 10px; font-size:13px; font-family:inherit; }
  textarea { min-height:84px; resize:vertical; }
  button { margin-top:10px; background:var(--acc); color:#08101c; border:none; border-radius:8px; padding:8px 14px; font-weight:600; cursor:pointer; font-size:13px; }
  button.sec { background:#252b36; color:var(--fg); }
  .row { display:flex; gap:8px; flex-wrap:wrap; }
  .toast { position:fixed; right:20px; bottom:20px; background:#1f6f43; color:#fff; padding:10px 14px; border-radius:8px; display:none; font-size:13px; }
</style>
</head>
<body>
<div class="wrap">
  <h1>◆ Antigravity · E290 无线墨水屏控制台</h1>
  <div class="sub">E290 拉图地址：<code>http://__LAN_IP__:8790/frame.bin</code> · Bonjour 自动发现：<code>http://__MDNS_HOST__:8790</code></div>

  <div class="preview-box">
    <div class="eink-bezel"><img id="prev" src="/preview.png" alt="E290 Preview" /></div>
    <div class="meta" id="meta">加载状态中…</div>
  </div>

  <div class="grid">
    <div class="card">
      <h2>1. Antigravity 消息看板</h2>
      <label>标题</label>
      <input id="agy_title" value="ANTIGRAVITY" />
      <label>状态徽章</label>
      <input id="agy_status" value="ONLINE" />
      <label>显示正文（自动换行，支持中文）</label>
      <textarea id="agy_body">E290 无线桌面副屏已就绪！</textarea>
      <button onclick="pushAgy()">推送到 E290</button>
    </div>

    <div class="card">
      <h2>2. 苹果日历 + 天气 / 未读邮件</h2>
      <label>城市（留空自动定位，单城市如 Xian / Shanghai）</label>
      <input id="daily_city" placeholder="留空自动定位" />
      <label>底部小备注（可选）</label>
      <input id="daily_note" placeholder="例如：出门带充电宝" />
      <div class="row">
        <button onclick="pushDaily()">切到日历+天气</button>
        <button onclick="pushMail()">切到未读邮件列表</button>
      </div>
      <details style="margin-top:10px;font-size:12px;color:var(--muted)">
        <summary style="cursor:pointer">配置 IMAP 邮箱（不填则自动读本机 Apple Mail）</summary>
        <label>IMAP 服务器（如 imap.qq.com / imap.mail.me.com / imap.163.com）</label>
        <input id="imap_host" placeholder="imap.qq.com" />
        <label>邮箱账号</label>
        <input id="imap_user" placeholder="you@qq.com" />
        <label>授权码 / App 专用密码（仅存本机 Mac，不写进 E290）</label>
        <input id="imap_pass" type="password" placeholder="授权码" />
        <div class="row">
          <button class="sec" onclick="saveImap(true)">保存 IMAP 并刷新邮件</button>
          <button class="sec" onclick="saveImap(false)">改回本机 Apple Mail</button>
        </div>
      </details>
      <hr style="border:none;border-top:1px solid var(--line);margin:14px 0" />
      <h2>3. 快捷铭牌 / 露营卡</h2>
      <div class="row">
        <button class="sec" onclick="presetCamp()">470 露营应急卡</button>
        <button class="sec" onclick="presetParking()">临时挪车牌</button>
      </div>
    </div>

    <div class="card">
      <h2>4. 待办清单</h2>
      <label>标题</label>
      <input id="todo_title" value="今日待办" />
      <label>每行一项（[x] 开头表示已完成）</label>
      <textarea id="todo_items">[x] 升级 Cardputer-Adv & Ripple UI
[ ] 检查 T114 / V3 电量
[ ] 打包露营装备</textarea>
      <button onclick="pushTodo()">推送待办清单</button>
    </div>

    <div class="card">
      <h2>5. 上传任意图片 & 休眠设置</h2>
      <label>选择图片（自动抖动转 296×128 黑白图）</label>
      <input id="img_file" type="file" accept="image/*" />
      <button onclick="pushImage()">上传并上屏</button>
      <label style="margin-top:14px">E290 唤醒刷新间隔（秒，0 = 静态定格不唤醒）</label>
      <div class="row">
        <input id="sleep_sec" type="number" value="300" style="width:120px" />
        <button class="sec" style="margin-top:0" onclick="updateSleep()">保存间隔</button>
      </div>
      <hr style="border:none;border-top:1px solid var(--line);margin:14px 0" />
      <div style="font-size:12px;color:var(--muted);line-height:1.6">
        <b>iPhone Siri 快捷指令接口：</b><br/>
        <code>http://__MDNS_HOST__:8790/api/siri?text=要显示的文字</code><br/>
        在 iPhone「快捷指令」建两步：<code>请求输入</code> → <code>获取 URL 内容</code>，对着 Siri 喊一声即可上屏。
      </div>
    </div>
  </div>
</div>
<div class="toast" id="toast">已更新</div>
<script>
function showToast(msg){
  const t=document.getElementById('toast');
  t.textContent=msg; t.style.display='block';
  setTimeout(()=>t.style.display='none', 2200);
}
async function refreshStatus(){
  const r = await fetch('/api/status');
  const s = await r.json();
  document.getElementById('prev').src = '/preview.png?t=' + Date.now();
  document.getElementById('sleep_sec').value = s.sleep_seconds;
  const e = s.e290 || {};
  document.getElementById('meta').innerHTML =
    `<span>模式: <b>${s.mode}</b></span>` +
    `<span>帧哈希: <code>${s.frame_hash}</code></span>` +
    `<span>更新时间: ${s.updated_at || '-'}</span>` +
    `<span>E290 上次拉图: ${e.last_seen || '尚未连接'}</span>` +
    `<span>电量: ${e.battery_pct != null ? e.battery_pct + '%' : '-'}</span>`;
}
async function postJson(payload){
  const r = await fetch('/api/push', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)});
  if(r.ok){ showToast('画面已更新（E290 下次唤醒自动同步）'); refreshStatus(); }
}
function pushAgy(){
  postJson({mode:'agy', title:agy_title.value, status:agy_status.value, body:agy_body.value});
}
function pushDaily(){
  postJson({mode:'daily', city:daily_city.value, note:daily_note.value});
}
function pushMail(){
  postJson({mode:'mail'});
}
async function saveImap(enabled){
  const payload = {enabled, host:imap_host.value, user:imap_user.value, password:imap_pass.value, port:993};
  const r = await fetch('/api/mail_config', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)});
  if(r.ok){ showToast(enabled?'IMAP 已保存，正在拉取邮件':'已切回本机 Apple Mail'); pushMail(); }
}
function pushTodo(){
  const items = todo_items.value.split('\\n').map(x=>x.trim()).filter(Boolean);
  postJson({mode:'todo', title:todo_title.value, items});
}
function presetCamp(){
  postJson({mode:'card', title:'露营应急 MeshCore 470', badge:'CN470', lines:['频率 495.2 MHz · BW 125 kHz', 'SF9 · CR 4/5 · Path 1 byte', '功率 17 dBm · 小队应急专用']});
}
function presetParking(){
  const phone = prompt('输入挪车电话：', '138-0000-0000');
  if(!phone) return;
  postJson({mode:'card', title:'临时停车 · 请联系挪车', badge:'抱歉打扰', lines:[phone, '马上过来，谢谢理解！']});
}
function updateSleep(){
  postJson({sleep_seconds: parseInt(sleep_sec.value || '300', 10)});
}
async function pushImage(){
  const f = img_file.files[0];
  if(!f) return alert('请先选图片');
  const buf = await f.arrayBuffer();
  const r = await fetch('/api/upload', {method:'POST', body:buf});
  if(r.ok){ showToast('图片已转换上屏'); refreshStatus(); }
}
refreshStatus();
setInterval(refreshStatus, 10000);
</script>
</body>
</html>
"""


class E290Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: Any) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        sys.stderr.write(f"[{ts}] {self.address_string()} {fmt % args}\n")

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
                if not LATEST_PNG.exists():
                    render_current_state()
                data = LATEST_PNG.read_bytes()
            self._send(200, data, "image/png")
            return

        if path == "/api/status":
            with LOCK:
                payload = json.dumps(STATE, ensure_ascii=False).encode("utf-8")
            self._send(200, payload, "application/json; charset=utf-8")
            return

        if path == "/frame.bin":
            sys.stderr.write(f"[{datetime.now().strftime('%H:%M:%S')}] INCOMING {self.client_address[0]} {self.path}\n")
            sys.stderr.flush()
            with LOCK:
                # Record E290 telemetry
                e = STATE["e290"]
                e["last_seen"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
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

                # Handle physical button actions from E290 (btn=c / btn=p)
                btn = qs.get("btn", [""])[0].lower()
                force_rerender = False
                if btn == "c":
                    if STATE.get("mode") == "mail" and int(STATE.get("mail_index", -1)) >= 0:
                        STATE["mail_index"] = -1
                    else:
                        cycle = ["agy", "daily", "mail", "todo"]
                        cur = STATE.get("mode", "agy")
                        nxt = cycle[(cycle.index(cur) + 1) % len(cycle)] if cur in cycle else "agy"
                        STATE["mode"] = nxt
                        STATE["mail_page"] = 0
                        STATE["mail_index"] = -1
                    force_rerender = True
                elif btn == "p":
                    if STATE.get("mode") == "mail":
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
                    else:
                        # Refresh dynamic data on P in other modes
                        apple_calendar._cal_cache["ts"] = 0.0
                        apple_calendar._mail_cache["ts"] = 0.0
                    force_rerender = True

                # Re-render dynamic modes (daily/mail) or button-triggered transitions
                if force_rerender or STATE.get("mode") in ("daily", "mail") or not LATEST_BIN.exists():
                    frame, fhash = render_current_state()
                else:
                    frame = LATEST_BIN.read_bytes()
                    fhash = STATE.get("frame_hash") or renderer.frame_hash(frame)
                    save_state()

                client_hash = qs.get("hash", [""])[0]
                sleep_sec = str(int(STATE.get("sleep_seconds", 300)))
                refresh_mode = STATE.get("refresh_mode", "auto")
                # Force clean full refresh on mode switches, manual P refresh, or photo mode to eliminate ghosting
                if btn in ("c", "p") or STATE.get("mode") == "image":
                    refresh_mode = "full"

            headers = {
                "X-Frame-Hash": fhash,
                "X-Sleep-Seconds": sleep_sec,
                "X-Refresh-Mode": refresh_mode,
            }
            if client_hash and client_hash == fhash:
                self._send(304, b"", "application/octet-stream", headers)
                return
            self._send(200, frame, "application/octet-stream", headers)
            return

        self._send(404, b"Not Found", "text/plain")

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length > 0 else b""

        if parsed.path == "/api/push":
            try:
                body = json.loads(raw.decode("utf-8"))
            except Exception as exc:
                self._send(400, json.dumps({"error": str(exc)}).encode(), "application/json")
                return

            with LOCK:
                for key in ("mode", "title", "status", "body", "footer", "items", "lines", "badge", "city", "note", "mail_page", "mail_index", "sleep_seconds", "refresh_mode", "rotate_180"):
                    if key in body:
                        STATE[key] = body[key]
                if body.get("mode") == "mail" and "mail_index" not in body:
                    STATE["mail_index"] = -1
                    STATE["mail_page"] = 0
                img_bytes = base64.b64decode(body["image_base64"]) if "image_base64" in body else None
                frame, fhash = render_current_state(image_bytes=img_bytes)

            threading.Thread(target=_notify_e290_live_push, args=(frame, fhash), daemon=True).start()
            self._send(200, json.dumps({"ok": True, "frame_hash": fhash}).encode(), "application/json")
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
            # Universal AI Coding Agent / Home Assistant / Webhook notification endpoint
            # Accepts Claude Code Stop/Notification hooks, Cursor/Antigravity/Home Assistant JSON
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
            threading.Thread(target=_notify_e290_live_push, args=(frame, fhash), daemon=True).start()
            self._send(200, json.dumps({"ok": True, "frame_hash": fhash}).encode(), "application/json")
            return

        self._send(404, b"Not Found", "text/plain")


def _background_cache_warmer() -> None:
    """Keep Apple Calendar, Weather & Apple Mail caches warm so E290 responds instantly."""
    while True:
        try:
            apple_calendar.fetch_weather(STATE.get("city", ""), ttl_seconds=900)
        except Exception:
            pass
        try:
            apple_calendar.fetch_apple_calendar(ttl_seconds=300)
        except Exception:
            pass
        try:
            apple_calendar.fetch_unread_emails(max_items=12, ttl_seconds=180)
        except Exception:
            pass
        time.sleep(120)


def main() -> None:
    port = int(os.environ.get("E290_PORT", "8790"))
    threading.Thread(target=_background_cache_warmer, daemon=True).start()
    with LOCK:
        if not LATEST_BIN.exists():
            render_current_state()
    srv = ThreadingHTTPServer(("0.0.0.0", port), E290Handler)
    lan_ip = get_lan_ip()
    print(f"E290 Display Server listening on http://{lan_ip}:{port} (local: http://localhost:{port})", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
