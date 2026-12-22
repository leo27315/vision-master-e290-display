# Vision Master E290 无线墨水屏副屏

[![Firmware Build & Web Flasher](https://github.com/leo27315/vision-master-e290-display/actions/workflows/build-and-flasher.yml/badge.svg)](https://github.com/leo27315/vision-master-e290-display/actions/workflows/build-and-flasher.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Web Flasher](https://img.shields.io/badge/Flash-浏览器一键刷机-0ea5e9)](https://leo27315.github.io/vision-master-e290-display/)

[English](README.md) | [简体中文](README_ZH.md)

将 **Heltec Vision Master E290**（ESP32-S3 + 2.9 寸 296×128 墨水屏）变成开源、零云端依赖的 **AI 编程助手实时副屏**、桌面信息看板与 **0 耗电离线铭牌**，支持 **Chrome 浏览器 20 秒一键刷机** 与 **Wi-Fi 无线 OTA 升级**。

## v2.0 核心特性

- **约 0.5 秒无黑闪局部快刷**：内置 E290 局部刷新波形，切页与推消息丝滑不闪屏；每 8 次自动执行 1 次全刷彻底清除残影。
- **1 秒实时推屏 & AI Agent 通知 Hook**：内置 `POST /api/hook` 接口与现成脚本，无缝接入 **Claude Code**、**Cursor**、**Antigravity**、CI 与 **Home Assistant**，长任务跑完桌面墨水屏 1 秒弹窗提醒。
- **网页一键刷机 & Wi-Fi OTA 无线升级**：访问 [网页刷机页](https://leo27315.github.io/vision-master-e290-display/) 直接刷机，后续更新直接在浏览器打开 `http://<设备IP>/update` 上传 `firmware.bin` 无线升级，再也不用插线。
- **双模式（插电常驻秒刷 / 电池深睡省电）**：
  - *常驻在线模式（默认）*：240 MHz + 满血 Wi-Fi + 60 秒硬件看门狗，断网自动重连，按键 0 延迟响应，1 秒实时推屏。
  - *深睡省电模式*：定时唤醒拉图，支持错峰供电与外出无网静默保屏。
- **Captive Portal 离线铭牌 / 挪车牌 / 露营卡**：随时长按 `C` 键 > 1.8 秒开启 `AGY-E290-Setup` 热点，手机连上自动弹出页面（`http://192.168.4.1`），支持中文字幕与图片抖动，0 耗电定格显示。
- **跨平台服务端（Docker / macOS / Linux / Windows）**：
  - 支持通用 **`.ics` 日历订阅链接**（Google / iCloud / Nextcloud）以及原生 macOS Apple 日历；
  - 支持通用 IMAP 邮箱与 macOS Apple Mail（机身 `P` 键可逐封展开阅读邮件正文）；
  - 支持双 Wi-Fi（家里 + 公司/热点）自动切换 + mDNS 自动发现与 IP 缓存兜底。

---

## 快速上手

### 1. 一键刷入固件
- **方式 A（推荐）**：用 Chrome / Edge 打开 [1-Click Web Flasher](https://leo27315.github.io/vision-master-e290-display/)，插上 E290 点按钮 20 秒刷完，刷完轻按一次 `RST`。
- **方式 B（源码编译）**：`cd firmware && pio run -t upload`。

### 2. 手机配网
首次开机（或长按 `C` 键 > 1.8 秒）连接热点 `AGY-E290-Setup`，在自动弹出的页面（或 `http://192.168.4.1`）填入 2.4GHz Wi-Fi 与服务端地址（如 `http://your-host.local:8790`），保存重启即可。

### 3. 启动服务端
- **Docker 一键启动（Linux / NAS / 树莓派 / Mac / Windows）**：
  ```bash
  docker compose up -d
  ```
- **Python 直接启动**：
  ```bash
  pip3 install -r requirements.txt
  python3 server/e290_server.py
  ```
  启动后打开 `http://localhost:8790` 进入网页控制台（macOS 15+ 请在「系统设置 → 隐私与安全性 → 本地网络」允许 Python）。

---

## 机身按键说明

| 按键 | 引脚 | 短按 | 长按 / 组合键 |
| :--- | :--- | :--- | :--- |
| **`C` (USER)** | `GPIO 21` | 循环切换：`消息 → 日程天气 → 未读邮件 → 待办`（邮件正文页返回列表） | 长按 `> 1.8s` 开启 `AGY-E290-Setup` 配网与离线铭牌热点 |
| **`P` (BOOT)** | `GPIO 0` | 邮件页展开/切换下一封正文与翻页；其他页强制刷新 | 按住 `P` + 点 `RST` 进 USB 烧录模式 |
| **`RST`** | `EN` | 硬件复位 | — |

---

## AI 编程助手完成通知（Claude Code / Cursor / Antigravity）

```bash
# 快速发通知（1 秒直推上屏）
./integrations/ai-notify.sh "构建完成，测试全绿！" "AI AGENT" "DONE"

# 或在 ~/.claude/settings.json 的 Stop / Notification Hook 里配置 integrations/claude-code-hook.sh
```

更多 CLI 命令、接口文档与英文说明请参阅 [README.md](README.md)。

## 开源协议

[MIT](LICENSE)
