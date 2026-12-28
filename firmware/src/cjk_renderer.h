#pragma once
#include <Arduino.h>
#include <stdint.h>
#include <string.h>
#include "cjk_font16.h"

// 296x128 1-bit framebuffer drawing helpers (matches frameBuf[4736] layout: MSB=left, 1=BLACK, 0=WHITE)

static constexpr uint16_t FB_W = 296;
static constexpr uint16_t FB_H = 128;
static constexpr uint16_t FB_STRIDE = FB_W / 8; // 37 bytes/row

inline void fbClear(uint8_t* fb, bool black = false) {
  memset(fb, black ? 0xFF : 0x00, FB_STRIDE * FB_H);
}

static constexpr bool FB_ROTATE_180 = true; // Match E290 upright orientation (same as server rotate_180=true)

inline void fbPixel(uint8_t* fb, int x, int y, bool black) {
  if (x < 0 || x >= FB_W || y < 0 || y >= FB_H) return;
  if (FB_ROTATE_180) {
    x = FB_W - 1 - x;
    y = FB_H - 1 - y;
  }
  size_t idx = (size_t)y * FB_STRIDE + (size_t)(x >> 3);
  uint8_t mask = (uint8_t)(0x80 >> (x & 7));
  if (black) fb[idx] |= mask;
  else fb[idx] &= (uint8_t)(~mask);
}

inline void fbFillRect(uint8_t* fb, int x, int y, int w, int h, bool black) {
  for (int yy = y; yy < y + h; yy++) {
    if (yy < 0 || yy >= FB_H) continue;
    for (int xx = x; xx < x + w; xx++) {
      fbPixel(fb, xx, yy, black);
    }
  }
}

inline void fbHLine(uint8_t* fb, int x, int y, int w, bool black = true) {
  for (int xx = x; xx < x + w; xx++) {
    fbPixel(fb, xx, y, black);
  }
}

// Decode next UTF-8 codepoint and advance pointer
inline uint32_t utf8Next(const char*& p) {
  uint8_t c = (uint8_t)*p;
  if (c == 0) return 0;
  if (c < 0x80) {
    p++;
    return c;
  }
  if ((c & 0xE0) == 0xC0 && p[1]) {
    uint32_t cp = ((uint32_t)(c & 0x1F) << 6) | ((uint8_t)p[1] & 0x3F);
    p += 2;
    return cp;
  }
  if ((c & 0xF0) == 0xE0 && p[1] && p[2]) {
    uint32_t cp = ((uint32_t)(c & 0x0F) << 12) | (((uint8_t)p[1] & 0x3F) << 6) | ((uint8_t)p[2] & 0x3F);
    p += 3;
    return cp;
  }
  if ((c & 0xF8) == 0xF0 && p[1] && p[2] && p[3]) {
    uint32_t cp = ((uint32_t)(c & 0x07) << 18) | (((uint8_t)p[1] & 0x3F) << 12) |
                  (((uint8_t)p[2] & 0x3F) << 6) | ((uint8_t)p[3] & 0x3F);
    p += 4;
    return cp;
  }
  p++;
  return '?';
}

inline int32_t findCjkGlyph(uint16_t ucs) {
  int32_t lo = 0;
  int32_t hi = (int32_t)CJK16_COUNT - 1;
  while (lo <= hi) {
    int32_t mid = (lo + hi) >> 1;
    uint16_t val = pgm_read_word(&CJK16_UCS[mid]);
    if (val == ucs) return mid;
    if (val < ucs) lo = mid + 1;
    else hi = mid - 1;
  }
  return -1;
}

inline int glyphAdvance(uint32_t cp) {
  if (cp >= 0x20 && cp <= 0x7E) return 8;
  if (cp <= 0xFFFF && findCjkGlyph((uint16_t)cp) >= 0) return 16;
  return 8;
}

// Draw single codepoint at (x, y); returns pixel width advanced
inline int fbDrawChar(uint8_t* fb, int x, int y, uint32_t cp, bool invert = false) {
  bool fg = !invert;
  if (cp >= 0x20 && cp <= 0x7E) {
    size_t off = (size_t)(cp - 0x20) * 16;
    for (int r = 0; r < 16; r++) {
      uint8_t row = pgm_read_byte(&ASCII8X16_BITMAP[off + r]);
      for (int c = 0; c < 8; c++) {
        if (row & (0x80 >> c)) fbPixel(fb, x + c, y + r, fg);
      }
    }
    return 8;
  }
  if (cp <= 0xFFFF) {
    int32_t idx = findCjkGlyph((uint16_t)cp);
    if (idx >= 0) {
      size_t off = (size_t)idx * 32;
      for (int r = 0; r < 16; r++) {
        uint8_t b0 = pgm_read_byte(&CJK16_BITMAP[off + r * 2]);
        uint8_t b1 = pgm_read_byte(&CJK16_BITMAP[off + r * 2 + 1]);
        for (int c = 0; c < 8; c++) {
          if (b0 & (0x80 >> c)) fbPixel(fb, x + c, y + r, fg);
          if (b1 & (0x80 >> c)) fbPixel(fb, x + 8 + c, y + r, fg);
        }
      }
      return 16;
    }
  }
  // Unknown / emoji placeholder: clean small hollow dot
  fbFillRect(fb, x + 2, y + 6, 4, 4, fg);
  return 8;
}

inline int fbDrawText(uint8_t* fb, int x, int y, int maxX, const char* utf8, bool invert = false) {
  const char* p = utf8;
  int cx = x;
  while (p && *p) {
    uint32_t cp = utf8Next(p);
    if (cp == '\r' || cp == '\n') break;
    int adv = glyphAdvance(cp);
    if (cx + adv > maxX) break;
    fbDrawChar(fb, cx, y, cp, invert);
    cx += adv;
  }
  return cx - x;
}

inline int fbMeasureText(const char* utf8) {
  const char* p = utf8;
  int w = 0;
  while (p && *p) {
    uint32_t cp = utf8Next(p);
    if (cp == '\r' || cp == '\n') break;
    w += glyphAdvance(cp);
  }
  return w;
}

// Wrap UTF-8 text into visual lines (max 32 lines = 8 pages of 4 lines each)
struct WrappedLines {
  static constexpr int MAX_LINES = 32;
  const char* start[MAX_LINES];
  uint16_t len[MAX_LINES];
  int count = 0;
};

inline void fbWrapLines(const char* utf8, int maxWidthPx, WrappedLines& out) {
  out.count = 0;
  if (!utf8 || !*utf8) return;

  const char* p = utf8;
  while (*p && out.count < WrappedLines::MAX_LINES) {
    // Skip leading spaces only on wrapped continuations
    const char* lineStart = p;
    int w = 0;
    while (*p) {
      const char* prev = p;
      uint32_t cp = utf8Next(p);
      if (cp == '\r') continue;
      if (cp == '\n') {
        out.start[out.count] = lineStart;
        out.len[out.count] = (uint16_t)(prev - lineStart);
        out.count++;
        lineStart = nullptr;
        break;
      }
      int adv = glyphAdvance(cp);
      if (w + adv > maxWidthPx && prev > lineStart) {
        p = prev; // rewind for next line
        out.start[out.count] = lineStart;
        out.len[out.count] = (uint16_t)(p - lineStart);
        out.count++;
        lineStart = nullptr;
        break;
      }
      w += adv;
    }
    if (lineStart != nullptr && out.count < WrappedLines::MAX_LINES) {
      out.start[out.count] = lineStart;
      out.len[out.count] = (uint16_t)(p - lineStart);
      out.count++;
    }
  }
}

inline void fbDrawLineSlice(uint8_t* fb, int x, int y, const char* start, uint16_t byteLen, bool invert = false) {
  const char* p = start;
  const char* end = start + byteLen;
  int cx = x;
  while (p < end && *p) {
    uint32_t cp = utf8Next(p);
    if (cp == '\r' || cp == '\n') break;
    int adv = glyphAdvance(cp);
    if (cx + adv > FB_W - 4) break;
    fbDrawChar(fb, cx, y, cp, invert);
    cx += adv;
  }
}

// Render a crisp Pocket AI / Phone Notification / Off-Grid MeshCore page into frameBuf[4736]
inline int fbRenderPocketMessage(
  uint8_t* fb,
  const char* appName,
  const char* title,
  const char* body,
  int pageIdx,
  int msgPos,      // 1-based position (1 = newest)
  int msgTotal,
  int batPct,
  bool connected,
  bool filterAiOnly,
  uint32_t ageSec = 0
) {
  fbClear(fb, false);

  // Header bar (22px inverted black)
  fbFillRect(fb, 0, 0, FB_W, 22, true);

  // Build combined body (include title if distinct from appName)
  String combined;
  if (title && title[0] && (!appName || strcmp(title, appName) != 0)) {
    combined = String(title) + "\n" + String(body ? body : "");
  } else {
    combined = String(body ? body : "");
  }

  WrappedLines wl;
  fbWrapLines(combined.c_str(), FB_W - 12, wl);
  constexpr int LINES_PER_PAGE = 4;
  int totalPages = (wl.count + LINES_PER_PAGE - 1) / LINES_PER_PAGE;
  if (totalPages < 1) totalPages = 1;
  int page = pageIdx % totalPages;
  if (page < 0) page = 0;

  // Right header: Page + Battery
  String rightHdr;
  if (totalPages > 1) {
    rightHdr += "P" + String(page + 1) + "/" + String(totalPages) + " ";
  }
  if (batPct >= 0) {
    rightHdr += String(batPct) + "%";
  } else {
    rightHdr += connected ? "BLE" : "WAIT";
  }
  int rw = fbMeasureText(rightHdr.c_str());
  fbDrawText(fb, FB_W - rw - 6, 3, FB_W - 2, rightHdr.c_str(), true);

  // Left header: App Name
  String leftHdr = String(connected ? "◆ " : "○ ") + String((appName && appName[0]) ? appName : "随身蓝牙");
  fbDrawText(fb, 6, 3, FB_W - rw - 12, leftHdr.c_str(), true);

  // Body (4 crisp 16px lines with 4px line-spacing: y=26, 46, 66, 86)
  int firstLine = page * LINES_PER_PAGE;
  for (int i = 0; i < LINES_PER_PAGE; i++) {
    int li = firstLine + i;
    if (li >= wl.count) break;
    fbDrawLineSlice(fb, 6, 26 + i * 20, wl.start[li], wl.len[li], false);
  }

  // Footer rule & optional page progress bar (y=107..109)
  fbHLine(fb, 4, 108, FB_W - 8, true);
  if (totalPages > 1) {
    int barW = (FB_W - 8) / totalPages;
    int barX = 4 + page * barW;
    fbFillRect(fb, barX, 106, max(12, barW), 3, true);
  }

  String ageStr;
  if (ageSec < 60) ageStr = "刚刚";
  else if (ageSec < 3600) ageStr = String(ageSec / 60) + "m前";
  else ageStr = String(ageSec / 3600) + "h前";

  String foot;
  if (totalPages > 1) {
    foot = "P:翻页 ";
  } else {
    foot = ageStr + " ";
  }
  foot += "C:(" + String(msgPos) + "/" + String(msgTotal) + ") ";
  foot += filterAiOnly ? "[AI]" : "[全]";
  fbDrawText(fb, 6, 111, FB_W - 6, foot.c_str(), false);

  return totalPages;
}

inline void fbRenderPrivacyShield(
  uint8_t* fb,
  int batPct,
  bool connected,
  int histCount,
  bool loraActive,
  uint32_t loraMsgs
) {
  fbClear(fb, false);
  fbFillRect(fb, 0, 0, FB_W, 22, true);
  String hdr = connected ? "◆ 隐私保护 · 待机中" : "○ E290 隐私待机";
  String bat = (batPct >= 0) ? (String(batPct) + "%") : "BLE";
  int bw = fbMeasureText(bat.c_str());
  fbDrawText(fb, 6, 3, FB_W - bw - 12, hdr.c_str(), true);
  fbDrawText(fb, FB_W - bw - 6, 3, FB_W - 2, bat.c_str(), true);

  fbDrawText(fb, 6, 32, FB_W - 6, "通知内容已自动隐藏防偷看", false);
  String info = "已存记录: " + String(histCount) + " 条";
  if (loraActive) {
    info += "  LoRa监听中(" + String((unsigned long)loraMsgs) + ")";
  }
  fbDrawText(fb, 6, 56, FB_W - 6, info.c_str(), false);
  fbDrawText(fb, 6, 80, FB_W - 6, "短按 C 恢复查看 · 长按 P 看相册", false);
  fbHLine(fb, 4, 108, FB_W - 8, true);
  fbDrawText(fb, 6, 111, FB_W - 6, "80MHz 省电待机 · 长按 C 切回桌搭", false);
}

inline void fbRenderPocketStandby(
  uint8_t* fb,
  bool connected,
  bool ancsReady,
  int batPct,
  bool filterAiOnly,
  uint8_t stageCode = 0,
  int lastRc = 0,
  uint32_t nsRxCount = 0,
  uint32_t dsRxCount = 0
) {
  fbClear(fb, false);
  fbFillRect(fb, 0, 0, FB_W, 22, true);
  String hdr = connected ? (ancsReady ? "◆ 随身蓝牙已就绪" : "◆ 蓝牙握手中...") : "○ E290 随身蓝牙模式";
  String bat = (batPct >= 0) ? (String(batPct) + "%") : "BLE";
  int bw = fbMeasureText(bat.c_str());
  fbDrawText(fb, 6, 3, FB_W - bw - 12, hdr.c_str(), true);
  fbDrawText(fb, FB_W - bw - 6, 3, FB_W - 2, bat.c_str(), true);

  if (!connected) {
    fbDrawText(fb, 6, 28, FB_W - 6, "1. 打开 iPhone 设置 → 蓝牙", false);
    fbDrawText(fb, 6, 48, FB_W - 6, "2. 配对「E290-Pocket」", false);
    fbDrawText(fb, 6, 68, FB_W - 6, "3. 打开「共享系统通知」", false);
    fbDrawText(fb, 6, 88, FB_W - 6, "快捷指令问AI即可秒上屏！", false);
  } else if (!ancsReady) {
    fbDrawText(fb, 6, 28, FB_W - 6, "已连上手机，正在连接 ANCS…", false);
    fbDrawText(fb, 6, 48, FB_W - 6, "请在 iPhone 点「配对」并打开", false);
    fbDrawText(fb, 6, 68, FB_W - 6, "设备详情里的「共享系统通知」", false);
    String dbg = "阶段:" + String(stageCode) + " 状态:" + String(lastRc) + " (自动重试中)";
    fbDrawText(fb, 6, 88, FB_W - 6, dbg.c_str(), false);
  } else {
    fbDrawText(fb, 6, 28, FB_W - 6, "iPhone ANCS 通道已打通！", false);
    fbDrawText(fb, 6, 48, FB_W - 6, "等待 AI 快捷指令或手机通知", false);
    String fstr = String("过滤: ") + (filterAiOnly ? "仅AI/快捷/微信/短信" : "全部手机通知");
    fbDrawText(fb, 6, 68, FB_W - 6, fstr.c_str(), false);
    fbDrawText(fb, 6, 88, FB_W - 6, "锁屏或切后台时通知秒推上屏", false);
  }

  fbHLine(fb, 4, 108, FB_W - 8, true);
  fbDrawText(fb, 6, 111, FB_W - 6, "双按P切过滤 · 长按C回WiFi", false);
}
