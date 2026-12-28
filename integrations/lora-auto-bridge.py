#!/usr/bin/env python3
"""
Unified Hot-Plug LoRa <-> Vision Master E290 Auto-Bridge Daemon.

Automatically detects & bridges BOTH:
  - Meshtastic USB nodes (RAK4631, Heltec, GAT562, etc.)
  - MeshCore / WhisperOS USB Companion nodes (Heltec V3, T114, etc.)

Features:
  1. Resident HTTP TX/Status API on http://127.0.0.1:8791 (/health, /send) that stays
     alive even when no USB LoRa device is plugged in.
  2. Automatic USB hot-plug & reconnect every ~2.5s: plug in a Meshtastic RAK4631
     or a WhisperOS Heltec V3 and it connects automatically within seconds.
  3. Safe coexistence: ignores silent standalone-UI devices (e.g. T-Deck Ripple)
     until replugged, and backs off cleanly when Chrome WebSerial or PlatformIO
     holds the serial port.

Requirements:
  pip install pyserial meshtastic pypubsub meshcore

Usage:
  python3 integrations/lora-auto-bridge.py --server http://127.0.0.1:8790
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import threading
import time
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Optional

import serial
from serial.tools import list_ports

try:
    from lora_ai_agent import get_active_ai_backend, handle_lora_command
except Exception:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from lora_ai_agent import get_active_ai_backend, handle_lora_command


SKIP_KEYWORDS = ("bluetooth", "debug-console", "wlan", "airpods", "iphone", "beats")

# VID hints to pick the fastest probe order first
MESHTASTIC_FIRST_VIDS = {0x239A, 0x1915}          # RAK4631 / Adafruit nRF52 / Nordic
MESHCORE_FIRST_VIDS = {0x10C4, 0x1A86, 0x0403}    # Silicon Labs CP2102, CH340/CH9102, FTDI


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
            print(f"[AutoBridge] Pushed to E290 ({resp.status}): [{channel}] {sender}: {text}", flush=True)
    except Exception as exc:
        print(f"[AutoBridge] Failed to push to E290: {exc}", file=sys.stderr, flush=True)


def list_candidate_ports(preferred_port: Optional[str] = None) -> list[Any]:
    out = []
    for info in list_ports.comports():
        dev = info.device or ""
        low = f"{dev} {info.description or ''} {info.manufacturer or ''}".lower()
        if any(k in low for k in SKIP_KEYWORDS):
            continue
        if sys.platform == "darwin":
            # Only probe actual USB serial adapters, never Bluetooth audio/SPP ports
            base = os.path.basename(dev).lower()
            if not (base.startswith("cu.usb") or base.startswith("cu.slab") or base.startswith("cu.wch")):
                continue
        if preferred_port and dev != preferred_port:
            continue
        out.append(info)
    return out


def port_signature(info: Any) -> tuple:
    return (info.device, info.vid, info.pid, info.serial_number)


def is_port_busy_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return ("resource busy" in msg) or ("errno 16" in msg) or ("permission denied" in msg) or ("access is denied" in msg)


def raw_peek_meshtastic(port: str, baud: int = 115200) -> str:
    """
    Quick (~1.8s) non-invasive Meshtastic serial probe.
    Sends a minimal ToRadio(want_config_id=1) protobuf frame (0x94 0xC3 0x00 0x02 0x18 0x01)
    and checks whether the device replies with the Meshtastic 0x94 0xC3 framing magic.
    Returns: "yes", "no", or "busy".
    """
    try:
        ser = serial.Serial(port, baud, timeout=0.25)
    except Exception as exc:
        return "busy" if is_port_busy_error(exc) else "no"

    try:
        time.sleep(0.25)
        ser.reset_input_buffer()
        # Wake framing + want_config_id=1
        ser.write(b"\xc3\xc3\xc3\xc3\x94\xc3\x00\x02\x18\x01")
        ser.flush()
        buf = bytearray()
        deadline = time.time() + 1.8
        while time.time() < deadline:
            chunk = ser.read(512)
            if chunk:
                buf.extend(chunk)
                if b"\x94\xc3" in buf:
                    return "yes"
        return "no"
    except Exception as exc:
        return "busy" if is_port_busy_error(exc) else "no"
    finally:
        try:
            ser.close()
        except Exception:
            pass


def raw_peek_meshcore(port: str, baud: int = 115200) -> str:
    """
    Quick (~1.8s) non-invasive MeshCore Companion Serial probe.
    Sends CMD_DEVICE_QUERY v3 frame (0x3C 0x02 0x00 0x16 0x03) and checks for 0x3E response frame.
    Returns: "yes", "no", or "busy".
    """
    try:
        ser = serial.Serial(port, baud, timeout=0.25)
    except Exception as exc:
        return "busy" if is_port_busy_error(exc) else "no"

    try:
        time.sleep(0.25)
        ser.reset_input_buffer()
        # MeshCore serial frame: '<' (0x3C), uint16_le len=2, CMD_DEVICE_QUERY=0x16, app_target_ver=0x03
        frame = b"\x3c\x02\x00\x16\x03"
        ser.write(frame)
        ser.flush()
        buf = bytearray()
        deadline = time.time() + 1.8
        retried = False
        while time.time() < deadline:
            chunk = ser.read(512)
            if chunk:
                buf.extend(chunk)
                if b"\x3e" in buf and len(buf) >= 4:
                    return "yes"
            elif not retried and (deadline - time.time()) < 1.0:
                retried = True
                ser.write(frame)
                ser.flush()
        return "no"
    except Exception as exc:
        return "busy" if is_port_busy_error(exc) else "no"
    finally:
        try:
            ser.close()
        except Exception:
            pass


class BridgeManager:
    def __init__(self, server_url: str, meshcore_ch_idx: int = 0, meshcore_ch_label: str = "WhisperOS",
                 meshtastic_ch_label: str = "Meshtastic", baud: int = 115200) -> None:
        self.server_url = server_url
        self.meshcore_ch_idx = meshcore_ch_idx
        self.meshcore_ch_label = meshcore_ch_label
        self.meshtastic_ch_label = meshtastic_ch_label
        self.baud = baud

        self._lock = threading.Lock()
        self._tx_fn = None
        self.status: dict[str, Any] = {
            "ok": True,
            "connected": False,
            "protocol": "none",
            "port": "",
            "node": "",
            "channel": "",
            "detail": "热插拔待机中",
            "rx_count": 0,
            "tx_count": 0,
            "ai_backend": get_active_ai_backend(),
            "ai_count": 0,
            "updated_at": datetime.now().strftime("%H:%M:%S"),
        }

    def set_connected(self, protocol: str, port: str, node: str, channel: str, detail: str, tx_fn) -> None:
        with self._lock:
            self._tx_fn = tx_fn
            self.status.update(
                {
                    "ok": True,
                    "connected": True,
                    "protocol": protocol,
                    "port": port,
                    "node": node,
                    "channel": channel,
                    "detail": detail,
                    "updated_at": datetime.now().strftime("%H:%M:%S"),
                }
            )

    def set_disconnected(self, detail: str = "热插拔待机中") -> None:
        with self._lock:
            self._tx_fn = None
            self.status.update(
                {
                    "ok": True,
                    "connected": False,
                    "protocol": "none",
                    "port": "",
                    "node": "",
                    "channel": "",
                    "detail": detail,
                    "updated_at": datetime.now().strftime("%H:%M:%S"),
                }
            )

    def bump_rx(self) -> None:
        with self._lock:
            self.status["rx_count"] = int(self.status.get("rx_count", 0)) + 1
            self.status["updated_at"] = datetime.now().strftime("%H:%M:%S")

    def bump_tx(self) -> None:
        with self._lock:
            self.status["tx_count"] = int(self.status.get("tx_count", 0)) + 1
            self.status["updated_at"] = datetime.now().strftime("%H:%M:%S")

    def bump_ai(self) -> None:
        with self._lock:
            self.status["ai_count"] = int(self.status.get("ai_count", 0)) + 1
            self.status["ai_backend"] = get_active_ai_backend()
            self.status["updated_at"] = datetime.now().strftime("%H:%M:%S")

    def dispatch_ai_reply(self, text: str, sender: str, snr: str, self_node: str, send_chunk_fn) -> None:
        def _worker():
            try:
                chunks = handle_lora_command(
                    text=text,
                    sender=sender,
                    snr=snr,
                    server_url=self.server_url,
                    self_node=self_node,
                )
                if not chunks:
                    return
                self.bump_ai()
                print(f"[AutoBridge/AI] Triggered by {sender}: {text!r} -> {len(chunks)} chunk(s)", flush=True)
                for idx, chunk in enumerate(chunks):
                    if idx > 0:
                        time.sleep(2.0)
                    send_chunk_fn(chunk)
                    self.bump_tx()
            except Exception as exc:
                print(f"[AutoBridge/AI] Reply worker error: {exc}", file=sys.stderr, flush=True)

        threading.Thread(target=_worker, daemon=True).start()

    def get_health(self) -> dict[str, Any]:
        with self._lock:
            return dict(self.status)

    def send_text(self, text: str, ch_idx: int = 0) -> tuple[bool, str]:
        with self._lock:
            tx_fn = self._tx_fn
            proto = self.status.get("protocol", "none")
        if not tx_fn:
            return False, "当前未检测到已连接的 LoRa USB 节点（热插拔待机中）"
        try:
            tx_fn(text, ch_idx)
            self.bump_tx()
            return True, f"sent via {proto}"
        except Exception as exc:
            return False, str(exc)

    def run_meshtastic_session(self, port: str) -> None:
        import meshtastic.serial_interface
        from pubsub import pub

        lost_event = threading.Event()
        iface = None
        ch_label = self.meshtastic_ch_label
        node_name = "Meshtastic"

        def on_receive(packet, interface=None):
            try:
                decoded = packet.get("decoded", {})
                text = decoded.get("text")
                if not text:
                    return
                from_id = packet.get("fromId") or str(packet.get("from", "Unknown"))
                sender = from_id
                if interface and getattr(interface, "nodes", None) and from_id in interface.nodes:
                    u = interface.nodes[from_id].get("user", {})
                    sender = u.get("longName") or u.get("shortName") or from_id
                snr_val = packet.get("rxSnr")
                snr_str = f"{snr_val:+.1f} dB" if isinstance(snr_val, (int, float)) else ""
                ch_idx = int(packet.get("channel", 0))
                lbl = ch_label if ch_idx == 0 else f"CH{ch_idx}"
                self.bump_rx()
                post_to_e290(self.server_url, sender, lbl, text, snr_str)
                if iface is not None:
                    self.dispatch_ai_reply(
                        text=text,
                        sender=sender,
                        snr=snr_str,
                        self_node=node_name,
                        send_chunk_fn=lambda chunk, _ch=ch_idx, _lbl=lbl: (
                            iface.sendText(chunk, channelIndex=_ch),
                            post_to_e290(self.server_url, "LoRa-AI", _lbl, chunk, "AI"),
                        ),
                    )
            except Exception as exc:
                print(f"[AutoBridge/Meshtastic] RX parse error: {exc}", file=sys.stderr, flush=True)

        def on_lost(interface=None, topic=None):
            if interface is None or interface == iface:
                lost_event.set()

        pub.subscribe(on_receive, "meshtastic.receive.text")
        pub.subscribe(on_lost, "meshtastic.connection.lost")
        try:
            print(f"[AutoBridge] Connecting Meshtastic on {port}...", flush=True)
            iface = meshtastic.serial_interface.SerialInterface(devPath=port)
            try:
                my_info = iface.getMyNodeInfo() or {}
                user = my_info.get("user", {})
                node_name = user.get("longName") or user.get("shortName") or "Meshtastic"
            except Exception:
                pass
            try:
                chs = getattr(iface.localNode, "channels", None) or []
                if chs and getattr(chs[0].settings, "name", ""):
                    ch_label = chs[0].settings.name
            except Exception:
                pass

            tx_lock = threading.Lock()

            def tx_fn(text: str, ch_idx: int) -> None:
                with tx_lock:
                    iface.sendText(text, channelIndex=ch_idx)
                lbl = ch_label if ch_idx == 0 else f"CH{ch_idx}"
                post_to_e290(self.server_url, "Me (Mac)", lbl, text, "TX")

            self.set_connected("meshtastic", port, node_name, ch_label, f"USB · {ch_label}", tx_fn)
            print(f"[AutoBridge] Meshtastic READY: {node_name} [{ch_label}] on {port}", flush=True)

            while not lost_event.is_set():
                if not os.path.exists(port):
                    print(f"[AutoBridge] Port removed: {port}", flush=True)
                    break
                if getattr(iface, "stream", None) is None:
                    break
                time.sleep(1.0)
        finally:
            try:
                pub.unsubscribe(on_receive, "meshtastic.receive.text")
            except Exception:
                pass
            try:
                pub.unsubscribe(on_lost, "meshtastic.connection.lost")
            except Exception:
                pass
            if iface is not None:
                try:
                    iface.close()
                except Exception:
                    pass
            self.set_disconnected()
            print(f"[AutoBridge] Meshtastic session closed ({port})", flush=True)

    def run_meshcore_session(self, port: str) -> None:
        asyncio.run(self._meshcore_async(port))

    async def _meshcore_async(self, port: str) -> None:
        from meshcore import MeshCore, EventType

        loop = asyncio.get_running_loop()
        mc = None
        seen_msgs: set[tuple] = set()
        contacts_by_prefix: dict[str, str] = {}
        contacts_obj_by_prefix: dict[str, dict] = {}
        node_name = "WhisperOS"

        def _handle_payload(payload: dict, is_channel: bool) -> None:
            if not isinstance(payload, dict):
                return
            text = str(payload.get("text") or "").strip()
            if not text:
                return
            ts = payload.get("sender_timestamp") or int(time.time())
            sig = (ts, text, is_channel, payload.get("channel_idx"))
            if sig in seen_msgs:
                return
            seen_msgs.add(sig)
            if len(seen_msgs) > 200:
                seen_msgs.clear()

            snr = payload.get("SNR") or payload.get("snr")
            snr_str = f"{float(snr):+.1f} dB" if isinstance(snr, (int, float)) else ""

            ch_idx = self.meshcore_ch_idx
            dm_pref = ""
            if is_channel:
                ch_idx = int(payload.get("channel_idx", 0))
                sender = str(payload.get("sender_name") or "").strip()
                if not sender and ": " in text:
                    head, rest = text.split(": ", 1)
                    if 0 < len(head) <= 28:
                        sender, text = head.strip(), rest.strip()
                if not sender:
                    sender = "MeshCore"
                ch_name = self.meshcore_ch_label if ch_idx == self.meshcore_ch_idx else f"CH{ch_idx}"
            else:
                dm_pref = str(payload.get("pubkey_prefix") or "")
                sender = contacts_by_prefix.get(dm_pref) or (dm_pref[:8] if dm_pref else "DM")
                ch_name = "DM"

            self.bump_rx()
            threading.Thread(
                target=post_to_e290,
                args=(self.server_url, sender, ch_name, text, snr_str),
                daemon=True,
            ).start()

            if mc is not None:
                def _send_mc_chunk(chunk: str, _is_ch=is_channel, _ch=ch_idx, _pref=dm_pref, _lbl=ch_name):
                    if _is_ch or not _pref:
                        fut = asyncio.run_coroutine_threadsafe(mc.commands.send_chan_msg(_ch, chunk), loop)
                    else:
                        dst = contacts_obj_by_prefix.get(_pref) or _pref
                        fut = asyncio.run_coroutine_threadsafe(mc.commands.send_msg(dst, chunk), loop)
                    fut.result(timeout=8)
                    post_to_e290(self.server_url, "LoRa-AI", _lbl, chunk, "AI")

                self.dispatch_ai_reply(
                    text=text,
                    sender=sender,
                    snr=snr_str,
                    self_node=node_name,
                    send_chunk_fn=_send_mc_chunk,
                )

        try:
            print(f"[AutoBridge] Connecting MeshCore/WhisperOS on {port}...", flush=True)
            mc = await asyncio.wait_for(MeshCore.create_serial(port, self.baud), timeout=5)
            info = await asyncio.wait_for(mc.commands.send_appstart(), timeout=4)
            p = info.payload if isinstance(info.payload, dict) else {}
            if "radio_freq" not in p:
                raise RuntimeError("Not a MeshCore Companion node")

            await mc.commands.set_time(int(time.time()))
            node_name = str(p.get("name") or "WhisperOS")
            freq = p.get("radio_freq", "?")
            bw = p.get("radio_bw", "?")
            sf = p.get("radio_sf", "?")
            detail = f"{freq} MHz · BW{bw} · SF{sf}"

            try:
                ct = await asyncio.wait_for(mc.commands.get_contacts(), timeout=3)
                if ct and isinstance(ct.payload, dict):
                    for k, v in ct.payload.items():
                        nm = str(v.get("adv_name") or "").strip()
                        pref12 = str(k)[:12]
                        if nm:
                            contacts_by_prefix[pref12] = nm
                        if isinstance(v, dict):
                            contacts_obj_by_prefix[pref12] = v
            except Exception:
                pass

            def on_chan(event):
                _handle_payload(event.payload, True)

            def on_dm(event):
                _handle_payload(event.payload, False)

            mc.subscribe(EventType.CHANNEL_MSG_RECV, on_chan)
            mc.subscribe(EventType.CONTACT_MSG_RECV, on_dm)
            await mc.start_auto_message_fetching()

            def tx_fn(text: str, ch_idx: int) -> None:
                target_ch = ch_idx if ch_idx >= 0 else self.meshcore_ch_idx
                fut = asyncio.run_coroutine_threadsafe(mc.commands.send_chan_msg(target_ch, text), loop)
                res = fut.result(timeout=6)
                if res and res.type == EventType.ERROR:
                    raise RuntimeError(f"MeshCore TX error: {res.payload}")
                lbl = self.meshcore_ch_label if target_ch == self.meshcore_ch_idx else f"CH{target_ch}"
                post_to_e290(self.server_url, "Me (Mac)", lbl, text, "TX")

            self.set_connected("meshcore", port, node_name, self.meshcore_ch_label, detail, tx_fn)
            print(f"[AutoBridge] MeshCore READY: {node_name} ({detail}) on {port}", flush=True)

            # Drain any queued messages & poll gently every 2s + detect USB unplug
            while True:
                if not os.path.exists(port):
                    print(f"[AutoBridge] Port removed: {port}", flush=True)
                    break
                if not getattr(mc, "is_connected", True):
                    break
                try:
                    ev = await asyncio.wait_for(mc.commands.get_msg(), timeout=2.5)
                    if ev:
                        if ev.type == EventType.CHANNEL_MSG_RECV:
                            _handle_payload(ev.payload, True)
                            continue
                        if ev.type == EventType.CONTACT_MSG_RECV:
                            _handle_payload(ev.payload, False)
                            continue
                except asyncio.TimeoutError:
                    pass
                except Exception as exc:
                    print(f"[AutoBridge/MeshCore] Connection error: {exc}", file=sys.stderr, flush=True)
                    break
                await asyncio.sleep(2.0)
        finally:
            if mc is not None:
                try:
                    await mc.disconnect()
                except Exception:
                    pass
            self.set_disconnected()
            print(f"[AutoBridge] MeshCore session closed ({port})", flush=True)


def start_http_server(manager: BridgeManager, listen_port: int) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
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
                self._json(200, manager.get_health())
                return
            self._json(404, {"ok": False, "error": "Not found"})

        def do_POST(self):
            if self.path == "/ai":
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length) if length > 0 else b"{}"
                try:
                    body = json.loads(raw.decode("utf-8"))
                    text = str(body.get("text") or "").strip()
                    sender = str(body.get("sender") or "HTTP-Test").strip()
                except Exception as exc:
                    self._json(400, {"ok": False, "error": str(exc)})
                    return
                chunks = handle_lora_command(
                    text=text,
                    sender=sender,
                    snr="LOCAL",
                    server_url=manager.server_url,
                    skip_dedup=True,
                )
                self._json(200, {"ok": True, "backend": get_active_ai_backend(), "chunks": chunks})
                return
            if self.path != "/send":
                self._json(404, {"ok": False, "error": "Not found"})
                return
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                body = json.loads(raw.decode("utf-8"))
                text = str(body.get("text") or "").strip()
                ch_idx = int(body.get("channelIndex", 0))
            except Exception as exc:
                self._json(400, {"ok": False, "error": str(exc)})
                return
            if not text:
                self._json(400, {"ok": False, "error": "empty text"})
                return
            ok, msg = manager.send_text(text, ch_idx)
            self._json(200 if ok else 503, {"ok": ok, "detail": msg, "error": "" if ok else msg})

    srv = ThreadingHTTPServer(("127.0.0.1", listen_port), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print(f"[AutoBridge] Resident API listening at http://127.0.0.1:{listen_port} (/health, /send)", flush=True)
    return srv


def probe_port(info: Any, baud: int) -> str:
    """Returns 'meshtastic', 'meshcore', 'busy', or 'none'."""
    port = info.device
    vid = info.vid or 0
    order = ("meshtastic", "meshcore") if vid in MESHTASTIC_FIRST_VIDS else ("meshcore", "meshtastic")

    for proto in order:
        if proto == "meshcore":
            res = raw_peek_meshcore(port, baud)
            if res == "yes":
                return "meshcore"
            if res == "busy":
                return "busy"
        else:
            res = raw_peek_meshtastic(port, baud)
            if res == "yes":
                return "meshtastic"
            if res == "busy":
                return "busy"
    return "none"


def main() -> None:
    ap = argparse.ArgumentParser(description="Hot-plug Meshtastic + MeshCore/WhisperOS auto-bridge for E290")
    ap.add_argument("--server", default="http://127.0.0.1:8790", help="E290 server URL")
    ap.add_argument("--listen-port", type=int, default=8791, help="Local TX/status HTTP port")
    ap.add_argument("--port", default="", help="Optional fixed serial port (empty = auto hot-plug)")
    ap.add_argument("--baud", type=int, default=115200, help="Serial baud rate")
    ap.add_argument("--meshcore-channel", default="WhisperOS", help="Channel label for MeshCore ch0")
    ap.add_argument("--meshcore-channel-idx", type=int, default=0, help="MeshCore default channel index")
    ap.add_argument("--meshtastic-channel", default="Meshtastic", help="Fallback label for Meshtastic ch0")
    args = ap.parse_args()

    manager = BridgeManager(
        server_url=args.server,
        meshcore_ch_idx=args.meshcore_channel_idx,
        meshcore_ch_label=args.meshcore_channel,
        meshtastic_ch_label=args.meshtastic_channel,
        baud=args.baud,
    )
    start_http_server(manager, args.listen_port)

    # Remember silent / non-companion ports (like T-Deck Ripple) until unplugged
    # Also track newly-seen ports briefly so ESP32/nRF52 finish booting before probing
    ignored_sigs: set[tuple] = set()
    first_seen: dict[tuple, float] = {}
    busy_logged: set[str] = set()

    print("[AutoBridge] Hot-plug watcher started (Meshtastic + MeshCore/WhisperOS)...", flush=True)
    while True:
        try:
            ports = list_candidate_ports(args.port or None)
            present_sigs = {port_signature(p) for p in ports}
            # Clear ignored/first_seen cache for ports that were physically unplugged
            ignored_sigs.intersection_update(present_sigs)
            for s in list(first_seen.keys()):
                if s not in present_sigs:
                    del first_seen[s]
            present_devs = {p.device for p in ports}
            busy_logged.intersection_update(present_devs)

            now = time.time()
            for info in ports:
                sig = port_signature(info)
                if sig in ignored_sigs:
                    continue
                if sig not in first_seen:
                    first_seen[sig] = now
                    # Give freshly plugged USB boards ~1.5s to finish booting before probing
                    continue
                if (now - first_seen[sig]) < 1.5:
                    continue
                res = probe_port(info, args.baud)
                if res == "busy":
                    if info.device not in busy_logged:
                        print(f"[AutoBridge] Port busy ({info.device}), backing off politely...", flush=True)
                        busy_logged.add(info.device)
                    continue
                busy_logged.discard(info.device)

                if res == "meshtastic":
                    try:
                        manager.run_meshtastic_session(info.device)
                    except Exception as exc:
                        print(f"[AutoBridge] Meshtastic session error on {info.device}: {exc}", file=sys.stderr, flush=True)
                        time.sleep(2.0)
                    break
                elif res == "meshcore":
                    try:
                        manager.run_meshcore_session(info.device)
                    except Exception as exc:
                        print(f"[AutoBridge] MeshCore session error on {info.device}: {exc}", file=sys.stderr, flush=True)
                        time.sleep(2.0)
                    break
                else:
                    print(f"[AutoBridge] Ignoring non-companion USB serial {info.device} ({info.description}) until replugged", flush=True)
                    ignored_sigs.add(sig)
        except KeyboardInterrupt:
            print("\n[AutoBridge] Stopped by user.", flush=True)
            break
        except Exception as exc:
            print(f"[AutoBridge] Watcher error: {exc}", file=sys.stderr, flush=True)
        time.sleep(2.5)


if __name__ == "__main__":
    main()
