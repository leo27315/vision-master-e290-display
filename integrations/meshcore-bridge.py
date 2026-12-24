#!/usr/bin/env python3
"""
MeshCore / WhisperOS <-> Vision Master E290 Two-Way Desktop Bridge.

1. RX: Subscribes to incoming MeshCore / WhisperOS channel and direct messages
   over USB serial and pushes them to your E290 display server (<1s).
2. TX: Exposes a local HTTP endpoint (default http://127.0.0.1:8791/send) so the
   E290 Web Control Studio can send channel messages from your Mac/PC via USB.

Requirements:
  pip install meshcore

Usage:
  python3 integrations/meshcore-bridge.py --port /dev/cu.usbmodem2101
  python3 integrations/meshcore-bridge.py --port /dev/ttyACM0 --channel-idx 0 --channel Private
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import threading
import time
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def post_to_e290(server_url: str, sender: str, channel: str, text: str, snr: str = "") -> None:
    payload = json.dumps(
        {
            "sender": sender,
            "channel": channel,
            "text": text,
            "snr": snr,
            "rx_time": datetime.now().strftime("%H:%M"),
        },
        ensure_ascii=False,
    ).encode("utf-8")
    req = urllib.request.Request(
        f"{server_url.rstrip('/')}/api/meshtastic",
        data=payload,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=4) as resp:
            print(f"[MeshCore Bridge] Pushed to E290 ({resp.status}): [{channel}] {sender}: {text}", flush=True)
    except Exception as exc:
        print(f"[MeshCore Bridge] Failed to push to E290: {exc}", file=sys.stderr, flush=True)


def start_tx_server(
    loop: asyncio.AbstractEventLoop,
    mc,
    tx_port: int,
    server_url: str,
    channel_label: str,
    default_ch_idx: int,
) -> None:
    class TxHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def _json(self, code: int, obj: dict):
            data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == "/health":
                self._json(200, {"ok": True, "bridge": "meshcore", "channel": channel_label})
                return
            self._json(404, {"ok": False, "error": "Not found"})

        def do_POST(self):
            if self.path != "/send":
                self._json(404, {"ok": False, "error": "Not found"})
                return
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b""
            try:
                body = json.loads(raw.decode("utf-8")) if raw else {}
                text = str(body.get("text") or "").strip()
                ch_idx = int(body.get("channelIndex", default_ch_idx))
                if not text:
                    self._json(400, {"ok": False, "error": "Empty text"})
                    return
                fut = asyncio.run_coroutine_threadsafe(
                    mc.commands.send_chan_msg(ch_idx, text, timestamp=int(time.time())),
                    loop,
                )
                res = fut.result(timeout=8)
                res_type = getattr(res, "type", None)
                if str(res_type).endswith("ERROR"):
                    err_msg = str(getattr(res, "payload", res))
                    print(f"[MeshCore Bridge] TX rejected by radio: {err_msg}", file=sys.stderr, flush=True)
                    self._json(500, {"ok": False, "error": err_msg})
                    return
                print(f"[MeshCore Bridge] TX sent (ch={ch_idx}, res={res_type}): {text}", flush=True)
                threading.Thread(
                    target=post_to_e290,
                    args=(server_url, "Me (Desktop)", channel_label, text, "TX"),
                    daemon=True,
                ).start()
                self._json(200, {"ok": True, "sent": text, "channelIndex": ch_idx})
            except Exception as exc:
                print(f"[MeshCore Bridge] TX error: {exc}", file=sys.stderr, flush=True)
                self._json(500, {"ok": False, "error": str(exc)})

    srv = ThreadingHTTPServer(("127.0.0.1", tx_port), TxHandler)
    print(f"[MeshCore Bridge] Two-way TX API ready at http://127.0.0.1:{tx_port}/send", flush=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()


async def run_bridge(args: argparse.Namespace) -> None:
    try:
        from meshcore import MeshCore, EventType
    except ImportError:
        print("Please install meshcore first: pip install meshcore", file=sys.stderr)
        sys.exit(1)

    print(f"[MeshCore Bridge] Connecting via USB serial ({args.port} @ {args.baud})...", flush=True)
    mc = await MeshCore.create_serial(args.port, args.baud)
    app = await mc.commands.send_appstart()
    await mc.commands.set_time(int(time.time()))
    info = getattr(app, "payload", None) or {}
    print(
        f"[MeshCore Bridge] Ready: {info.get('name', '?')} "
        f"({info.get('radio_freq', '?')} MHz, BW {info.get('radio_bw', '?')}, SF{info.get('radio_sf', '?')})",
        flush=True,
    )
    loop = asyncio.get_running_loop()

    def handle_msg(event) -> None:
        try:
            payload = getattr(event, "payload", None) or {}
            raw_text = str(payload.get("text") or "").strip()
            if not raw_text:
                return
            sender = str(payload.get("sender") or payload.get("pubkey_prefix") or "").strip()
            text = raw_text
            # MeshCore channel messages format text as "SenderName: message body"
            if not sender and ": " in raw_text:
                cand_sender, cand_body = raw_text.split(": ", 1)
                if 0 < len(cand_sender) <= 28:
                    sender = cand_sender.strip()
                    text = cand_body.strip()
            if not sender:
                sender = "Peer"
            snr = payload.get("SNR") if payload.get("SNR") is not None else payload.get("snr")
            snr_str = f"{float(snr):+.1f} dB" if snr is not None else ""
            print(f"[MeshCore Bridge] RX ({event.type}): [{args.channel}] {sender}: {text} ({snr_str})", flush=True)
            threading.Thread(
                target=post_to_e290,
                args=(args.server, sender, args.channel, text, snr_str),
                daemon=True,
            ).start()
        except Exception as exc:
            print(f"[MeshCore Bridge] Event handler error: {exc}", file=sys.stderr, flush=True)

    for ev_name in ("CHANNEL_MSG_RECV", "CONTACT_MSG_RECV"):
        ev = getattr(EventType, ev_name, None)
        if ev is not None:
            mc.subscribe(ev, handle_msg)

    rx_log_ev = getattr(EventType, "RX_LOG_DATA", None)
    if rx_log_ev is not None:
        mc.subscribe(rx_log_ev, lambda e: print(f"[MeshCore Bridge] RF RX_LOG: {getattr(e, 'payload', {})}", flush=True))

    await mc.start_auto_message_fetching()
    start_tx_server(loop, mc, args.tx_port, args.server, args.channel, args.channel_idx)
    print(f"[MeshCore Bridge] Listening -> {args.server}/api/meshtastic (Ctrl+C to stop)", flush=True)

    try:
        while True:
            await asyncio.sleep(2)
            # Periodic fallback poll in case firmware does not emit MESSAGES_WAITING over USB serial
            try:
                await mc.commands.get_msg()
            except Exception:
                pass
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        await mc.disconnect()


def main() -> None:
    parser = argparse.ArgumentParser(description="Two-way MeshCore / WhisperOS <-> E290 desktop bridge")
    parser.add_argument("--port", required=True, help="USB serial port (e.g. /dev/cu.usbmodem2101 or /dev/ttyACM0)")
    parser.add_argument("--baud", type=int, default=115200, help="Serial baud rate (default 115200)")
    parser.add_argument("--server", default="http://127.0.0.1:8790", help="E290 display server base URL")
    parser.add_argument("--channel", default="MeshCore", help="Label to show in E290 header")
    parser.add_argument("--channel-idx", type=int, default=0, help="MeshCore channel index for TX (default 0)")
    parser.add_argument("--tx-port", type=int, default=8791, help="Local HTTP port for sending messages (default 8791)")
    args = parser.parse_args()
    asyncio.run(run_bridge(args))


if __name__ == "__main__":
    main()
