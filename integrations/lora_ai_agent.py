#!/usr/bin/env python3
"""
Off-Grid LoRa AI & Utility Command Responder for T-Deck Pro (Ripple Ultra),
WhisperOS/MeshCore, and Meshtastic nodes bridged through a Mac.

Supported commands (case-insensitive, works in Channel or DM):
  @ping            -> Bridge online status, RX SNR, local time, active AI backend
  @wx [city]       -> Live weather + high/low/wind (default: Xian)
  @cal             -> Today & tomorrow Apple Calendar events
  @todo            -> Current E290 desktop todo list
  @e290 <text>     -> Push urgent alert message directly to E290 desk display
  @ai <question>   -> Ask AI (optional cloud API via data/lora_ai_config.json,
                      or automatic 100%-offline local Ollama fallback)
  @help            -> Compact command list

All replies are formatted as clean plain text and split into LoRa-safe UTF-8 byte
chunks so they render crisply on T-Deck Pro E-Ink and never overflow packet limits.
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SERVER_DIR = REPO_ROOT / "server"
CONFIG_FILE = REPO_ROOT / "data" / "lora_ai_config.json"

if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

REPLY_PREFIXES = ("[AI]", "[WX]", "[CAL]", "[TODO]", "[E290]", "[HELP]", "Pong!")
CMD_RE = re.compile(r"^\s*[@/](ai|wx|weather|cal|calendar|todo|ping|e290|help)\b(?:\s+(.*))?$", re.I | re.S)
ALT_AI_RE = re.compile(r"^\s*ai[:：]\s*(.+)$", re.I | re.S)

_DEDUP_LOCK = threading.Lock()
_RECENT_CMDS: dict[tuple[str, str], float] = {}


def load_ai_config() -> dict[str, Any]:
    cfg: dict[str, Any] = {
        "enabled": True,
        "default_city": os.environ.get("LORA_DEFAULT_CITY", ""),
        "ollama_url": os.environ.get("LORA_OLLAMA_URL", "http://127.0.0.1:11434"),
        "ollama_model": os.environ.get("LORA_OLLAMA_MODEL", ""),
        "openai_base_url": os.environ.get("LORA_OPENAI_BASE_URL", ""),
        "openai_api_key": os.environ.get("LORA_OPENAI_API_KEY", ""),
        "openai_model": os.environ.get("LORA_OPENAI_MODEL", "gpt-4o-mini"),
        "gemini_api_key": os.environ.get("LORA_GEMINI_API_KEY", ""),
        "gemini_model": os.environ.get("LORA_GEMINI_MODEL", "gemini-2.5-flash"),
        "max_chunk_bytes": 128,
        "max_chunks": 3,
    }
    if CONFIG_FILE.exists():
        try:
            user_cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(user_cfg, dict):
                cfg.update(user_cfg)
        except Exception as exc:
            print(f"[LoRa-AI] Failed reading {CONFIG_FILE}: {exc}", file=sys.stderr, flush=True)
    return cfg


def is_reply_or_loop(text: str, sender: str = "", self_node: str = "") -> bool:
    t = (text or "").strip()
    if not t:
        return True
    if any(t.startswith(p) for p in REPLY_PREFIXES):
        return True
    # Strip optional chunk tag "[1/2] "
    t_no_tag = re.sub(r"^\[\d+/\d+\]\s*", "", t)
    if any(t_no_tag.startswith(p) for p in REPLY_PREFIXES):
        return True
    if sender and sender.strip().lower() in {"me (mac)", "lora-ai", "ai"}:
        return True
    if self_node and sender and sender.strip().lower() == self_node.strip().lower():
        return True
    return False


def parse_command(text: str) -> tuple[str, str] | None:
    t = (text or "").strip()
    m = CMD_RE.match(t)
    if m:
        cmd = m.group(1).lower()
        arg = (m.group(2) or "").strip()
        if cmd == "weather":
            cmd = "wx"
        elif cmd == "calendar":
            cmd = "cal"
        return cmd, arg
    m2 = ALT_AI_RE.match(t)
    if m2:
        return "ai", m2.group(1).strip()
    return None


def _is_duplicate(sender: str, text: str, window_sec: float = 8.0) -> bool:
    now = time.time()
    key = (sender.strip().lower(), text.strip().lower())
    with _DEDUP_LOCK:
        for k in [k for k, ts in _RECENT_CMDS.items() if now - ts > 60.0]:
            del _RECENT_CMDS[k]
        prev = _RECENT_CMDS.get(key)
        if prev is not None and (now - prev) < window_sec:
            return True
        _RECENT_CMDS[key] = now
    return False


def _clean_plain_text(s: str) -> str:
    s = re.sub(r"[`*_#>]+", "", s)
    s = re.sub(r"\s*\n+\s*", " | ", s)
    s = re.sub(r"\s{2,}", " ", s)
    return s.strip()


def split_lora_chunks(text: str, max_bytes: int = 128, max_chunks: int = 3) -> list[str]:
    """Split text cleanly into UTF-8 byte-bounded LoRa packets."""
    clean = _clean_plain_text(text)
    if not clean:
        return []
    if len(clean.encode("utf-8")) <= max_bytes:
        return [clean]

    # Reserve 6 bytes for "[1/3] "
    budget = max(40, max_bytes - 6)
    chunks: list[str] = []
    rem = clean
    while rem and len(chunks) < max_chunks:
        if len(rem.encode("utf-8")) <= budget:
            chunks.append(rem)
            rem = ""
            break
        # Binary-like trim to fit budget without breaking UTF-8
        cut = len(rem)
        while cut > 1 and len(rem[:cut].encode("utf-8")) > budget:
            cut -= 1
        # Prefer breaking on punctuation or space
        best = -1
        for sep in (" | ", ". ", "; ", ", ", " ", "。", "，", "；"):
            idx = rem[:cut].rfind(sep)
            if idx >= max(10, cut // 2):
                best = idx + len(sep)
                break
        if best > 0:
            cut = best
        piece = rem[:cut].strip()
        rem = rem[cut:].strip()
        if piece:
            chunks.append(piece)

    if rem and chunks:
        # Mark truncation neatly within budget
        last = chunks[-1]
        while len((last + "..").encode("utf-8")) > budget and len(last) > 4:
            last = last[:-1]
        chunks[-1] = last.rstrip() + ".."

    if len(chunks) == 1:
        return chunks
    total = len(chunks)
    return [f"[{i}/{total}] {c}" for i, c in enumerate(chunks, 1)]


def _detect_ollama_model(ollama_url: str, preferred: str = "") -> str | None:
    try:
        url = f"{ollama_url.rstrip('/')}/api/tags"
        with urllib.request.urlopen(url, timeout=2.5) as r:
            data = json.loads(r.read().decode("utf-8"))
        models = [m.get("name", "") for m in data.get("models", []) if m.get("name")]
        if not models:
            return None
        if preferred and preferred in models:
            return preferred
        if preferred:
            for m in models:
                if m.startswith(preferred):
                    return m
        for want in ("qwen2.5:1.5b", "qwen2.5:3b", "qwen2.5:0.5b", "llama3.2", "gemma"):
            for m in models:
                if m.startswith(want):
                    return m
        return models[0]
    except Exception:
        return None


def get_active_ai_backend(cfg: dict[str, Any] | None = None) -> str:
    cfg = cfg or load_ai_config()
    if cfg.get("openai_base_url") and cfg.get("openai_api_key"):
        return f"openai({cfg.get('openai_model', 'gpt')})"
    if cfg.get("gemini_api_key"):
        return f"gemini({cfg.get('gemini_model', 'flash')})"
    m = _detect_ollama_model(cfg.get("ollama_url", "http://127.0.0.1:11434"), cfg.get("ollama_model", ""))
    if m:
        return f"ollama({m})"
    return "none"


def _has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def _ask_llm(prompt: str, cfg: dict[str, Any]) -> str:
    lang_rule = (
        "Reply in concise Chinese (plain text, <=120 chars)."
        if _has_cjk(prompt)
        else "Reply in concise plain ASCII English (no emojis, no markdown, <=220 chars)."
    )
    sys_prompt = (
        "You are an off-grid LoRa radio AI assistant replying to a LilyGO T-Deck Pro handheld. "
        "Give direct, accurate, practical answers with zero fluff, no markdown, and no emojis. "
        + lang_rule
    )

    # 1. Optional OpenAI-compatible API
    if cfg.get("openai_base_url") and cfg.get("openai_api_key"):
        try:
            url = cfg["openai_base_url"].rstrip("/")
            if not url.endswith("/chat/completions"):
                url += "/chat/completions"
            body = json.dumps({
                "model": cfg.get("openai_model", "gpt-4o-mini"),
                "max_tokens": 140,
                "temperature": 0.4,
                "messages": [
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": prompt},
                ],
            }).encode("utf-8")
            req = urllib.request.Request(
                url,
                data=body,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {cfg['openai_api_key']}",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            ans = data["choices"][0]["message"]["content"].strip()
            if ans:
                return f"[AI] {ans}"
        except Exception as exc:
            print(f"[LoRa-AI] OpenAI backend error: {exc}", file=sys.stderr, flush=True)

    # 2. Optional Gemini API
    if cfg.get("gemini_api_key"):
        try:
            model = cfg.get("gemini_model", "gemini-2.5-flash")
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={cfg['gemini_api_key']}"
            body = json.dumps({
                "system_instruction": {"parts": [{"text": sys_prompt}]},
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"maxOutputTokens": 160, "temperature": 0.4},
            }).encode("utf-8")
            req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            ans = data["candidates"][0]["content"]["parts"][0]["text"].strip()
            if ans:
                return f"[AI] {ans}"
        except Exception as exc:
            print(f"[LoRa-AI] Gemini backend error: {exc}", file=sys.stderr, flush=True)

    # 3. 100%-offline local Ollama
    ollama_url = cfg.get("ollama_url", "http://127.0.0.1:11434").rstrip("/")
    model = _detect_ollama_model(ollama_url, cfg.get("ollama_model", ""))
    if model:
        try:
            body = json.dumps({
                "model": model,
                "stream": False,
                "options": {"num_predict": 120, "temperature": 0.4},
                "messages": [
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": prompt},
                ],
            }).encode("utf-8")
            req = urllib.request.Request(
                f"{ollama_url}/api/chat",
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=35) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            ans = (data.get("message") or {}).get("content", "").strip()
            if ans:
                return f"[AI] {ans}"
        except Exception as exc:
            return f"[AI] Local Ollama error: {str(exc)[:60]}"

    return "[AI] No model ready. Run: ollama pull qwen2.5:1.5b"


def _cmd_wx(city: str, default_city: str) -> str:
    target = (city or default_city or "").strip()
    try:
        loc = urllib.parse.quote(target) if target else ""
        url = f"https://wttr.in/{loc}?format=j1"
        req = urllib.request.Request(url, headers={"User-Agent": "curl/8.0"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            d = json.loads(resp.read().decode("utf-8"))
        cur = d["current_condition"][0]
        area = target or ((d.get("nearest_area") or [{}])[0].get("areaName") or [{}])[0].get("value", "Local")
        temp = cur.get("temp_C", "?")
        feels = cur.get("FeelsLikeC", temp)
        hum = cur.get("humidity", "?")
        wind = cur.get("windspeedKmph", "?")
        desc = (cur.get("weatherDesc") or [{}])[0].get("value", "")
        day = (d.get("weather") or [{}])[0]
        hi = day.get("maxtempC", "?")
        lo = day.get("mintempC", "?")
        return f"[WX] {area}: {temp}C {desc} (Feels {feels}C) | H:{hi}C L:{lo}C | Wind {wind}km/h Hum {hum}%"
    except Exception as exc:
        return f"[WX] {target or 'Local'} lookup failed: {str(exc)[:50]}"


def _cmd_cal(server_url: str) -> str:
    ics_url = ""
    try:
        with urllib.request.urlopen(f"{server_url.rstrip('/')}/api/status", timeout=3) as r:
            st = json.loads(r.read().decode("utf-8"))
            ics_url = str(st.get("ics_url") or "")
    except Exception:
        pass

    try:
        from apple_calendar import fetch_apple_calendar
        events = fetch_apple_calendar(max_events=4, ttl_seconds=120, ics_url_override=ics_url)
        if not events:
            return "[CAL] No events today/tomorrow."
        parts = []
        for ev in events[:4]:
            t = str(ev.get("time") or "").strip()
            title = str(ev.get("title") or "").strip()
            parts.append(f"{t} {title}" if t else title)
        return "[CAL] " + " | ".join(parts)
    except Exception as exc:
        return f"[CAL] Error: {str(exc)[:60]}"


def _cmd_todo(server_url: str) -> str:
    try:
        with urllib.request.urlopen(f"{server_url.rstrip('/')}/api/status", timeout=3) as r:
            st = json.loads(r.read().decode("utf-8"))
        items = st.get("items") or []
        open_items = [str(i).strip() for i in items if not str(i).strip().lower().startswith("[x]")]
        if not open_items:
            return "[TODO] All tasks done!"
        return "[TODO] " + " | ".join(open_items[:4])
    except Exception as exc:
        return f"[TODO] E290 server unreachable: {str(exc)[:40]}"


def _cmd_e290(msg: str, sender: str, server_url: str) -> str:
    if not msg:
        return "[E290] Usage: @e290 <message>"
    payload = json.dumps({
        "mode": "message",
        "status": "LORA",
        "title": f"From {sender or 'T-Deck'}",
        "body": msg,
        "footer": datetime.now().strftime("%H:%M · LoRa Remote"),
    }, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        f"{server_url.rstrip('/')}/api/push",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            if r.status == 200:
                return f"[E290] Pushed to desk OK ({datetime.now().strftime('%H:%M')})"
            return f"[E290] HTTP {r.status}"
    except Exception as exc:
        return f"[E290] Push error: {str(exc)[:50]}"


def handle_lora_command(
    text: str,
    sender: str = "User",
    snr: str = "",
    server_url: str = "http://127.0.0.1:8790",
    self_node: str = "",
    skip_dedup: bool = False,
) -> list[str]:
    """
    If `text` is a valid @ai/@wx/@cal/@todo/@ping/@e290/@help command,
    executes it and returns a list of LoRa-safe reply chunks.
    Otherwise returns [].
    """
    cfg = load_ai_config()
    if not cfg.get("enabled", True):
        return []
    if is_reply_or_loop(text, sender=sender, self_node=self_node):
        return []
    parsed = parse_command(text)
    if not parsed:
        return []
    if not skip_dedup and _is_duplicate(sender, text):
        return []

    cmd, arg = parsed
    now_hm = datetime.now().strftime("%H:%M")

    if cmd == "ping":
        backend = get_active_ai_backend(cfg)
        snr_part = f" | SNR {snr}" if snr else ""
        reply = f"Pong! Mac OK {now_hm}{snr_part} | AI:{backend}"
    elif cmd == "help":
        reply = "[HELP] @ai <q> | @wx [city] | @cal | @todo | @ping | @e290 <msg>"
    elif cmd == "wx":
        reply = _cmd_wx(arg, cfg.get("default_city", "Xian"))
    elif cmd == "cal":
        reply = _cmd_cal(server_url)
    elif cmd == "todo":
        reply = _cmd_todo(server_url)
    elif cmd == "e290":
        reply = _cmd_e290(arg, sender, server_url)
    elif cmd == "ai":
        if not arg:
            reply = "[AI] Usage: @ai <question>"
        else:
            reply = _ask_llm(arg, cfg)
    else:
        return []

    return split_lora_chunks(
        reply,
        max_bytes=int(cfg.get("max_chunk_bytes", 128)),
        max_chunks=int(cfg.get("max_chunks", 3)),
    )


if __name__ == "__main__":
    q = " ".join(sys.argv[1:]) or "@ping"
    print(f"Input: {q}")
    for c in handle_lora_command(q, sender="CLI-Test", snr="+9.5 dB", skip_dedup=True):
        print(f"  -> ({len(c.encode('utf-8'))}B) {c}")
