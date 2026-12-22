# E290 Wireless E-Ink Desktop Display (Heltec Vision Master E290)

将 **Heltec Vision Master E290**（ESP32-S3 + 2.9" 296×128 墨水屏）打造成一款开源、低延迟、可离线使用的无线桌面信息副屏与随身电子铭牌。

## 核心特性

- **双运行模式（插电常驻秒刷 / 电池深睡省电）**
  - **常驻在线模式（默认，适合桌面 USB 供电）**：240 MHz 满频 + Wi-Fi 常驻不断连 + 60 秒硬件看门狗；支持 `POST /push`（Base64 帧直推）实现 **1 秒实时上屏**，以及 0 延迟机身按键切换；每次刷屏后自动关闭 `VExt` 墨水屏升压电路以保护屏幕。
  - **省电深睡模式**：定时唤醒拉图，支持 Wi-Fi 与刷屏错峰供电、RTC 按键唤醒及无网静默保护。
- **双 Wi-Fi 自动切换 + mDNS 自动发现**
  - 支持同时保存两套 Wi-Fi（如家庭 + 公司 / 手机热点）及对应服务地址；支持 `.local` mDNS 解析并自动缓存最近可用 IP 到 RTC/NVS 兜底。
- **零依赖离线铭牌 / 露营应急卡 / 挪车牌**
  - 机身内置配网热点 `AGY-E290-Setup`（`http://192.168.4.1`），户外无电脑、无外网时手机直连即可打字或选图（浏览器端 Floyd-Steinberg 抖动）推送并进入 0 耗电定格休眠。
- **高密度中文渲染引擎与多模式看板（Python 服务端）**
  - **消息简报模式 (`agy`)**：状态徽章 + 多行自动换行中文消息
  - **每日看板模式 (`daily`)**：macOS Apple Calendar 日程 + `wttr.in` 实时天气 + 底部提醒
  - **未读邮件模式 (`mail`)**：支持 macOS Apple Mail 或自定义 IMAP，机身 `P` 键可逐封展开阅读正文与翻页
  - **待办清单模式 (`todo`)**：支持 `[x]` 勾选进度
  - **醒目信息卡 (`card`)** & **图片抖动 (`image`)**
  - 全后台线程预热缓存，`/frame.bin` 请求响应 `< 60 ms`。

---

## 架构概览

```text
┌──────────────────────────────┐        Wi-Fi (LAN)        ┌─────────────────────────────────┐
│  Host Server (macOS / Linux) │ ─── POST /push (1s) ────▶ │   Heltec Vision Master E290     │
│  server/e290_server.py :8790 │ ◀── GET /frame.bin ────── │   ESP32-S3 + 296×128 E-Ink      │
│  • 1-bit CJK PIL Renderer    │    (4736 B raw bitmap)    │   • Always-On / Deep-Sleep      │
│  • Apple Calendar / Mail     │                           │   • Embedded AP & Offline Badge │
│  • Web UI + CLI + AI Skill   │                           │   • Hardware Task WDT (60s)     │
└──────────────────────────────┘                           └─────────────────────────────────┘
```

### 帧格式协议（`/frame.bin` & `/push`）
- 分辨率：`296 × 128` 黑白 1-bit 位图，行优先（Row-major），每行 `37` 字节（`296 / 8`），共 **`4736` 字节**。
- MSB（`0x80`）为每字节最左侧像素：`1` = 黑墨，`0` = 白底。
- `POST /push` 支持原始 4736 字节或 Base64 编码（避免 Arduino `String` 在 `0x00` 字节截断）。

---

## 硬件与机身按键说明

| 按键 | 引脚 | 短按功能 | 长按 / 组合键 |
| :--- | :--- | :--- | :--- |
| **`C` (USER)** | `GPIO 21` | 循环切换页面：`消息 → 日程 → 邮件 → 待办`（邮件正文页短按返回列表） | 长按 `> 1.8s` 进入 `AGY-E290-Setup` 配网与离线铭牌热点 |
| **`P` (BOOT)** | `GPIO 0` | 邮件页展开/切换下一封正文与翻页；其他页面强制刷新 | 按住 `P` + 轻点 `RST` 进入 ESP32-S3 USB 烧录模式 |
| **`RST`** | `EN` | 硬件复位重启 | — |

---

## 快速开始

### 1. 编译并烧录固件（PlatformIO）

```bash
cd firmware
pio run -t upload
```

> 若设备处于休眠或串口未识别：按住 `P`（BOOT）键不放 → 轻按 `RST` → 保持半秒后松开 `P`，再执行 `pio run -t upload --upload-port /dev/cu.usbmodemXXXX`，烧录完成后轻按一次 `RST` 启动。

### 2. 首次配网

1. 首次开机（或长按 `C` 键 > 1.8 秒）后，E290 会开启开放热点 **`AGY-E290-Setup`**。
2. 手机或电脑连接该热点，浏览器访问 `http://192.168.4.1`。
3. 填入你的 2.4GHz Wi-Fi 名称、密码，以及电脑服务地址（如 `http://your-mac.local:8790` 或局域网 IP），保存并重启。

### 3. 启动本地渲染服务端

```bash
pip3 install -r requirements.txt
python3 server/e290_server.py
```

启动后可访问 Web 控制台：`http://localhost:8790`。

> **macOS 提示**：若使用 macOS 15+，请确保在 **系统设置 → 隐私与安全性 → 本地网络** 中允许 Python 接收局域网连接。

### 4. CLI 命令行推屏

```bash
# 推送消息卡片
python3 server/e290_cli.py show "部署已完成！\n所有测试通过" --title "STATUS" --status "DONE"

# 切换 Apple 日历 + 天气每日看板
python3 server/e290_cli.py daily --city "Shanghai" --note "下午 3 点评审"

# 切换未读邮件列表
python3 server/e290_cli.py mail

# 推送待办清单
python3 server/e290_cli.py todo "[x] 升级固件" "打包露营装备" --title "今日待办"

# 推送大字信息卡 / 露营卡
python3 server/e290_cli.py card --title "露营应急" --badge "INFO" --lines "营地位置：A3 区" "联系人：138-0000-0000"

# 推送图片（自动抖动转 296×128 黑白）
python3 server/e290_cli.py image /path/to/photo.png

# 查看设备与服务状态
python3 server/e290_cli.py status
```

---

## 目录结构

```text
.
├── firmware/
│   ├── platformio.ini        # PlatformIO 配置（ESP32-S3 / Vision Master E290）
│   └── src/main.cpp          # 核心固件（常驻/深睡、/push、双 Wi-Fi、离线铭牌 Web UI、看门狗）
├── server/
│   ├── e290_server.py        # 多线程 HTTP 服务、实时推送与 Web 控制台
│   ├── renderer.py           # 296×128 1-bit 中文字体与看板渲染引擎
│   ├── apple_calendar.py     # Apple Calendar / Apple Mail / IMAP / wttr.in 数据源
│   └── e290_cli.py           # 命令行推屏工具
├── requirements.txt
├── LICENSE                   # MIT License
└── README.md
```

## 后续优化路线图 (Roadmap)

- [ ] 局部刷新（Partial Refresh）支持：时钟/状态栏无闪烁更新
- [ ] OTA 无线固件升级（无需拆壳插线）
- [ ] 服务端主动定时推屏（Mac → E290 双向保活）
- [ ] 跨平台数据源插件（Linux/Windows 日历、Home Assistant、MQTT）
- [ ] 可配置主题与多语言字体自动检测

## License

[MIT](LICENSE)
