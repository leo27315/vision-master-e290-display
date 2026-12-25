# Vision Master E290 无线墨水屏副屏

[![Firmware Build & Web Flasher](https://github.com/leo27315/vision-master-e290-display/actions/workflows/build-and-flasher.yml/badge.svg)](https://github.com/leo27315/vision-master-e290-display/actions/workflows/build-and-flasher.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Web Flasher](https://img.shields.io/badge/Flash-浏览器一键刷机-0ea5e9)](https://leo27315.github.io/vision-master-e290-display/)

[English](README.md) | [简体中文](README_ZH.md)

将 **Heltec Vision Master E290**（ESP32-S3 + 2.9 寸 296×128 墨水屏）变成开源、零云端依赖的 **「桌面 Wi-Fi ⇄ 随身手机蓝牙」双模 AI 副屏**——出门脱离电脑自动切入 **iPhone 蓝牙 ANCS 随身 AI 伴侣屏**（机身内置 3,865 字中文点阵字库 + 长文翻页），放桌面秒变 **AI 编程助手副屏 / GitHub Star 实时计数器 / 无闪番茄钟 / LoRa 聊天流 / 16 张离线相册**，支持 **浏览器 20 秒一键刷机** 与 **Wi-Fi 无线 OTA 升级**。

| 随身 iPhone 蓝牙 AI 副屏 | GitHub Star 实时计数 | 无闪局刷番茄钟 | LoRa 多消息聊天流 |
| :---: | :---: | :---: | :---: |
| ![Pocket BLE](docs/images/card-pocket-ble.png) | ![GitHub Stars](docs/images/card-github.png) | ![Pomodoro](docs/images/card-pomodoro.png) | ![Meshtastic](docs/images/card-meshtastic.png) |

## v3.0 核心特性

- **随身手机蓝牙 AI 副屏模式（`v3.0` · 脱离电脑 & Wi-Fi · 原生支持 iPhone ANCS + BLE GATT）**：
  - **桌面 Wi-Fi ⇄ 随身蓝牙自动双模**：出门连不上 Wi-Fi 自动关闭 Wi-Fi 切入低功耗 **NimBLE 2.x 蓝牙模式**（也可在 Web Studio 一键切换，长按 `C` 键 >1.8s 随时切回桌面 Wi-Fi）；
  - **苹果原生 ANCS 通知直连**：在 iPhone **设置 → 蓝牙** 配对 `E290-Pocket` 并打开「共享系统通知」即可，**免装任何 iOS App**！配合 Siri / 快捷指令问 **Gemini / Grok / ChatGPT** 或复制任意 AI 回复，**锁屏揣兜里 0.5 秒自动上屏**；
  - **机身内置 16×16 中文点阵字库（3,865+ 常用汉字 + ASCII，仅占 129 KB Flash）**：脱离电脑本地直接渲染清晰中文，长回复自动分页——**短按 `P` 翻页**、**双按 `P` 切换「全部通知 ⇄ 仅 AI/快捷/微信/短信」过滤**、**短按 `C` 翻看最近 5 条记录**、**长按 `P` 翻离线相册**；
  - **手机蓝牙直推网页（[打开 Pocket 推屏页](https://leo27315.github.io/vision-master-e290-display/pocket.html)）**：iPhone（Bluefy 浏览器）或安卓 Chrome 脱离 Wi-Fi 直接蓝牙 0.5 秒推超长文本、照片、二维码，并支持一键存入 16 张机身离线相册！

- **双协议 USB 热插拔自动桥接 & 多条聊天流上屏（`v2.3`）**：常驻运行 `integrations/lora-auto-bridge.py` —— 插入 **Meshtastic**（RAK4631 / GAT562 等）或 **MeshCore / WhisperOS**（Heltec V3 / T-114 等）USB 节点 **3 秒自动识别连接**，拔掉安静待机不报错，礼让 Chrome WebSerial 与独立触屏设备；E290 屏幕升级为**最近 3 条多消息对话流**（底部高亮最新消息），Web Studio 实时显示绿灯连接状态，支持自由选择**来消息长驻留**或 **30秒~5分钟自动切回原页面**！
- **机身 16 张本地离线相册（`LittleFS`）**：把挪车牌、二维码、露营应急卡、照片、离开铭牌直接存进 E290 机身 1.5MB Flash，**断网外出按 `P` 键（或在任何时候长按 `P` > 0.9s）零网络秒翻本地相册**！
- **BLE 蓝牙接近感应自动切「离开 / 勿扰」铭牌**：内置 ESP32-S3 低功耗蓝牙扫描（可在 Web Studio 一键扫描选择你的手表/手环/信标），离开工位约 90 秒自动切到指定离线铭牌（默认 `#0` 号槽），回到桌前自动恢复实时看板！
- **像素级自适应防残影刷新**：ESP32 端实时比对前后帧差异——同页小变化（`<12%`，如番茄钟/时钟跳动）走 **~0.5 秒无闪局刷**；换页或大面积变化自动执行**干净全刷**（且每 4 次局刷自动穿插 1 次全刷），彻底告别局部残影。
- **五大极客桌面卡片**：
  - **GitHub Live Star 计数器**：实时展示任意仓库 Star / Fork / Issue / Watch 数据；
  - **番茄钟专注倒计时**：大号 `MM:SS` + 进度条，机身 `P` 键直接开始/暂停，局刷丝滑不闪屏；
  - **AI 编程助手通知 Hook（`POST /api/hook`）**：无缝接入 **Claude Code**、**Cursor**、**Antigravity** 与 **Home Assistant**；
  - **Meshtastic 桌面副屏桥接（`integrations/meshtastic-bridge.py`）**：将串口/局域网 Meshtastic 节点收到的私密消息与 SNR 实时同步上屏；
  - **日历天气 / 未读邮件 / 交互待办 / 抖动图片 / 0 耗电离线铭牌**。
- **全新深色 Web Control Studio（`http://localhost:8790`）**：296×128 实景边框模拟器、在线遥测（固件/电量/RSSI/刷新差值）、交互式待办打勾、拖图实时 Floyd-Steinberg 抖动预览，以及**网页一键无线 OTA 升级**。
- **智能电池续航与夜间自动深睡**：黄金省电调优（`160 MHz + 15 dBm + WIFI_PS_MIN_MODEM` + 射频/墨水屏错峰 + 0ms mDNS 缓存），拔线稳定不掉线不重启；支持可配置**夜间自动深睡时段**与**低电深睡保护（<3.42V）**。
- **网页一键刷机 & Captive Portal 配网**：访问 [网页刷机页](https://leo27315.github.io/vision-master-e290-display/) 浏览器直刷；长按 `C` 键 > 1.8 秒开启 `AGY-E290-Setup` 热点（`http://192.168.4.1`）自动弹窗配双 Wi-Fi 或定格离线铭牌。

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
| **`C` (USER)** | `GPIO 21` | 循环切换：`AI看板 → 日程天气 → 未读邮件 → 待办 → GitHub Star → 番茄钟` | 长按 `> 1.8s` 开启 `AGY-E290-Setup` 配网与离线铭牌热点 |
| **`P` (BOOT)** | `GPIO 0` | 邮件页展开/翻页；番茄钟页开始/暂停；GitHub 页刷新；**无网离线时直接翻下一张机身相册** | 长按 `> 0.9s` 随时翻阅本地离线相册；按住 `P` + 点 `RST` 进 USB 烧录模式 |
| **`RST`** | `EN` | 硬件复位 | — |

### 可选扩展：USB 串口桌面消息桥接（Meshtastic / MeshCore）
将插在电脑上的第三方节点收到的文字同步到 E290（支持同屏显示最近 3 条对话流），并支持在网页控制台（`http://localhost:8790`）直接回复：
```bash
# 推荐：常驻双协议热插拔自动桥接（自动识别 Meshtastic 与 MeshCore/WhisperOS）
pip3 install pyserial meshtastic pypubsub meshcore
python3 integrations/lora-auto-bridge.py --server http://127.0.0.1:8790

# 或单独运行单协议桥接：
python3 integrations/meshtastic-bridge.py --port /dev/cu.usbmodem2101
python3 integrations/meshcore-bridge.py --port /dev/cu.usbserial-0001
```

---

## AI 编程助手完成通知（Claude Code / Cursor / Antigravity）

```bash
# 快速发通知（1 秒直推上屏）
./integrations/ai-notify.sh "构建完成，测试全绿！" "AI AGENT" "DONE"

# 或在 ~/.claude/settings.json 的 Stop / Notification Hook 里配置 integrations/claude-code-hook.sh
```

更多 CLI 命令、接口文档与英文说明请参阅 [README.md](README.md)。

## 合规与免责声明

本项目固件**仅通过局域网 Wi-Fi 通信**，未启用亦不发射任何板载 SX1262 LoRa 射频信号。`integrations/` 目录下的可选串口桥接脚本仅用于本地桌面显示与交互；如您自行搭配外部无线电设备使用，请务必严格遵守所在国家/地区的无线电频率、发射功率与相关法律法规。

## 开源协议

[MIT](LICENSE)
