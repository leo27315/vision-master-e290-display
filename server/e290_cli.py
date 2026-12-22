#!/usr/bin/env python3
"""
CLI to push messages, Apple Calendar daily dashboards, todos, cards, or images
to the Antigravity E290 Wireless Display.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import urllib.request
from pathlib import Path

SERVER_URL = os.environ.get("E290_SERVER_URL", "http://127.0.0.1:8790")
SERVER_DIR = Path(__file__).resolve().parent


def post_payload(payload: dict) -> dict:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        f"{SERVER_URL}/api/push",
        data=data,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        # Fallback: update local state directly even if server isn't running yet
        sys.path.insert(0, str(SERVER_DIR))
        import e290_server  # noqa: E402

        for k, v in payload.items():
            if k != "image_base64":
                e290_server.STATE[k] = v
        img_bytes = base64.b64decode(payload["image_base64"]) if "image_base64" in payload else None
        _, fhash = e290_server.render_current_state(image_bytes=img_bytes)
        return {"ok": True, "frame_hash": fhash, "offline_saved": True}


def main() -> None:
    p = argparse.ArgumentParser(description="Push content to Heltec E290 wireless display")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_show = sub.add_parser("show", help="Show an Antigravity message/status screen")
    p_show.add_argument("body", help="Main message text (supports Chinese and newlines)")
    p_show.add_argument("--title", default="ANTIGRAVITY")
    p_show.add_argument("--status", default="ONLINE")
    p_show.add_argument("--footer", default="")
    p_show.add_argument("--sleep", type=int, default=None, help="Override sleep interval (seconds)")

    p_daily = sub.add_parser("daily", help="Show Apple Calendar + Weather dashboard")
    p_daily.add_argument("--city", default="")
    p_daily.add_argument("--note", default="")
    p_daily.add_argument("--sleep", type=int, default=None)

    p_mail = sub.add_parser("mail", help="Show unread email list (Apple Mail or IMAP)")
    p_mail.add_argument("--sleep", type=int, default=None)

    p_todo = sub.add_parser("todo", help="Show a todo/checklist")
    p_todo.add_argument("items", nargs="+", help="Checklist items (prefix [x] for done)")
    p_todo.add_argument("--title", default="今日待办")
    p_todo.add_argument("--sleep", type=int, default=None)

    p_card = sub.add_parser("card", help="Show a bold static card (parking/camping/info)")
    p_card.add_argument("--title", required=True)
    p_card.add_argument("--lines", nargs="+", required=True)
    p_card.add_argument("--badge", default="")
    p_card.add_argument("--sleep", type=int, default=None)

    p_img = sub.add_parser("image", help="Show an image file (auto-dithered)")
    p_img.add_argument("path", help="Path to PNG/JPG image")
    p_img.add_argument("--sleep", type=int, default=None)

    sub.add_parser("status", help="Show server and E290 status")

    args = p.parse_args()

    if args.cmd == "status":
        try:
            with urllib.request.urlopen(f"{SERVER_URL}/api/status", timeout=3) as resp:
                print(resp.read().decode("utf-8"))
        except Exception as exc:
            print(json.dumps({"server_running": False, "error": str(exc)}, ensure_ascii=False))
        return

    payload: dict = {}
    if getattr(args, "sleep", None) is not None:
        payload["sleep_seconds"] = args.sleep

    if args.cmd == "show":
        body_clean = args.body.replace("\\n", "\n")
        payload.update({"mode": "agy", "title": args.title, "status": args.status, "body": body_clean, "footer": args.footer})
    elif args.cmd == "daily":
        payload.update({"mode": "daily", "city": args.city, "note": args.note})
    elif args.cmd == "mail":
        payload.update({"mode": "mail"})
    elif args.cmd == "todo":
        payload.update({"mode": "todo", "title": args.title, "items": args.items})
    elif args.cmd == "card":
        payload.update({"mode": "card", "title": args.title, "lines": args.lines, "badge": args.badge})
    elif args.cmd == "image":
        raw = Path(args.path).read_bytes()
        payload.update({"mode": "image", "image_base64": base64.b64encode(raw).decode("ascii")})

    res = post_payload(payload)
    print(json.dumps(res, ensure_ascii=False))


if __name__ == "__main__":
    main()
