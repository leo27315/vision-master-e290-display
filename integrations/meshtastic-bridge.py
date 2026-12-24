#!/usr/bin/env python3
"""
Meshtastic <-> Vision Master E290 Two-Way Desktop Bridge.

1. RX: Subscribes to incoming Meshtastic text messages over USB (or TCP) and pushes
   them straight to your E290 display server in <1 second via POST /api/meshtastic.
2. TX: Exposes a local HTTP endpoint (default http://127.0.0.1:8791/send) so the
   E290 Web Control Studio (or CLI) can send LoRa messages directly from your Mac/PC
   using your USB-connected Meshtastic node (perfect for screenless RAK4631 nodes!).

Requirements:
  pip install meshtastic pypubsub

Usage:
  python3 integrations/meshtastic-bridge.py --port /dev/cu.usbmodem2101
  python3 integrations/meshtastic-bridge.py --server http://127.0.0.1:8790 --channel Private
"""

from __future__ import annotations

import argparse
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
            print(f"[Bridge] Pushed to E290 ({resp.status}): [{channel}] {sender}: {text}", flush=True)
    except Exception as exc:
        print(f"[Bridge] Failed to push to E290: {exc}", file=sys.stderr, flush=True)


def start_tx_server(iface, tx_port: int, server_url: str, channel_label: str) -> None:
    tx_lock = threading.Lock()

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
                self._json(200, {"ok": True, "channel": channel_label})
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
                ch_idx = int(body.get("channelIndex", 0))
                if not text:
                    self._json(400, {"ok": False, "error": "Empty text"})
                    return
                with tx_lock:
                    iface.sendText(text, channelIndex=ch_idx)
                print(f"[Bridge] TX sent (ch={ch_idx}): {text}", flush=True)
                threading.Thread(
                    target=post_to_e290,
                    args=(server_url, "Me (Mac)", channel_label, text, "TX"),
                    daemon=True,
                ).start()
                self._json(200, {"ok": True, "sent": text, "channelIndex": ch_idx})
            except Exception as exc:
                print(f"[Bridge] TX error: {exc}", file=sys.stderr, flush=True)
                self._json(500, {"ok": False, "error": str(exc)})

    srv = ThreadingHTTPServer(("127.0.0.1", tx_port), TxHandler)
    print(f"[Bridge] Two-way TX API ready at http://127.0.0.1:{tx_port}/send", flush=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()


def main() -> None:
    parser = argparse.ArgumentParser(description="Two-way Meshtastic <-> E290 desktop bridge")
    parser.add_argument("--port", default=None, help="Serial port (e.g. /dev/cu.usbmodem2101). Auto-detects if omitted.")
    parser.add_argument("--host", default=None, help="Use TCP host instead of USB serial (e.g. 192.168.1.50)")
    parser.add_argument("--server", default="http://127.0.0.1:8790", help="E290 display server base URL")
    parser.add_argument("--channel", default="Mesh", help="Label to show in E290 header")
    parser.add_argument("--tx-port", type=int, default=8791, help="Local HTTP port for sending messages (default 8791)")
    args = parser.parse_args()

    try:
        from pubsub import pub
        import meshtastic.serial_interface
        import meshtastic.tcp_interface
    except ImportError:
        print("Please install dependencies first: pip install meshtastic pypubsub", file=sys.stderr)
        sys.exit(1)

    if args.host:
        iface = meshtastic.tcp_interface.TCPInterface(hostname=args.host)
        print(f"[Bridge] Connected via TCP to {args.host}", flush=True)
    else:
        iface = meshtastic.serial_interface.SerialInterface(devPath=args.port)
        print(f"[Bridge] Connected via USB serial ({args.port or 'auto'})", flush=True)

    def on_receive(packet, interface=None):
        try:
            decoded = packet.get("decoded", {})
            text = decoded.get("text")
            if not text:
                return
            from_id = packet.get("fromId") or str(packet.get("from", "Unknown"))
            sender = from_id
            if interface and getattr(interface, "nodes", None):
                node = interface.nodes.get(from_id)
                if node and node.get("user"):
                    sender = node["user"].get("longName") or node["user"].get("shortName") or from_id
            snr_val = packet.get("rxSnr")
            snr_str = f"{snr_val:+.1f} dB" if isinstance(snr_val, (int, float)) else ""
            post_to_e290(args.server, sender=sender, channel=args.channel, text=text, snr=snr_str)
        except Exception as exc:
            print(f"[Bridge] Packet handler error: {exc}", file=sys.stderr, flush=True)

    pub.subscribe(on_receive, "meshtastic.receive.text")
    start_tx_server(iface, args.tx_port, args.server, args.channel)
    print(f"[Bridge] Listening for Meshtastic messages -> {args.server}/api/meshtastic (Ctrl+C to stop)", flush=True)

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n[Bridge] Stopping...", flush=True)
        iface.close()


if __name__ == "__main__":
    main()
