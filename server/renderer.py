"""
E290 296x128 Monochrome E-Ink Rendering Engine.

Bit packing convention (matches Adafruit-GFX drawBitmap(0, 0, buf, 296, 128, BLACK, WHITE)):
  - Row-major, 37 bytes per row (296 / 8), 128 rows => 4736 bytes total.
  - MSB (0x80) is the leftmost pixel in each 8-pixel byte.
  - Bit = 1 => BLACK ink pixel
  - Bit = 0 => WHITE paper background
"""

from __future__ import annotations

import hashlib
import os
from datetime import datetime
from typing import Iterable, Optional

from PIL import Image, ImageDraw, ImageFont, ImageOps

WIDTH = 296
HEIGHT = 128
FRAME_BYTES = (WIDTH // 8) * HEIGHT  # 4736 bytes

FONT_CANDIDATES = [
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/System/Library/Fonts/STHeiti Light.ttc",
    "/Library/Fonts/AdobeHeitiStd-Regular.otf",
    "/System/Library/Fonts/Supplemental/Songti.ttc",
    # Linux / Docker CJK & Latin fallbacks
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]

BOLD_FONT_CANDIDATES = [
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/Library/Fonts/AdobeFanHeitiStd-Bold.otf",
    "/System/Library/Fonts/STHeiti Light.ttc",
    # Linux / Docker CJK & Latin bold fallbacks
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]

WEEKDAYS_ZH = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]


def _load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = BOLD_FONT_CANDIDATES if bold else FONT_CANDIDATES
    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                continue
    return ImageFont.load_default()


def _text_width(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont) -> int:
    bbox = draw.textbbox((0, 0), text, font=font)
    return int(bbox[2] - bbox[0])


def _truncate(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont, max_width: int) -> str:
    if _text_width(draw, text, font) <= max_width:
        return text
    ellipsis = "…"
    out = text
    while out and _text_width(draw, out + ellipsis, font) > max_width:
        out = out[:-1]
    return out + ellipsis


def _wrap_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.ImageFont,
    max_width: int,
    max_lines: int,
) -> list[str]:
    lines: list[str] = []
    paragraphs = text.replace("\r\n", "\n").split("\n")
    for para in paragraphs:
        if not para:
            lines.append("")
            if len(lines) >= max_lines:
                break
            continue
        cur = ""
        for ch in para:
            candidate = cur + ch
            if _text_width(draw, candidate, font) <= max_width:
                cur = candidate
            else:
                if cur:
                    lines.append(cur)
                cur = ch
                if len(lines) >= max_lines:
                    break
        if len(lines) >= max_lines:
            break
        if cur:
            lines.append(cur)
        if len(lines) >= max_lines:
            break

    if len(lines) > max_lines:
        lines = lines[:max_lines]
    # Ellipsize last line if source text overflowed
    joined_len = sum(len(x) for x in lines)
    raw_len = len(text.replace("\r\n", "\n").replace("\n", ""))
    if lines and raw_len > joined_len:
        lines[-1] = _truncate(draw, lines[-1], font, max_width)
    return lines


def _draw_battery(draw: ImageDraw.ImageDraw, x: int, y: int, pct: Optional[int], inverted: bool = False) -> None:
    if pct is None:
        return
    pct = max(0, min(100, int(pct)))
    fg = 255 if inverted else 0
    bg = 0 if inverted else 255
    # 18x9 battery body + 2x5 nub
    draw.rectangle([x, y, x + 17, y + 8], outline=fg, fill=bg)
    draw.rectangle([x + 18, y + 2, x + 19, y + 6], fill=fg)
    fill_w = int(round((pct / 100.0) * 14))
    if fill_w > 0:
        draw.rectangle([x + 2, y + 2, x + 1 + fill_w, y + 6], fill=fg)


def _new_canvas() -> tuple[Image.Image, ImageDraw.ImageDraw]:
    # Work in 8-bit grayscale (255=white, 0=black) then threshold crisply
    img = Image.new("L", (WIDTH, HEIGHT), 255)
    draw = ImageDraw.Draw(img)
    return img, draw


def to_mono_image(img: Image.Image, dither: bool = False, threshold: int = 135) -> Image.Image:
    gray = img.convert("L")
    if gray.size != (WIDTH, HEIGHT):
        gray = ImageOps.fit(gray, (WIDTH, HEIGHT), method=Image.Resampling.LANCZOS)
    if dither:
        return gray.convert("1", dither=Image.Dither.FLOYDSTEINBERG)
    return gray.point(lambda p: 255 if p >= threshold else 0, mode="1")


def pack_e290_frame(mono_img: Image.Image, rotate_180: bool = True) -> bytes:
    """Pack a 296x128 1-bit PIL image into 4736 bytes (bit=1 -> BLACK)."""
    if mono_img.mode != "1":
        mono_img = to_mono_image(mono_img)
    if mono_img.size != (WIDTH, HEIGHT):
        mono_img = mono_img.resize((WIDTH, HEIGHT))
    if rotate_180:
        mono_img = mono_img.rotate(180)
    px = mono_img.load()
    buf = bytearray(FRAME_BYTES)
    idx = 0
    for y in range(HEIGHT):
        for bx in range(WIDTH // 8):
            byte_val = 0
            base_x = bx * 8
            for bit in range(8):
                # PIL mode "1": 0 = black, 255 = white
                if px[base_x + bit, y] == 0:
                    byte_val |= (0x80 >> bit)
            buf[idx] = byte_val
            idx += 1
    return bytes(buf)


def frame_hash(frame_bytes: bytes) -> str:
    return hashlib.sha256(frame_bytes).hexdigest()[:16]


def render_agy(
    title: str = "ANTIGRAVITY",
    status: str = "READY",
    body: str = "E290 无线桌面副屏已就绪",
    footer: str = "",
    battery_pct: Optional[int] = None,
) -> Image.Image:
    img, draw = _new_canvas()
    f_hdr = _load_font(12, bold=True)
    f_status = _load_font(11, bold=True)
    f_body = _load_font(15, bold=False)
    f_foot = _load_font(11, bold=False)

    # Top black header bar
    draw.rectangle([0, 0, WIDTH - 1, 22], fill=0)
    hdr_text = f"◆ {title.strip() or 'ANTIGRAVITY'}"
    draw.text((6, 4), _truncate(draw, hdr_text, f_hdr, 170), fill=255, font=f_hdr)

    # Right side of header: status pill + time
    now_str = datetime.now().strftime("%H:%M")
    right_x = WIDTH - 6
    if battery_pct is not None:
        right_x -= 22
        _draw_battery(draw, right_x + 2, 7, battery_pct, inverted=True)
        right_x -= 4

    time_w = _text_width(draw, now_str, f_status)
    right_x -= time_w
    draw.text((right_x, 5), now_str, fill=255, font=f_status)

    if status:
        st = status.strip().upper()
        st_w = _text_width(draw, st, f_status)
        pill_x2 = right_x - 6
        pill_x1 = pill_x2 - st_w - 8
        draw.rounded_rectangle([pill_x1, 3, pill_x2, 19], radius=3, fill=255)
        draw.text((pill_x1 + 4, 4), st, fill=0, font=f_status)

    # Body text (up to 4 crisp lines)
    lines = _wrap_text(draw, body or "", f_body, max_width=WIDTH - 16, max_lines=4)
    y = 29
    for line in lines:
        draw.text((8, y), line, fill=0, font=f_body)
        y += 20

    # Footer
    draw.line([(6, 111), (WIDTH - 7, 111)], fill=0, width=1)
    if not footer:
        now = datetime.now()
        wd = WEEKDAYS_ZH[now.weekday()]
        bat_txt = f"  电量 {battery_pct}%" if battery_pct is not None else ""
        footer = f"{now.strftime('%m/%d')} {wd}{bat_txt}"
    draw.text((8, 114), _truncate(draw, footer, f_foot, WIDTH - 16), fill=0, font=f_foot)

    return to_mono_image(img, dither=False)


def render_daily(
    events: list[dict],
    weather: Optional[dict] = None,
    battery_pct: Optional[int] = None,
    note: str = "",
) -> Image.Image:
    img, draw = _new_canvas()
    now = datetime.now()
    wd = WEEKDAYS_ZH[now.weekday()]

    f_day = _load_font(26, bold=True)
    f_sub = _load_font(12, bold=True)
    f_small = _load_font(11, bold=False)
    f_evt = _load_font(12, bold=False)
    f_hdr = _load_font(12, bold=True)

    # Left panel (x: 0..98): Date + Weather + Battery
    draw.rectangle([0, 0, 98, 22], fill=0)
    draw.text((6, 4), f"{now.strftime('%Y-%m')} {wd}", fill=255, font=f_hdr)

    day_str = now.strftime("%m/%d")
    draw.text((8, 28), day_str, fill=0, font=f_day)

    # Weather section
    draw.line([(6, 63), (92, 63)], fill=0, width=1)
    if weather and weather.get("temp") is not None:
        city = weather.get("city", "")
        temp_str = f"{weather['temp']}°C"
        cond = weather.get("cond", "")
        draw.text((8, 68), temp_str, fill=0, font=_load_font(16, bold=True))
        draw.text((8, 88), _truncate(draw, f"{city} {cond}".strip(), f_small, 86), fill=0, font=f_small)
    else:
        draw.text((8, 72), "天气离线", fill=0, font=f_sub)
        draw.text((8, 88), now.strftime("%H:%M 同步"), fill=0, font=f_small)

    # Bottom left battery / sync time
    if battery_pct is not None:
        _draw_battery(draw, 8, 112, battery_pct, inverted=False)
        draw.text((32, 110), f"{battery_pct}%  {now.strftime('%H:%M')}", fill=0, font=f_small)
    else:
        draw.text((8, 110), f"更新 {now.strftime('%H:%M')}", fill=0, font=f_small)

    # Vertical divider
    draw.line([(98, 0), (98, HEIGHT - 1)], fill=0, width=2)

    # Right panel (x: 102..295): Apple Calendar Events
    draw.rectangle([99, 0, WIDTH - 1, 22], fill=0)
    hdr_right = "今日日程 · Apple Calendar"
    draw.text((105, 4), hdr_right, fill=255, font=f_hdr)

    if events:
        y = 28
        for ev in events[:4]:
            t_str = ev.get("time", "")
            title = ev.get("title", "")
            prefix = f"{t_str} " if t_str else "• "
            line = _truncate(draw, prefix + title, f_evt, WIDTH - 110)
            draw.text((105, y), line, fill=0, font=f_evt)
            y += 22
            if y < 108:
                draw.line([(105, y - 4), (WIDTH - 8, y - 4)], fill=0, width=1)
    else:
        draw.text((108, 46), "今明两天暂无日程", fill=0, font=_load_font(14, bold=True))
        sub_msg = note or "随时在 Antigravity 说一句推上屏"
        draw.text((108, 70), _truncate(draw, sub_msg, f_small, WIDTH - 116), fill=0, font=f_small)

    if note and events:
        draw.text((105, 112), _truncate(draw, note, f_small, WIDTH - 112), fill=0, font=f_small)

    return to_mono_image(img, dither=False)


def render_todo(
    title: str = "今日待办",
    items: Iterable[str] = (),
    battery_pct: Optional[int] = None,
) -> Image.Image:
    img, draw = _new_canvas()
    f_hdr = _load_font(12, bold=True)
    f_item = _load_font(13, bold=False)

    item_list = list(items)
    done_cnt = sum(1 for x in item_list if x.strip().startswith(("[x]", "[X]", "✓", "☑")))

    draw.rectangle([0, 0, WIDTH - 1, 22], fill=0)
    draw.text((8, 4), _truncate(draw, f"☑ {title}", f_hdr, 200), fill=255, font=f_hdr)
    right_txt = f"{done_cnt}/{len(item_list)}"
    rw = _text_width(draw, right_txt, f_hdr)
    draw.text((WIDTH - rw - 8, 4), right_txt, fill=255, font=f_hdr)

    # Use 2 columns if > 4 items, else 1 clean column
    if len(item_list) <= 4:
        y = 30
        for raw in item_list[:4]:
            s = raw.strip()
            checked = s.startswith(("[x]", "[X]", "✓", "☑"))
            label = s[3:].strip() if s.startswith(("[x]", "[X]", "[ ]")) else s.lstrip("✓☑☐ ").strip()
            # Checkbox
            draw.rectangle([10, y + 2, 20, y + 12], outline=0, fill=0 if checked else 255)
            if checked:
                draw.line([(12, y + 7), (14, y + 10), (18, y + 4)], fill=255, width=1)
            draw.text((26, y), _truncate(draw, label, f_item, WIDTH - 34), fill=0, font=f_item)
            y += 23
    else:
        f_item_sm = _load_font(12, bold=False)
        col_w = (WIDTH - 20) // 2
        for idx, raw in enumerate(item_list[:8]):
            col = idx // 4
            row = idx % 4
            x = 8 + col * (col_w + 6)
            y = 30 + row * 23
            s = raw.strip()
            checked = s.startswith(("[x]", "[X]", "✓", "☑"))
            label = s[3:].strip() if s.startswith(("[x]", "[X]", "[ ]")) else s.lstrip("✓☑☐ ").strip()
            draw.rectangle([x, y + 2, x + 9, y + 11], outline=0, fill=0 if checked else 255)
            draw.text((x + 14, y), _truncate(draw, label, f_item_sm, col_w - 16), fill=0, font=f_item_sm)

    if battery_pct is not None:
        _draw_battery(draw, WIDTH - 26, 114, battery_pct, inverted=False)

    return to_mono_image(img, dither=False)


def render_card(
    title: str = "露营应急 470",
    lines: Iterable[str] = (),
    badge: str = "",
) -> Image.Image:
    img, draw = _new_canvas()
    # Double crisp frame
    draw.rectangle([2, 2, WIDTH - 3, HEIGHT - 3], outline=0, width=2)
    draw.rectangle([6, 6, WIDTH - 7, HEIGHT - 7], outline=0, width=1)

    f_title = _load_font(20, bold=True)
    f_line = _load_font(14, bold=False)
    f_badge = _load_font(11, bold=True)

    # Centered title
    t_str = _truncate(draw, title, f_title, WIDTH - 28)
    tw = _text_width(draw, t_str, f_title)
    draw.text(((WIDTH - tw) // 2, 14), t_str, fill=0, font=f_title)
    draw.line([(16, 42), (WIDTH - 17, 42)], fill=0, width=1)

    y = 50
    for ln in list(lines)[:3]:
        s = _truncate(draw, str(ln), f_line, WIDTH - 28)
        lw = _text_width(draw, s, f_line)
        draw.text(((WIDTH - lw) // 2, y), s, fill=0, font=f_line)
        y += 22

    if badge:
        bw = _text_width(draw, badge, f_badge)
        draw.rectangle([WIDTH - bw - 20, 8, WIDTH - 8, 24], fill=0)
        draw.text((WIDTH - bw - 14, 10), badge, fill=255, font=f_badge)

    return to_mono_image(img, dither=False)


def render_mail(
    messages: list[dict],
    unread_total: int = 0,
    source: str = "",
    error: Optional[str] = None,
    battery_pct: Optional[int] = None,
    page: int = 0,
    total_pages: int = 1,
) -> Image.Image:
    img, draw = _new_canvas()
    f_hdr = _load_font(12, bold=True)
    f_sender = _load_font(12, bold=True)
    f_subj = _load_font(12, bold=False)
    f_small = _load_font(10, bold=False)

    # Top black bar
    draw.rectangle([0, 0, WIDTH - 1, 22], fill=0)
    draw.rectangle([6, 6, 18, 15], outline=255, fill=0)
    draw.line([(6, 6), (12, 11), (18, 6)], fill=255, width=1)
    page_tag = f" {page + 1}/{total_pages}" if total_pages > 1 else ""
    hdr_left = f"未读邮件 ({unread_total}){page_tag}"
    draw.text((23, 4), _truncate(draw, hdr_left, f_hdr, 195), fill=255, font=f_hdr)

    now_str = datetime.now().strftime("%H:%M")
    right_x = WIDTH - 6
    if battery_pct is not None:
        right_x -= 22
        _draw_battery(draw, right_x + 2, 7, battery_pct, inverted=True)
        right_x -= 4
    tw = _text_width(draw, now_str, _load_font(11, bold=False))
    draw.text((right_x - tw, 5), now_str, fill=255, font=_load_font(11, bold=False))

    if error and not messages:
        draw.text((10, 38), "尚未连接邮箱 / 需授权", fill=0, font=_load_font(14, bold=True))
        draw.text((10, 62), "可在网页控制台配置 IMAP 授权码", fill=0, font=f_subj)
        draw.text((10, 82), "或确保 Mac「邮件」App 已登录账号", fill=0, font=f_subj)
        draw.text((10, 106), _truncate(draw, f"详情: {error}", f_small, WIDTH - 20), fill=0, font=f_small)
    elif not messages:
        draw.text((10, 46), "收件箱已清空 · 暂无未读邮件", fill=0, font=_load_font(14, bold=True))
        src_label = "IMAP" if source == "imap" else "Apple Mail"
        draw.text((10, 72), f"数据源: {src_label}  ·  同步时间 {now_str}", fill=0, font=f_small)
    else:
        y = 25
        for idx, m in enumerate(messages[:4]):
            num = page * 4 + idx + 1
            sdr = _truncate(draw, f"{num}.{m.get('sender', '未知')}", f_sender, 86)
            sw = _text_width(draw, sdr, f_sender)
            draw.text((6, y), sdr, fill=0, font=f_sender)
            subj = _truncate(draw, m.get("subject", ""), f_subj, WIDTH - sw - 18)
            draw.text((11 + sw, y), subj, fill=0, font=f_subj)
            y += 22
            if idx < 3:
                draw.line([(6, y - 3), (WIDTH - 7, y - 3)], fill=0, width=1)
        # Compact bottom hint
        draw.line([(6, 113), (WIDTH - 7, 113)], fill=0, width=1)
        draw.text((6, 115), "C:切页面   P:展开正文 / 翻页", fill=0, font=f_small)

    return to_mono_image(img, dither=False)


def render_mail_detail(
    msg: dict,
    body_text: str,
    index: int = 0,
    total: int = 1,
    battery_pct: Optional[int] = None,
) -> Image.Image:
    img, draw = _new_canvas()
    f_hdr = _load_font(12, bold=True)
    f_subj = _load_font(13, bold=True)
    f_body = _load_font(12, bold=False)
    f_small = _load_font(10, bold=False)

    # Top black bar: sender + index
    draw.rectangle([0, 0, WIDTH - 1, 22], fill=0)
    hdr_left = f"{msg.get('sender', '未知')}  ({index + 1}/{total})"
    draw.text((6, 4), _truncate(draw, hdr_left, f_hdr, 200), fill=255, font=f_hdr)

    date_str = msg.get("date") or datetime.now().strftime("%H:%M")
    right_x = WIDTH - 6
    if battery_pct is not None:
        right_x -= 22
        _draw_battery(draw, right_x + 2, 7, battery_pct, inverted=True)
        right_x -= 4
    dw = _text_width(draw, date_str, f_small)
    draw.text((right_x - dw, 6), date_str, fill=255, font=f_small)

    # Subject line
    subj = _truncate(draw, msg.get("subject", "(无主题)"), f_subj, WIDTH - 12)
    draw.text((6, 25), subj, fill=0, font=f_subj)
    draw.line([(6, 42), (WIDTH - 7, 42)], fill=0, width=1)

    # Body snippet (4 lines)
    lines = _wrap_text(draw, body_text or "", f_body, max_width=WIDTH - 12, max_lines=4)
    y = 46
    for ln in lines:
        draw.text((6, y), ln, fill=0, font=f_body)
        y += 16

    # Footer hint
    draw.line([(6, 113), (WIDTH - 7, 113)], fill=0, width=1)
    draw.text((6, 115), "C:返回列表   P:下一封 / 下一页", fill=0, font=f_small)
    return to_mono_image(img, dither=False)


def render_github(
    repo: str = "leo27315/vision-master-e290-display",
    stats: Optional[dict] = None,
    battery_pct: Optional[int] = None,
) -> Image.Image:
    img, draw = _new_canvas()
    f_hdr = _load_font(12, bold=True)
    f_big = _load_font(34, bold=True)
    f_med = _load_font(13, bold=True)
    f_sm = _load_font(11, bold=False)
    f_xs = _load_font(10, bold=False)

    # Top black header bar
    draw.rectangle([0, 0, WIDTH - 1, 22], fill=0)
    draw.text((8, 4), "★ GITHUB LIVE", fill=255, font=f_hdr)
    now_str = datetime.now().strftime("%H:%M")
    right_x = WIDTH - 6
    if battery_pct is not None:
        right_x -= 22
        _draw_battery(draw, right_x + 2, 7, battery_pct, inverted=True)
        right_x -= 4
    tw = _text_width(draw, now_str, f_sm)
    draw.text((right_x - tw, 5), now_str, fill=255, font=f_sm)

    st = stats or {}
    stars = st.get("stars")
    forks = st.get("forks", 0)
    issues = st.get("issues", 0)
    watchers = st.get("watchers", 0)
    err = st.get("error")

    def _fmt(n: int) -> str:
        if n >= 10000:
            return f"{n / 1000:.1f}k"
        if n >= 1000:
            return f"{n / 1000:.2f}k"
        return str(n)

    # Left Hero Star Box (x: 0..136)
    if stars is not None:
        star_txt = _fmt(int(stars))
        sw = _text_width(draw, star_txt, f_big)
        draw.text((max(8, (136 - sw) // 2), 34), star_txt, fill=0, font=f_big)
        sub_lbl = "★ STARS"
        lw = _text_width(draw, sub_lbl, f_med)
        draw.text((max(8, (136 - lw) // 2), 78), sub_lbl, fill=0, font=f_med)
    else:
        draw.text((12, 46), "Syncing...", fill=0, font=_load_font(16, bold=True))
        if err:
            draw.text((12, 72), _truncate(draw, str(err), f_xs, 120), fill=0, font=f_xs)

    # Vertical divider
    draw.line([(138, 22), (138, 110)], fill=0, width=2)

    # Right Repo & Metrics Panel (x: 146..290)
    parts = (repo or "").split("/", 1)
    owner = parts[0] if len(parts) == 2 else ""
    name = parts[1] if len(parts) == 2 else repo
    if owner:
        draw.text((146, 28), _truncate(draw, owner + "/", f_xs, 144), fill=0, font=f_xs)
    draw.text((146, 42), _truncate(draw, name or "repo", f_med, 144), fill=0, font=f_med)
    draw.line([(146, 61), (WIDTH - 8, 61)], fill=0, width=1)

    draw.text((146, 66), f"Forks:  {forks}", fill=0, font=f_sm)
    draw.text((146, 81), f"Issues: {issues}", fill=0, font=f_sm)
    draw.text((146, 96), f"Watch:  {watchers}", fill=0, font=f_sm)

    # Footer
    draw.line([(6, 111), (WIDTH - 7, 111)], fill=0, width=1)
    draw.text((8, 114), "C:切页面   P:刷新 Star 数据", fill=0, font=f_xs)
    return to_mono_image(img, dither=False)


def render_pomodoro(
    pomo: Optional[dict] = None,
    battery_pct: Optional[int] = None,
) -> Image.Image:
    img, draw = _new_canvas()
    f_hdr = _load_font(12, bold=True)
    f_big = _load_font(40, bold=True)
    f_med = _load_font(13, bold=True)
    f_sm = _load_font(11, bold=False)
    f_xs = _load_font(10, bold=False)

    p = pomo or {}
    state = str(p.get("state", "idle")).upper()
    phase = str(p.get("phase", "focus")).upper()
    duration = max(60, int(p.get("duration_sec", 1500)))
    rem = max(0, int(p.get("remaining_sec", duration)))
    sessions = int(p.get("sessions", 0))
    label = str(p.get("label") or ("专注中" if phase == "FOCUS" else "休息中"))

    # Top header bar with crisp vector clock icon
    draw.rectangle([0, 0, WIDTH - 1, 22], fill=0)
    draw.ellipse([7, 5, 17, 15], outline=255, width=1)
    draw.line([(12, 10), (12, 7)], fill=255, width=1)
    draw.line([(12, 10), (15, 10)], fill=255, width=1)
    draw.text((22, 4), "POMODORO", fill=255, font=f_hdr)

    badge = "DONE!" if rem == 0 and state != "IDLE" else (state if state != "IDLE" else phase)
    now_str = datetime.now().strftime("%H:%M")
    right_x = WIDTH - 6
    if battery_pct is not None:
        right_x -= 22
        _draw_battery(draw, right_x + 2, 7, battery_pct, inverted=True)
        right_x -= 4
    tw = _text_width(draw, now_str, f_sm)
    right_x -= tw
    draw.text((right_x, 5), now_str, fill=255, font=f_sm)

    bw = _text_width(draw, badge, f_sm)
    px2 = right_x - 6
    px1 = px2 - bw - 8
    draw.rounded_rectangle([px1, 3, px2, 19], radius=3, fill=255)
    draw.text((px1 + 4, 4), badge, fill=0, font=f_sm)

    # Big countdown MM:SS
    mm, ss = divmod(rem, 60)
    clock_str = f"{mm:02d}:{ss:02d}"
    draw.text((12, 30), clock_str, fill=0, font=f_big)

    # Right info block
    draw.text((168, 34), _truncate(draw, label, f_med, 120), fill=0, font=f_med)
    phase_zh = "专注计时" if phase == "FOCUS" else "短休恢复"
    draw.text((168, 54), f"{phase_zh} · 已完成 {sessions} 轮", fill=0, font=f_sm)
    draw.text((168, 72), "P: 开始/暂停  C: 切屏", fill=0, font=f_xs)

    # Progress bar
    pct = 0.0 if duration <= 0 else max(0.0, min(1.0, (duration - rem) / duration))
    bar_x1, bar_y1, bar_x2, bar_y2 = 12, 92, WIDTH - 54, 108
    draw.rectangle([bar_x1, bar_y1, bar_x2, bar_y2], outline=0, width=2, fill=255)
    fill_w = int((bar_x2 - bar_x1 - 4) * pct)
    if fill_w > 0:
        draw.rectangle([bar_x1 + 2, bar_y1 + 2, bar_x1 + 2 + fill_w, bar_y2 - 2], fill=0)
    draw.text((WIDTH - 46, 94), f"{int(pct * 100):3d}%", fill=0, font=f_sm)

    # Footer
    draw.line([(6, 113), (WIDTH - 7, 113)], fill=0, width=1)
    draw.text((8, 115), "无闪局刷倒计时 · Vision Master E290", fill=0, font=f_xs)
    return to_mono_image(img, dither=False)


def render_meshtastic(
    mesh: Optional[dict] = None,
    battery_pct: Optional[int] = None,
) -> Image.Image:
    img, draw = _new_canvas()
    f_hdr = _load_font(12, bold=True)
    f_meta = _load_font(11, bold=True)
    f_body = _load_font(14, bold=False)
    f_chat = _load_font(13, bold=False)
    f_old = _load_font(11, bold=False)
    f_xs = _load_font(10, bold=False)

    m = mesh or {}
    raw_hist = m.get("history")
    history: list[dict] = [h for h in raw_hist if isinstance(h, dict) and h.get("text")] if isinstance(raw_hist, list) else []

    if not history:
        channel = str(m.get("channel") or "Private")
        sender = str(m.get("sender") or "Waiting...")
        text = str(m.get("text") or "未收到新消息，运行 lora-auto-bridge.py 热插拔自动同步。")
        snr = str(m.get("snr") or "")
        rx_time = str(m.get("rx_time") or datetime.now().strftime("%H:%M"))
        history = [{"sender": sender, "channel": channel, "text": text, "snr": snr, "rx_time": rx_time}]

    latest = history[-1]
    channel = str(latest.get("channel") or m.get("channel") or "Private")
    rx_time = str(latest.get("rx_time") or datetime.now().strftime("%H:%M"))
    snr = str(latest.get("snr") or "")

    # Header bar
    draw.rectangle([0, 0, WIDTH - 1, 22], fill=0)
    draw.polygon([(12, 5), (17, 10), (12, 15), (7, 10)], outline=255, fill=255)
    draw.text((22, 4), _truncate(draw, f"MESH · {channel}", f_hdr, 185), fill=255, font=f_hdr)

    right_x = WIDTH - 6
    if battery_pct is not None:
        right_x -= 22
        _draw_battery(draw, right_x + 2, 7, battery_pct, inverted=True)
        right_x -= 4
    tw = _text_width(draw, rx_time, f_xs)
    draw.text((right_x - tw, 6), rx_time, fill=255, font=f_xs)

    def _draw_dotted_rule(y_pos: int) -> None:
        for x in range(8, WIDTH - 8, 4):
            draw.point((x, y_pos), fill=0)

    if len(history) == 1:
        sender = str(latest.get("sender") or "Waiting...")
        text = str(latest.get("text") or "")
        meta_line = f"From: {sender}" + (f"  ·  {snr}" if snr else "")
        draw.text((8, 26), _truncate(draw, meta_line, f_meta, WIDTH - 16), fill=0, font=f_meta)
        draw.line([(6, 42), (WIDTH - 7, 42)], fill=0, width=1)

        lines = _wrap_text(draw, text, f_body, max_width=WIDTH - 16, max_lines=3)
        y = 48
        for ln in lines:
            draw.text((8, y), ln, fill=0, font=f_body)
            y += 20
    else:
        # Multi-message chat stream: up to 2 older compact lines + highlighted newest message (2 lines)
        recent = history[-3:]
        older = recent[:-1]
        if len(older) == 1:
            # 2-message layout: give older message a neat 2-row block (y=26..56), newest gets y=63..110
            o = older[0]
            o_time = str(o.get("rx_time") or "")
            o_sender = str(o.get("sender") or "Node")
            o_text = str(o.get("text") or "").replace("\n", " ")
            draw.text((8, 26), _truncate(draw, f"{o_sender}:", f_meta, 180), fill=0, font=f_meta)
            if o_time:
                otw = _text_width(draw, o_time, f_xs)
                draw.text((WIDTH - 8 - otw, 27), o_time, fill=0, font=f_xs)
            draw.text((8, 41), _truncate(draw, o_text, f_old, WIDTH - 16), fill=0, font=f_old)
            _draw_dotted_rule(58)
            newest_y = 63
        else:
            # 3-message layout: 2 compact chronological rows (y=26, y=45) + highlighted newest (y=67..110)
            y = 26
            for idx, o in enumerate(older):
                o_time = str(o.get("rx_time") or "")
                o_sender = str(o.get("sender") or "Node")
                o_text = str(o.get("text") or "").replace("\n", " ")
                # Shorten long sender prefix in compact history line
                short_s = o_sender[:10]
                prefix = f"{o_time} " if o_time else ""
                row_txt = f"{prefix}{short_s}: {o_text}"
                draw.text((8, y), _truncate(draw, row_txt, f_old, WIDTH - 16), fill=0, font=f_old)
                if idx == 0:
                    _draw_dotted_rule(y + 15)
                y += 19
            draw.line([(6, 63), (WIDTH - 7, 63)], fill=0, width=1)
            newest_y = 67

        # Highlighted newest message with solid left accent bar
        draw.rectangle([6, newest_y, 9, 108], fill=0)
        n_sender = str(latest.get("sender") or "Node")
        n_snr = str(latest.get("snr") or "")
        n_meta = f"{n_sender}" + (f" · {n_snr}" if n_snr else "")
        draw.text((14, newest_y), _truncate(draw, n_meta, f_meta, WIDTH - 22), fill=0, font=f_meta)

        n_lines = _wrap_text(draw, str(latest.get("text") or ""), f_chat, max_width=WIDTH - 22, max_lines=2)
        ny = newest_y + 15
        for ln in n_lines:
            draw.text((14, ny), ln, fill=0, font=f_chat)
            ny += 15

    draw.line([(6, 112), (WIDTH - 7, 112)], fill=0, width=1)
    cnt_txt = f" · 最近 {min(len(history), 3)}/{len(history)} 条" if len(history) > 1 else ""
    draw.text((8, 115), _truncate(draw, f"LoRa Bridge{cnt_txt} · C: 切屏", f_xs, WIDTH - 16), fill=0, font=f_xs)
    return to_mono_image(img, dither=False)


def render_image_file(path_or_bytes) -> Image.Image:
    if isinstance(path_or_bytes, (bytes, bytearray)):
        import io
        src = Image.open(io.BytesIO(path_or_bytes))
    else:
        src = Image.open(path_or_bytes)
    return to_mono_image(src, dither=True)
