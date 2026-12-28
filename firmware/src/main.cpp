#include <Arduino.h>
#include <WiFi.h>
#include <ESPmDNS.h>
#include <HTTPClient.h>
#include <WebServer.h>
#include <DNSServer.h>
#include <Update.h>
#include <Preferences.h>
#include <LittleFS.h>
#include <NimBLEDevice.h>
#include <esp_idf_version.h>
#include <esp_sleep.h>
#include <esp_task_wdt.h>
#include <mbedtls/base64.h>
#include <driver/rtc_io.h>
#include <heltec-eink-modules.h>
#include "meshcore_rx.h"
#include "ble_pocket.h"

#define FW_VERSION "3.1.0"

static constexpr uint32_t WDT_TIMEOUT_SEC = 60;      // Hardware watchdog auto-reset on any hang
static constexpr uint8_t  FULL_REFRESH_EVERY = 4;    // Clean full refresh every N fast partial updates
static constexpr uint8_t  FAST_MAX_DIFF_PCT = 12;    // Auto full refresh when >=12% pixels change (prevents ghosting)
static constexpr int      LOW_BAT_GUARD_MV = 3420;   // ~13% LiPo guard -> deep sleep to protect battery
static constexpr int      ALBUM_MAX_SLOTS = 16;      // Up to 16 offline 296x128 frames in LittleFS (~75 KB)

// Heltec Vision Master E290 pins
#define PIN_USER_BTN   21   // C / USER button on VME290 (active LOW, RTC GPIO)
#define PIN_PRG_BTN    0    // P / BOOT button on VME290 (active LOW, RTC GPIO)
#define PIN_ADC_CTRL   46   // Battery voltage divider enable (active HIGH on VME290)
#define PIN_VBAT_ADC   7    // Battery ADC input

static constexpr uint16_t DISP_W = 296;
static constexpr uint16_t DISP_H = 128;
static constexpr size_t   FRAME_SIZE = (DISP_W / 8) * DISP_H; // 4736 bytes

static const char* DEFAULT_SERVER_URL = "http://your-mac.local:8790";
static const char* AP_SSID            = "AGY-E290-Setup";

EInkDisplay_VisionMasterE290 display;
Preferences prefs;
WebServer server(80);
DNSServer dnsServer;

uint8_t frameBuf[FRAME_SIZE];
uint8_t prevFrameBuf[FRAME_SIZE];
bool hasPrevFrame = false;
bool displayHasBaseFrame = false;
bool inFastMode = false;
uint8_t fastRefreshCount = 0;
uint8_t lastDiffPct = 100;
uint32_t totalRefreshCount = 0;

RTC_DATA_ATTR char lastHash[24] = "";
RTC_DATA_ATTR char lastServerIp[20] = "";
RTC_DATA_ATTR uint8_t failCount = 0;
RTC_DATA_ATTR int8_t rtcAlbumIdx = -1;

bool fsReady = false;
uint16_t albumSlotMask = 0;  // Bitmask of populated album slots (avoids LittleFS VFS open-error spam)
bool offlineAlbumPinned = false;
bool bleInited = false;
bool bleIsAway = false;
uint8_t bleMissCount = 0;
uint32_t lastBleScanMs = 0;

struct Config {
  String ssid;
  String pass;
  String serverUrl;
  String ssid2;
  String pass2;
  String serverUrl2;
  uint32_t sleepSec;
  bool stayAwake;
  bool bleEnabled;
  String bleTarget;
  int bleRssi;
  int bleAwaySlot;
  bool pocketMode;
} cfg;

String activeServerUrl;

// ---- Helpers ----

void loadConfig() {
  prefs.begin("e290cfg", true);
  cfg.ssid        = prefs.getString("ssid", "");
  cfg.pass        = prefs.getString("pass", "");
  cfg.serverUrl   = prefs.getString("url", DEFAULT_SERVER_URL);
  cfg.ssid2       = prefs.getString("ssid2", "");
  cfg.pass2       = prefs.getString("pass2", "");
  cfg.serverUrl2  = prefs.getString("url2", DEFAULT_SERVER_URL);
  cfg.sleepSec    = prefs.getUInt("sleep", 300);
  cfg.stayAwake   = prefs.getBool("awake_v2", true); // Always-On desktop mode by default
  cfg.bleEnabled  = prefs.getBool("ble_on", false);
  cfg.bleTarget   = prefs.getString("ble_tgt", "");
  cfg.bleRssi     = prefs.getInt("ble_rssi", -82);
  cfg.bleAwaySlot = prefs.getInt("ble_slot", 0);
  cfg.pocketMode  = prefs.getBool("pocket", false);
  prefs.end();
  if (cfg.serverUrl.isEmpty()) cfg.serverUrl = DEFAULT_SERVER_URL;
  if (cfg.serverUrl2.isEmpty()) cfg.serverUrl2 = cfg.serverUrl;
  activeServerUrl = cfg.serverUrl;
}

void savePocketMode(bool enabled) {
  cfg.pocketMode = enabled;
  prefs.begin("e290cfg", false);
  prefs.putBool("pocket", enabled);
  prefs.end();
}

void saveBleConfig(bool enabled, const String& target, int rssi, int awaySlot) {
  cfg.bleEnabled = enabled;
  cfg.bleTarget = target;
  cfg.bleRssi = rssi;
  cfg.bleAwaySlot = constrain(awaySlot, 0, ALBUM_MAX_SLOTS - 1);
  prefs.begin("e290cfg", false);
  prefs.putBool("ble_on", cfg.bleEnabled);
  prefs.putString("ble_tgt", cfg.bleTarget);
  prefs.putInt("ble_rssi", cfg.bleRssi);
  prefs.putInt("ble_slot", cfg.bleAwaySlot);
  prefs.end();
  bleMissCount = 0;
  if (!cfg.bleEnabled) {
    bleIsAway = false;
  }
}

void saveConfig(const String& ssid, const String& pass, const String& url,
                const String& ssid2, const String& pass2, const String& url2,
                uint32_t sleepSec, bool stayAwake) {
  prefs.begin("e290cfg", false);
  prefs.putString("ssid", ssid);
  prefs.putString("pass", pass);
  prefs.putString("url", url);
  prefs.putString("ssid2", ssid2);
  prefs.putString("pass2", pass2);
  prefs.putString("url2", url2);
  prefs.putUInt("sleep", sleepSec);
  prefs.putBool("awake", stayAwake);
  prefs.putBool("awake_v2", stayAwake);
  prefs.end();
}

int readBatteryMv() {
  pinMode(PIN_ADC_CTRL, OUTPUT);
  digitalWrite(PIN_ADC_CTRL, HIGH);
  delay(15);
  analogReadResolution(12);
  uint32_t sum = 0;
  for (int i = 0; i < 8; i++) {
    sum += analogReadMilliVolts(PIN_VBAT_ADC);
    delay(2);
  }
  digitalWrite(PIN_ADC_CTRL, LOW);
  // Vision Master E290 voltage divider ratio ~4.9 (390k / 100k)
  int mv = (int)((sum / 8.0f) * 4.9f);
  return mv;
}

int mvToPercent(int mv) {
  if (mv < 2500 || mv > 4500) return -1; // No battery / invalid reading
  if (mv >= 4180) return 100;
  if (mv <= 3300) return 0;
  return (int)(((mv - 3300) * 100) / (4180 - 3300));
}

void showStatusScreen(const char* title, const String& l1, const String& l2, const String& l3, const String& l4 = "") {
  esp_task_wdt_reset();
  Platform::VExtOn();
  display.fastmodeOff();
  display.landscape();
  display.setBackgroundColor(WHITE);
  display.clearMemory();

  display.fillRect(0, 0, DISP_W, 24, BLACK);
  display.setTextColor(WHITE);
  display.setTextSize(1);
  display.setCursor(8, 8);
  display.print(title);

  display.setTextColor(BLACK);
  display.setCursor(8, 34);
  display.print(l1);
  display.setCursor(8, 54);
  display.print(l2);
  display.setCursor(8, 74);
  display.print(l3);
  if (!l4.isEmpty()) {
    display.setCursor(8, 96);
    display.print(l4);
  }
  display.update();
  displayHasBaseFrame = true;
  hasPrevFrame = false;
  inFastMode = false;
  fastRefreshCount = 0;
  esp_task_wdt_reset();
}

uint8_t calcFrameDiffPercent() {
  if (!hasPrevFrame) return 100;
  uint32_t diffBits = 0;
  for (size_t i = 0; i < FRAME_SIZE; i++) {
    diffBits += __builtin_popcount((unsigned int)(frameBuf[i] ^ prevFrameBuf[i]));
  }
  return (uint8_t)((diffBits * 100UL) / (DISP_W * DISP_H));
}

void renderFrameBuffer(bool forceFull = false) {
  esp_task_wdt_reset();
  // Let any in-flight Wi-Fi TX finish before energizing the E-Ink charge pump (prevents battery brownout)
  delay(60);
  Platform::VExtOn();

  lastDiffPct = calcFrameDiffPercent();
  bool useFast = cfg.stayAwake && displayHasBaseFrame && hasPrevFrame &&
                 !forceFull && (fastRefreshCount < FULL_REFRESH_EVERY) &&
                 (lastDiffPct < FAST_MAX_DIFF_PCT);

  if (useFast) {
    if (!inFastMode) {
      display.fastmodeOn(false);
      inFastMode = true;
    }
    fastRefreshCount++;
  } else {
    display.fastmodeOff();
    inFastMode = false;
    fastRefreshCount = 0;
  }

  Serial.printf("[E290] Render: mode=%s diff=%u%% fastCount=%u/%u\n",
                useFast ? "FAST" : "FULL", lastDiffPct, fastRefreshCount, FULL_REFRESH_EVERY);

  display.landscape();
  display.setBackgroundColor(WHITE);
  display.clearMemory();
  display.drawBitmap(0, 0, frameBuf, DISP_W, DISP_H, BLACK);
  display.update();
  memcpy(prevFrameBuf, frameBuf, FRAME_SIZE);
  hasPrevFrame = true;
  displayHasBaseFrame = true;
  totalRefreshCount++;

  // Only cut VExt in deep-sleep mode when SX1262 LoRa RX is not active
  if (!cfg.stayAwake && !MeshCoreRx::isActive()) {
    Platform::VExtOff();
    displayHasBaseFrame = false;
    hasPrevFrame = false;
    inFastMode = false;
  }
  esp_task_wdt_reset();
}

// ---- LittleFS Offline Multi-Photo Album (up to 16 frames) ----

void albumInit() {
  fsReady = LittleFS.begin(true);
  albumSlotMask = 0;
  if (fsReady) {
    if (!LittleFS.exists("/album")) {
      LittleFS.mkdir("/album");
    }
    // Scan directory once to populate bitmask without triggering VFS open() errors on missing slots
    File dir = LittleFS.open("/album");
    if (dir && dir.isDirectory()) {
      File entry = dir.openNextFile();
      while (entry) {
        String nm = String(entry.name());
        int slash = nm.lastIndexOf('/');
        if (slash >= 0) nm = nm.substring(slash + 1);
        if (nm.endsWith(".bin")) {
          int idx = nm.substring(0, nm.length() - 4).toInt();
          if (idx >= 0 && idx < ALBUM_MAX_SLOTS && entry.size() == FRAME_SIZE) {
            albumSlotMask |= (uint16_t)(1U << idx);
          }
        }
        entry = dir.openNextFile();
      }
      dir.close();
    }
    Serial.printf("[E290] LittleFS Offline Album mounted (slots=%d, mask=0x%04X).\n",
                  __builtin_popcount((unsigned)albumSlotMask), albumSlotMask);
  } else {
    Serial.println("[E290] LittleFS mount failed!");
  }
}

String albumBinPath(int idx) { return "/album/" + String(idx) + ".bin"; }
String albumTxtPath(int idx) { return "/album/" + String(idx) + ".txt"; }

bool albumExists(int idx) {
  return fsReady && idx >= 0 && idx < ALBUM_MAX_SLOTS && ((albumSlotMask & (1U << idx)) != 0);
}

int albumCount() {
  if (!fsReady) return 0;
  return __builtin_popcount((unsigned)albumSlotMask);
}

String albumGetTitle(int idx) {
  if (!fsReady) return "";
  File f = LittleFS.open(albumTxtPath(idx), "r");
  if (!f) return "Slot #" + String(idx);
  String t = f.readString();
  f.close();
  t.trim();
  return t.isEmpty() ? ("Slot #" + String(idx)) : t;
}

int albumSave(int idx, const uint8_t* data, const String& title) {
  if (!fsReady) return -1;
  if (idx < 0 || idx >= ALBUM_MAX_SLOTS) {
    idx = -1;
    for (int i = 0; i < ALBUM_MAX_SLOTS; i++) {
      if (!albumExists(i)) {
        idx = i;
        break;
      }
    }
    if (idx < 0) idx = 0;
  }
  File f = LittleFS.open(albumBinPath(idx), "w");
  if (!f) return -1;
  size_t written = f.write(data, FRAME_SIZE);
  f.close();
  if (written != FRAME_SIZE) return -1;
  albumSlotMask |= (uint16_t)(1U << idx);

  File tf = LittleFS.open(albumTxtPath(idx), "w");
  if (tf) {
    String clean = title;
    clean.replace("\"", "'");
    clean.replace("\n", " ");
    clean.trim();
    if (clean.isEmpty()) clean = "Slot #" + String(idx);
    tf.print(clean.substring(0, 32));
    tf.close();
  }
  Serial.printf("[E290] Saved offline album slot %d (%s)\n", idx, title.c_str());
  return idx;
}

bool albumDelete(int idx) {
  if (!fsReady || idx < 0 || idx >= ALBUM_MAX_SLOTS) return false;
  bool ok = LittleFS.remove(albumBinPath(idx));
  LittleFS.remove(albumTxtPath(idx));
  albumSlotMask &= (uint16_t)(~(1U << idx));
  if (rtcAlbumIdx == idx) rtcAlbumIdx = -1;
  return ok;
}

bool albumShow(int idx, bool forceFull = true) {
  if (!albumExists(idx)) return false;
  File f = LittleFS.open(albumBinPath(idx), "r");
  if (!f) return false;
  size_t got = f.read(frameBuf, FRAME_SIZE);
  f.close();
  if (got != FRAME_SIZE) return false;
  rtcAlbumIdx = (int8_t)idx;
  offlineAlbumPinned = true;
  lastHash[0] = '\0'; // Ensure next return-to-live poll redraws instead of hitting HTTP 304
  Serial.printf("[E290] Showing offline album slot %d (%s)\n", idx, albumGetTitle(idx).c_str());
  renderFrameBuffer(forceFull);
  return true;
}

bool albumShowNext() {
  if (!fsReady) return false;
  for (int step = 1; step <= ALBUM_MAX_SLOTS; step++) {
    int cand = ((rtcAlbumIdx < 0 ? -1 : (int)rtcAlbumIdx) + step) % ALBUM_MAX_SLOTS;
    if (albumExists(cand)) {
      return albumShow(cand, true);
    }
  }
  return false;
}

bool decodeFramePayload(const String& body, uint8_t* outBuf) {
  if (body.length() == FRAME_SIZE) {
    memcpy(outBuf, body.c_str(), FRAME_SIZE);
    return true;
  }
  size_t outLen = 0;
  int rc = mbedtls_base64_decode(
    outBuf, FRAME_SIZE, &outLen,
    reinterpret_cast<const unsigned char*>(body.c_str()), body.length()
  );
  return (rc == 0 && outLen == FRAME_SIZE);
}

// ---- On-Device BLE Presence Radar (Lazy Init) ----

void ensureBleInit() {
  if (!bleInited) {
    NimBLEDevice::init("");
    bleInited = true;
    Serial.println("[E290] NimBLE stack initialized for presence radar.");
  }
}

bool isAppleBleDevice(const NimBLEAdvertisedDevice* dev) {
  if (!dev || !dev->haveManufacturerData()) return false;
  std::string md = dev->getManufacturerData();
  return md.size() >= 2 && (uint8_t)md[0] == 0x4C && (uint8_t)md[1] == 0x00;
}

bool scanBleForTarget(int durationSec, int& outBestRssi) {
  outBestRssi = -127;
  if (cfg.bleTarget.isEmpty()) return false;
  ensureBleInit();
  esp_task_wdt_reset();

  String needle = cfg.bleTarget;
  needle.toLowerCase();
  bool matchApple = (needle == "apple" || needle == "apple watch" || needle == "iphone");

  NimBLEScan* pScan = NimBLEDevice::getScan();
  pScan->setActiveScan(true);
  pScan->setInterval(120);
  pScan->setWindow(80);
  NimBLEScanResults found = pScan->getResults((uint32_t)durationSec * 1000UL, false);
  bool matched = false;
  for (int i = 0; i < found.getCount(); i++) {
    const NimBLEAdvertisedDevice* dev = found.getDevice(i);
    if (!dev) continue;
    String mac = String(dev->getAddress().toString().c_str());
    String name = String(dev->getName().c_str());
    mac.toLowerCase();
    name.toLowerCase();
    int rssi = dev->getRSSI();
    bool hit = (mac == needle) ||
               (!name.isEmpty() && name.indexOf(needle) >= 0) ||
               (matchApple && isAppleBleDevice(dev));
    if (hit) {
      if (rssi > outBestRssi) outBestRssi = rssi;
      if (rssi >= cfg.bleRssi) matched = true;
    }
  }
  pScan->clearResults();
  esp_task_wdt_reset();
  return matched;
}

void goDeepSleep(uint32_t seconds) {
  Serial.printf("[E290] Entering deep sleep for %lu s (0 = button wake only)\n", (unsigned long)seconds);
  Serial.flush();
  delay(250);
  WiFi.disconnect(true);
  WiFi.mode(WIFI_OFF);
  Platform::VExtOff();

  // Keep RTC peripherals powered so internal pull-ups stay active during deep sleep!
  esp_sleep_pd_config(ESP_PD_DOMAIN_RTC_PERIPH, ESP_PD_OPTION_ON);
  rtc_gpio_init(GPIO_NUM_21);
  rtc_gpio_set_direction(GPIO_NUM_21, RTC_GPIO_MODE_INPUT_ONLY);
  rtc_gpio_pullup_en(GPIO_NUM_21);
  rtc_gpio_pulldown_dis(GPIO_NUM_21);
  rtc_gpio_init(GPIO_NUM_0);
  rtc_gpio_set_direction(GPIO_NUM_0, RTC_GPIO_MODE_INPUT_ONLY);
  rtc_gpio_pullup_en(GPIO_NUM_0);
  rtc_gpio_pulldown_dis(GPIO_NUM_0);
  const uint64_t wakeMask = (1ULL << PIN_USER_BTN) | (1ULL << PIN_PRG_BTN);
  esp_sleep_enable_ext1_wakeup(wakeMask, ESP_EXT1_WAKEUP_ANY_LOW);

  if (seconds > 0) {
    esp_sleep_enable_timer_wakeup((uint64_t)seconds * 1000000ULL);
  }
  esp_deep_sleep_start();
}

// ---- Embedded Setup + Offline Badge Web UI ----

static const char SETUP_HTML[] PROGMEM = R"rawliteral(
<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>AGY-E290 设置与离线铭牌</title>
<style>
body{margin:0;padding:16px;font-family:-apple-system,sans-serif;background:#111;color:#eee;}
.card{background:#1b1e24;border:1px solid #2c313c;border-radius:12px;padding:16px;margin-bottom:14px;max-width:520px;margin-left:auto;margin-right:auto;}
h2{margin:0 0 10px;font-size:16px;}
label{display:block;font-size:12px;color:#9aa3b2;margin:8px 0 4px;}
input,select,textarea{width:100%;box-sizing:border-box;background:#0c0e12;color:#eee;border:1px solid #333;border-radius:8px;padding:8px;font-size:14px;}
button{margin-top:10px;background:#5ea1ff;color:#08101c;border:none;border-radius:8px;padding:10px 14px;font-weight:700;width:100%;font-size:14px;}
canvas{width:100%;max-width:296px;border:1px solid #666;background:#fff;display:block;margin:8px auto;image-rendering:pixelated;}
.tip{font-size:12px;color:#9aa3b2;margin-top:6px;}
</style></head><body>

<div class="card">
  <h2>1. 连接家里 / 公司双 Wi-Fi & Antigravity 服务</h2>
  <form method="POST" action="/save">
    <label>Wi-Fi 1（家里，2.4GHz）</label>
    <input name="ssid" value="__SSID__" required>
    <label>Wi-Fi 1 密码</label>
    <input name="pass" type="password" value="__PASS__">
    <label>Wi-Fi 1 服务端地址（填 http://your-mac.local:8790 可自动发现 IP）</label>
    <input name="url" value="__URL__" required>
    <hr style="border:none;border-top:1px solid #2c313c;margin:12px 0">
    <label>Wi-Fi 2（公司 / 手机热点，可选）</label>
    <input name="ssid2" value="__SSID2__" placeholder="留空则仅用 Wi-Fi 1">
    <label>Wi-Fi 2 密码</label>
    <input name="pass2" type="password" value="__PASS2__">
    <label>Wi-Fi 2 服务端地址（推荐 http://your-mac.local:8790）</label>
    <input name="url2" value="__URL2__" placeholder="http://your-mac.local:8790">
    <hr style="border:none;border-top:1px solid #2c313c;margin:12px 0">
    <label>唤醒刷新间隔（秒，建议 180~600）</label>
    <input name="sleep" type="number" value="__SLEEP__">
    <label>运行模式</label>
    <select name="awake">
      <option value="0" __SEL0__>省电深睡拉图（推荐，电池无线）</option>
      <option value="1" __SEL1__>常驻监听秒刷（适合插 USB 供电）</option>
    </select>
    <button type="submit">保存并重启连接</button>
  </form>
</div>

<div class="card">
  <h2>2. 离线铭牌 / 露营应急卡 / 挪车牌（0 耗电定格）</h2>
  <label>大标题</label>
  <input id="t" value="临时停车 · 请联系挪车">
  <label>正文（最多 3 行，支持任意中文）</label>
  <textarea id="b" rows="3">138-0000-0000
马上过来，抱歉打扰！</textarea>
  <label>或者选一张本地图片（可选，覆盖文字）</label>
  <input id="img" type="file" accept="image/*">
  <canvas id="cv" width="296" height="128"></canvas>
  <button type="button" onclick="sendOffline()">推送到墨水屏并休眠定格</button>
  <div class="tip" id="st">修改文字即时预览，推送后自动 0 耗电定格；按机身 User 键唤醒。</div>
</div>

<div class="card">
  <h2>3. 无线固件升级 (Web OTA · v__FWVER__)</h2>
  <form method="POST" action="/update" enctype="multipart/form-data">
    <label>选择 PlatformIO 编译的 firmware.bin</label>
    <input type="file" name="firmware" accept=".bin" required>
    <button type="submit">开始无线 OTA 升级</button>
  </form>
  <div class="tip">升级完成后设备会自动重启，无需插线或按 BOOT 键。</div>
</div>

<script>
const cv=document.getElementById('cv'), ctx=cv.getContext('2d');
let loadedImg=null;
function drawPreview(){
  ctx.fillStyle='#fff'; ctx.fillRect(0,0,296,128);
  if(loadedImg){
    const s=Math.max(296/loadedImg.width, 128/loadedImg.height);
    const w=loadedImg.width*s, h=loadedImg.height*s;
    ctx.drawImage(loadedImg, (296-w)/2, (128-h)/2, w, h);
    return;
  }
  ctx.strokeStyle='#000'; ctx.lineWidth=2; ctx.strokeRect(3,3,290,122);
  ctx.fillStyle='#000'; ctx.textAlign='center';
  ctx.font='bold 20px -apple-system,"PingFang SC",sans-serif';
  ctx.fillText(document.getElementById('t').value, 148, 34);
  ctx.beginPath(); ctx.moveTo(16,46); ctx.lineTo(280,46); ctx.stroke();
  ctx.font='15px -apple-system,"PingFang SC",sans-serif';
  const lines=document.getElementById('b').value.split('\n');
  lines.slice(0,3).forEach((ln,i)=>ctx.fillText(ln, 148, 70+i*22));
}
document.getElementById('t').oninput=()=>{loadedImg=null;drawPreview();};
document.getElementById('b').oninput=()=>{loadedImg=null;drawPreview();};
document.getElementById('img').onchange=(e)=>{
  const f=e.target.files[0]; if(!f) return;
  const im=new Image();
  im.onload=()=>{loadedImg=im;drawPreview();};
  im.src=URL.createObjectURL(f);
};
drawPreview();

async function sendOffline(){
  const imgData=ctx.getImageData(0,0,296,128).data;
  // Floyd-Steinberg dithering to 1-bit (bit=1 -> BLACK)
  const gray=new Float32Array(296*128);
  for(let i=0;i<296*128;i++) gray[i]=0.299*imgData[i*4]+0.587*imgData[i*4+1]+0.114*imgData[i*4+2];
  const out=new Uint8Array(4736);
  for(let y=0;y<128;y++){
    for(let x=0;x<296;x++){
      const idx=y*296+x;
      const old=gray[idx];
      const nw=old<150?0:255;
      const err=old-nw;
      if(nw===0) out[(y*37)+(x>>3)] |= (0x80>>(x&7));
      if(loadedImg){
        if(x+1<296) gray[idx+1]+=err*7/16;
        if(y+1<128){
          if(x>0) gray[idx+295]+=err*3/16;
          gray[idx+296]+=err*5/16;
          if(x+1<296) gray[idx+297]+=err*1/16;
        }
      }
    }
  }
  document.getElementById('st').textContent='正在推送刷新墨水屏...';
  const r=await fetch('/offline_frame',{method:'POST',headers:{'Content-Type':'application/octet-stream'},body:out});
  document.getElementById('st').textContent=r.ok?'已刷屏并进入 0 耗电定格！':'推送失败';
}
</script></body></html>
)rawliteral";

String buildSetupHtml() {
  String html = FPSTR(SETUP_HTML);
  html.replace("__SSID__", cfg.ssid);
  html.replace("__PASS__", cfg.pass);
  html.replace("__URL__", cfg.serverUrl);
  html.replace("__SSID2__", cfg.ssid2);
  html.replace("__PASS2__", cfg.pass2);
  html.replace("__URL2__", cfg.serverUrl2);
  html.replace("__SLEEP__", String(cfg.sleepSec));
  html.replace("__SEL0__", cfg.stayAwake ? "" : "selected");
  html.replace("__SEL1__", cfg.stayAwake ? "selected" : "");
  html.replace("__FWVER__", FW_VERSION);
  return html;
}

void registerWebRoutes(bool sleepAfterOfflineFrame) {
  server.on("/", HTTP_GET, []() {
    server.send(200, "text/html; charset=utf-8", buildSetupHtml());
  });

  server.on("/save", HTTP_POST, []() {
    String ssid  = server.arg("ssid");
    String pass  = server.arg("pass");
    String url   = server.arg("url");
    String ssid2 = server.arg("ssid2");
    String pass2 = server.arg("pass2");
    String url2  = server.arg("url2");
    uint32_t slp = server.arg("sleep").toInt();
    bool awake   = server.arg("awake") == "1";
    if (url.endsWith("/")) url.remove(url.length() - 1);
    if (url2.endsWith("/")) url2.remove(url2.length() - 1);
    if (url2.isEmpty()) url2 = url;
    saveConfig(ssid, pass, url, ssid2, pass2, url2, slp, awake);
    lastHash[0] = '\0';
    server.send(200, "text/html; charset=utf-8",
                "<h3>Saved! Rebooting E290...</h3><p>Wi-Fi 1: " + ssid + "<br>Wi-Fi 2: " + ssid2 + "</p>");
    delay(800);
    ESP.restart();
  });

  server.on("/offline_frame", HTTP_POST, [sleepAfterOfflineFrame]() {
    if (server.hasArg("plain")) {
      String body = server.arg("plain");
      if (body.length() == FRAME_SIZE) {
        memcpy(frameBuf, body.c_str(), FRAME_SIZE);
        server.send(200, "text/plain", "OK");
        delay(200);
        renderFrameBuffer();
        if (sleepAfterOfflineFrame) {
          goDeepSleep(0); // Indefinite deep sleep until User Button pressed
        }
        return;
      }
    }
    server.send(400, "text/plain", "Expected 4736 bytes");
  });

  server.on("/push", HTTP_POST, []() {
    if (server.hasArg("plain")) {
      String body = server.arg("plain");
      bool ok = false;
      if (body.length() == FRAME_SIZE) {
        memcpy(frameBuf, body.c_str(), FRAME_SIZE);
        ok = true;
      } else {
        // Base64-encoded 4736-byte frame (avoids NUL-byte truncation in Arduino String!)
        size_t outLen = 0;
        int rc = mbedtls_base64_decode(
          frameBuf, FRAME_SIZE, &outLen,
          reinterpret_cast<const unsigned char*>(body.c_str()), body.length()
        );
        if (rc == 0 && outLen == FRAME_SIZE) {
          ok = true;
        }
      }
      if (ok) {
        if (server.hasHeader("X-Frame-Hash")) {
          String h = server.header("X-Frame-Hash");
          strncpy(lastHash, h.c_str(), sizeof(lastHash) - 1);
          lastHash[sizeof(lastHash) - 1] = '\0';
        }
        bool forceFull = server.hasHeader("X-Refresh-Mode") && server.header("X-Refresh-Mode") == "full";
        offlineAlbumPinned = false;
        bleIsAway = false;
        server.send(200, "text/plain", "OK");
        delay(30);
        Serial.printf("[E290] Live /push received (full=%d) -> refreshing screen!\n", forceFull ? 1 : 0);
        renderFrameBuffer(forceFull);
        return;
      }
    }
    server.send(400, "text/plain", "Expected 4736 bytes (raw or base64)");
  });

  // Offline Flash Album APIs (up to 16 frames in LittleFS)
  server.on("/api/album", HTTP_GET, []() {
    String json = "{\"max\":" + String(ALBUM_MAX_SLOTS) +
                  ",\"count\":" + String(albumCount()) +
                  ",\"active\":" + String((int)rtcAlbumIdx) +
                  ",\"pinned\":" + String(offlineAlbumPinned ? "true" : "false") +
                  ",\"slots\":[";
    bool first = true;
    for (int i = 0; i < ALBUM_MAX_SLOTS; i++) {
      if (albumExists(i)) {
        if (!first) json += ",";
        first = false;
        json += "{\"idx\":" + String(i) + ",\"title\":\"" + albumGetTitle(i) + "\"}";
      }
    }
    json += "]}";
    server.send(200, "application/json; charset=utf-8", json);
  });

  server.on("/api/album/save", HTTP_POST, []() {
    if (!server.hasArg("plain")) {
      server.send(400, "application/json", "{\"ok\":false,\"error\":\"empty body\"}");
      return;
    }
    static uint8_t tmpBuf[FRAME_SIZE];
    if (!decodeFramePayload(server.arg("plain"), tmpBuf)) {
      server.send(400, "application/json", "{\"ok\":false,\"error\":\"invalid 4736-byte frame\"}");
      return;
    }
    int reqIdx = server.hasArg("idx") ? server.arg("idx").toInt() : -1;
    String title = server.hasArg("title") ? server.arg("title") : "";
    int savedIdx = albumSave(reqIdx, tmpBuf, title);
    if (savedIdx < 0) {
      server.send(500, "application/json", "{\"ok\":false,\"error\":\"LittleFS write failed\"}");
      return;
    }
    server.send(200, "application/json", "{\"ok\":true,\"idx\":" + String(savedIdx) + ",\"count\":" + String(albumCount()) + "}");
  });

  server.on("/api/album/show", HTTP_POST, []() {
    int idx = server.hasArg("idx") ? server.arg("idx").toInt() : -1;
    server.send(200, "application/json", "{\"ok\":true}");
    delay(30);
    if (idx >= 0) albumShow(idx, true);
    else albumShowNext();
  });

  server.on("/api/album/delete", HTTP_POST, []() {
    int idx = server.hasArg("idx") ? server.arg("idx").toInt() : -1;
    bool ok = albumDelete(idx);
    server.send(200, "application/json", String("{\"ok\":") + (ok ? "true" : "false") + ",\"count\":" + String(albumCount()) + "}");
  });

  // BLE Presence Radar APIs
  server.on("/api/ble/config", HTTP_GET, []() {
    String json = "{";
    json += "\"enabled\":" + String(cfg.bleEnabled ? "true" : "false") + ",";
    json += "\"target\":\"" + cfg.bleTarget + "\",";
    json += "\"rssi\":" + String(cfg.bleRssi) + ",";
    json += "\"away_slot\":" + String(cfg.bleAwaySlot) + ",";
    json += "\"is_away\":" + String(bleIsAway ? "true" : "false");
    json += "}";
    server.send(200, "application/json", json);
  });

  server.on("/api/ble/config", HTTP_POST, []() {
    bool en = server.hasArg("enabled") ? (server.arg("enabled") == "1" || server.arg("enabled") == "true") : cfg.bleEnabled;
    String tgt = server.hasArg("target") ? server.arg("target") : cfg.bleTarget;
    int rssi = server.hasArg("rssi") ? server.arg("rssi").toInt() : cfg.bleRssi;
    int slot = server.hasArg("away_slot") ? server.arg("away_slot").toInt() : cfg.bleAwaySlot;
    tgt.trim();
    saveBleConfig(en, tgt, rssi, slot);
    server.send(200, "application/json", "{\"ok\":true}");
  });

  server.on("/api/ble/scan", HTTP_GET, []() {
    ensureBleInit();
    esp_task_wdt_reset();
    NimBLEScan* pScan = NimBLEDevice::getScan();
    pScan->setActiveScan(true);
    pScan->setInterval(120);
    pScan->setWindow(80);
    NimBLEScanResults found = pScan->getResults(3000, false);

    String json = "{\"devices\":[";
    bool first = true;
    int total = found.getCount();
    int emitted = 0;
    for (int i = 0; i < total && emitted < 24; i++) {
      const NimBLEAdvertisedDevice* dev = found.getDevice(i);
      if (!dev) continue;
      String name = String(dev->getName().c_str());
      String mac = String(dev->getAddress().toString().c_str());
      int rssi = dev->getRSSI();
      name.replace("\"", "'");
      name.replace("\\", "");
      if (name.isEmpty() && isAppleBleDevice(dev)) {
        name = "Apple";
      }
      if (name.isEmpty() && rssi < -75) continue; // Keep named devices + very close unnamed beacons
      if (!first) json += ",";
      first = false;
      json += "{\"name\":\"" + name + "\",\"mac\":\"" + mac + "\",\"rssi\":" + String(rssi) + "}";
      emitted++;
    }
    json += "]}";
    pScan->clearResults();
    esp_task_wdt_reset();
    server.send(200, "application/json; charset=utf-8", json);
  });

  // Switch between Desk Wi-Fi Mode and Pocket BLE Companion Mode (reboots cleanly into target mode)
  server.on("/api/mode", HTTP_POST, []() {
    bool pocket = server.hasArg("pocket") && (server.arg("pocket") == "1" || server.arg("pocket") == "true");
    savePocketMode(pocket);
    server.send(200, "application/json", pocket ? "{\"ok\":true,\"mode\":\"pocket_ble\"}" : "{\"ok\":true,\"mode\":\"desk_wifi\"}");
    delay(250);
    ESP.restart();
  });

  // Pocket Mode Preferences (Privacy Shield auto-hide minutes & AI-only filter)
  server.on("/api/pocket/config", HTTP_GET, []() {
    PocketBle::loadFilterPref();
    String json = "{";
    json += "\"privacy_min\":" + String(PocketBle::getPrivacyMin()) + ",";
    json += "\"ai_only\":" + String(PocketBle::getFilterAiOnly() ? "true" : "false");
    json += "}";
    server.send(200, "application/json", json);
  });

  server.on("/api/pocket/config", HTTP_POST, []() {
    PocketBle::loadFilterPref();
    if (server.hasArg("privacy_min")) {
      int pm = constrain(server.arg("privacy_min").toInt(), 0, 120);
      PocketBle::savePrivacyMin((uint16_t)pm);
    }
    if (server.hasArg("ai_only")) {
      bool ao = (server.arg("ai_only") == "1" || server.arg("ai_only") == "true");
      PocketBle::saveFilterPref(ao);
    }
    server.send(200, "application/json", "{\"ok\":true}");
  });

  // On-Board SX1262 Passive MeshCore RX-Only Configuration API
  server.on("/api/lora_rx/config", HTTP_GET, []() {
    const auto& rc = MeshCoreRx::getConfig();
    String chEsc = rc.customChannel;
    chEsc.replace("\"", "'");
    String json = "{";
    json += "\"enabled\":" + String(rc.enabled ? "true" : "false") + ",";
    json += "\"active\":" + String(MeshCoreRx::isActive() ? "true" : "false") + ",";
    json += "\"init_code\":" + String(MeshCoreRx::getInitCode()) + ",";
    json += "\"freq\":" + String(rc.freqMhz, 3) + ",";
    json += "\"bw\":" + String(rc.bwKhz, 1) + ",";
    json += "\"sf\":" + String(rc.sf) + ",";
    json += "\"cr\":" + String(rc.cr) + ",";
    json += "\"custom_channel\":\"" + chEsc + "\",";
    json += "\"has_custom_psk\":" + String(rc.customPskB64.isEmpty() ? "false" : "true") + ",";
    json += "\"rx_pkts\":" + String((unsigned long)MeshCoreRx::getTotalPkts()) + ",";
    json += "\"rx_advs\":" + String((unsigned long)MeshCoreRx::getAdvPkts()) + ",";
    json += "\"rx_msgs\":" + String((unsigned long)MeshCoreRx::getMsgPkts()) + ",";
    json += "\"last_rssi\":" + String(MeshCoreRx::getLastRssi(), 1) + ",";
    json += "\"last_snr\":" + String(MeshCoreRx::getLastSnr(), 1);
    json += "}";
    server.send(200, "application/json; charset=utf-8", json);
  });

  server.on("/api/lora_rx/config", HTTP_POST, []() {
    const auto& cur = MeshCoreRx::getConfig();
    bool en    = server.hasArg("enabled") ? (server.arg("enabled") == "1" || server.arg("enabled") == "true") : cur.enabled;
    float freq = server.hasArg("freq") ? server.arg("freq").toFloat() : cur.freqMhz;
    float bw   = server.hasArg("bw") ? server.arg("bw").toFloat() : cur.bwKhz;
    uint8_t sf = server.hasArg("sf") ? (uint8_t)server.arg("sf").toInt() : cur.sf;
    uint8_t cr = server.hasArg("cr") ? (uint8_t)server.arg("cr").toInt() : cur.cr;
    String ch  = server.hasArg("custom_channel") ? server.arg("custom_channel") : cur.customChannel;
    String psk = server.hasArg("custom_psk") ? server.arg("custom_psk") : cur.customPskB64;
    ch.trim();
    psk.trim();
    MeshCoreRx::saveConfig(en, freq, bw, sf, cr, ch, psk);
    bool ok = en ? MeshCoreRx::begin() : (MeshCoreRx::stop(), true);
    server.send(200, "application/json", String("{\"ok\":") + (ok ? "true" : "false") +
                ",\"active\":" + (MeshCoreRx::isActive() ? "true" : "false") +
                ",\"init_code\":" + String(MeshCoreRx::getInitCode()) + "}");
  });

  // Device status / telemetry JSON API
  server.on("/api/info", HTTP_GET, []() {
    int mv = readBatteryMv();
    int pct = mvToPercent(mv);
    PocketBle::loadFilterPref();
    String json = "{";
    json += "\"fw\":\"" FW_VERSION "\",";
    json += "\"ip\":\"" + WiFi.localIP().toString() + "\",";
    json += "\"rssi\":" + String(WiFi.RSSI()) + ",";
    json += "\"uptime_s\":" + String(millis() / 1000UL) + ",";
    json += "\"stay_awake\":" + String(cfg.stayAwake ? "true" : "false") + ",";
    json += "\"battery_mv\":" + String(mv) + ",";
    json += "\"battery_pct\":" + String(pct) + ",";
    json += "\"refreshes\":" + String(totalRefreshCount) + ",";
    json += "\"fast_since_full\":" + String(fastRefreshCount) + ",";
    json += "\"last_diff_pct\":" + String(lastDiffPct) + ",";
    json += "\"album_count\":" + String(albumCount()) + ",";
    json += "\"album_pinned\":" + String(offlineAlbumPinned ? "true" : "false") + ",";
    json += "\"ble_enabled\":" + String(cfg.bleEnabled ? "true" : "false") + ",";
    json += "\"ble_away\":" + String(bleIsAway ? "true" : "false") + ",";
    json += "\"privacy_min\":" + String(PocketBle::getPrivacyMin()) + ",";
    json += "\"lora_rx_active\":" + String(MeshCoreRx::isActive() ? "true" : "false") + ",";
    json += "\"lora_rx_freq\":" + String(MeshCoreRx::getConfig().freqMhz, 3) + ",";
    json += "\"lora_rx_pkts\":" + String((unsigned long)MeshCoreRx::getTotalPkts()) + ",";
    json += "\"lora_rx_msgs\":" + String((unsigned long)MeshCoreRx::getMsgPkts()) + ",";
    json += "\"lora_rx_snr\":" + String(MeshCoreRx::getLastSnr(), 1);
    json += "}";
    server.send(200, "application/json", json);
  });

  // Web OTA firmware upload endpoint (GET form or POST multipart firmware.bin)
  server.on("/update", HTTP_GET, []() {
    String html = "<!doctype html><html><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
                  "<title>E290 OTA Update</title></head><body style='font-family:sans-serif;background:#111;color:#eee;padding:24px'>"
                  "<h2>E290 Web OTA (Current: v" FW_VERSION ")</h2>"
                  "<form method='POST' action='/update' enctype='multipart/form-data'>"
                  "<input type='file' name='firmware' accept='.bin' required><br><br>"
                  "<button type='submit' style='padding:10px 18px;font-size:15px'>Upload & Flash</button></form></body></html>";
    server.send(200, "text/html; charset=utf-8", html);
  });

  server.on(
    "/update",
    HTTP_POST,
    []() {
      bool ok = !Update.hasError();
      server.sendHeader("Connection", "close");
      server.send(ok ? 200 : 500, "text/plain", ok ? "OTA OK! Rebooting...\n" : "OTA FAILED!\n");
      delay(400);
      if (ok) {
        ESP.restart();
      }
    },
    []() {
      HTTPUpload& upload = server.upload();
      esp_task_wdt_reset();
      if (upload.status == UPLOAD_FILE_START) {
        Serial.printf("[E290] OTA Start: %s\n", upload.filename.c_str());
        if (!Update.begin(UPDATE_SIZE_UNKNOWN)) {
          Update.printError(Serial);
        }
      } else if (upload.status == UPLOAD_FILE_WRITE) {
        if (Update.write(upload.buf, upload.currentSize) != upload.currentSize) {
          Update.printError(Serial);
        }
      } else if (upload.status == UPLOAD_FILE_END) {
        if (Update.end(true)) {
          Serial.printf("[E290] OTA Success: %u bytes\n", upload.totalSize);
        } else {
          Update.printError(Serial);
        }
      }
    }
  );

  // Captive portal redirect for unknown URLs (helps iOS/Android auto-open setup UI!)
  if (sleepAfterOfflineFrame) {
    server.onNotFound([]() {
      server.sendHeader("Location", "http://192.168.4.1/", true);
      server.send(302, "text/plain", "");
    });
  }

  const char* hdrs[] = {"X-Frame-Hash", "X-Refresh-Mode"};
  server.collectHeaders(hdrs, 2);
}

void runSetupPortal() {
  // Cleanly stop any existing STA WebServer before switching into AP Captive Portal!
  server.stop();
  WiFi.disconnect(true);
  delay(120);

  WiFi.mode(WIFI_AP);
  WiFi.softAP(AP_SSID);
  delay(100);
  IPAddress ip = WiFi.softAPIP();
  dnsServer.start(53, "*", ip);
  Serial.printf("[E290] Setup Captive Portal started: %s (%s)\n", AP_SSID, ip.toString().c_str());

  showStatusScreen(
    "E290 SETUP & OFFLINE BADGE",
    String("Wi-Fi: ") + AP_SSID + " (Open)",
    String("URL:   http://") + ip.toString(),
    "1) Config Home/Office Wi-Fi",
    "2) Or push offline badge / card"
  );

  registerWebRoutes(true);
  server.begin();

  uint32_t startMs = millis();
  while (true) {
    esp_task_wdt_reset();
    dnsServer.processNextRequest();
    server.handleClient();
    // Auto-sleep after 10 min idle in setup portal to protect battery
    if (millis() - startMs > 10UL * 60UL * 1000UL) {
      dnsServer.stop();
      goDeepSleep(0);
    }
    delay(5);
  }
}

// ---- Poll Mac Display Server ----

// Resolve http://<name>.local:port using cached IP first (0ms), falling back to ESPmDNS only when needed
String resolveServerUrl(const String& rawUrl, bool forceMdns = false) {
  int schemeIdx = rawUrl.indexOf("://");
  int hostStart = (schemeIdx >= 0) ? schemeIdx + 3 : 0;
  int colonIdx  = rawUrl.indexOf(':', hostStart);
  int slashIdx  = rawUrl.indexOf('/', hostStart);
  int hostEnd   = rawUrl.length();
  if (colonIdx >= 0 && (slashIdx < 0 || colonIdx < slashIdx)) hostEnd = colonIdx;
  else if (slashIdx >= 0) hostEnd = slashIdx;

  String host = rawUrl.substring(hostStart, hostEnd);
  if (host.endsWith(".local")) {
    // Fast path: reuse RAM/NVS cached IP immediately (eliminates 2.5s mDNS stall on every button press!)
    if (!forceMdns) {
      if (lastServerIp[0] == '\0') {
        prefs.begin("e290cfg", true);
        String savedIp = prefs.getString("lastip", "");
        prefs.end();
        if (!savedIp.isEmpty()) {
          strncpy(lastServerIp, savedIp.c_str(), sizeof(lastServerIp) - 1);
          lastServerIp[sizeof(lastServerIp) - 1] = '\0';
        }
      }
      if (lastServerIp[0] != '\0') {
        return rawUrl.substring(0, hostStart) + String(lastServerIp) + rawUrl.substring(hostEnd);
      }
    }

    String mdnsName = host.substring(0, host.length() - 6);
    IPAddress resolved(0, 0, 0, 0);
    if (MDNS.begin("agy-e290")) {
      resolved = MDNS.queryHost(mdnsName.c_str(), 1200);
      MDNS.end();
    }
    if (resolved != IPAddress(0, 0, 0, 0)) {
      String ipStr = resolved.toString();
      if (ipStr != String(lastServerIp)) {
        strncpy(lastServerIp, ipStr.c_str(), sizeof(lastServerIp) - 1);
        lastServerIp[sizeof(lastServerIp) - 1] = '\0';
        prefs.begin("e290cfg", false);
        if (prefs.getString("lastip", "") != ipStr) {
          prefs.putString("lastip", ipStr);
        }
        prefs.end();
      }
      String out = rawUrl.substring(0, hostStart) + ipStr + rawUrl.substring(hostEnd);
      Serial.printf("[E290] mDNS %s -> %s\n", host.c_str(), ipStr.c_str());
      return out;
    }
    if (lastServerIp[0] != '\0') {
      return rawUrl.substring(0, hostStart) + String(lastServerIp) + rawUrl.substring(hostEnd);
    }
  }
  return rawUrl;
}

uint32_t dynamicPollSec = 0; // Optional dynamic interval from server (e.g. 30s during Pomodoro)
uint8_t lowBatHits = 0;

bool pollServerAndRender(uint32_t& outSleepSec, uint32_t& outForceSleepSec, const char* btnAction = "") {
  outSleepSec = cfg.sleepSec;
  outForceSleepSec = 0;

  int mv = readBatteryMv();
  int pct = mvToPercent(mv);
  if (mv >= 2500 && mv <= LOW_BAT_GUARD_MV) {
    lowBatHits++;
  } else {
    lowBatHits = 0;
  }

  // Fresh WiFiClient per attempt avoids stale socket state; attempt 2 re-runs mDNS if DHCP IP changed
  int code = -1;
  for (int attempt = 1; attempt <= 3; attempt++) {
    String baseUrl = resolveServerUrl(activeServerUrl, attempt == 2);
    String url = baseUrl + "/frame.bin?hash=" + String(lastHash);
    if (pct >= 0) {
      url += "&bat=" + String(pct) + "&mv=" + String(mv);
    }
    if (btnAction && btnAction[0] != '\0') {
      url += "&btn=" + String(btnAction);
    }
    if (attempt == 1) {
      Serial.printf("[E290] GET %s\n", url.c_str());
    }
    WiFiClient client;
    HTTPClient http;
    http.setReuse(false);
    http.setConnectTimeout(4000);
    http.setTimeout(8000);
    const char* headerKeys[] = {"X-Frame-Hash", "X-Sleep-Seconds", "X-Refresh-Mode", "X-Force-Sleep"};
    http.collectHeaders(headerKeys, 4);

    if (!http.begin(client, url)) {
      Serial.println("[E290] http.begin failed");
      return false;
    }

    code = http.GET();
    Serial.printf("[E290] Attempt %d HTTP %d (%s)\n", attempt, code, http.errorToString(code).c_str());

    if (http.hasHeader("X-Sleep-Seconds")) {
      uint32_t srvSleep = (uint32_t)http.header("X-Sleep-Seconds").toInt();
      outSleepSec = srvSleep;
      dynamicPollSec = (srvSleep >= 15 && srvSleep <= 3600) ? srvSleep : 0;
    }
    if (http.hasHeader("X-Force-Sleep")) {
      outForceSleepSec = (uint32_t)http.header("X-Force-Sleep").toInt();
    }

    if (code == 304) {
      Serial.println("[E290] Frame unchanged (304), skipping e-ink refresh.");
      http.end();
      failCount = 0;
      return true;
    }

    if (code == 200) {
      int len = http.getSize();
      if (len != (int)FRAME_SIZE) {
        Serial.printf("[E290] Unexpected frame length: %d\n", len);
        http.end();
        return false;
      }
      WiFiClient* stream = http.getStreamPtr();
      size_t got = 0;
      uint32_t t0 = millis();
      while (got < FRAME_SIZE && millis() - t0 < 8000) {
        size_t avail = stream->available();
        if (avail > 0) {
          size_t toRead = min(avail, FRAME_SIZE - got);
          got += stream->readBytes(frameBuf + got, toRead);
        } else {
          delay(2);
        }
      }
      String newHash = http.hasHeader("X-Frame-Hash") ? http.header("X-Frame-Hash") : "";
      bool forceFull = http.hasHeader("X-Refresh-Mode") && http.header("X-Refresh-Mode") == "full";
      http.end();

      if (got == FRAME_SIZE) {
        // Stagger peak currents on battery: shut down Wi-Fi radio BEFORE firing E-Ink charge pump!
        if (!cfg.stayAwake) {
          WiFi.disconnect(true);
          WiFi.mode(WIFI_OFF);
          delay(100); // Let 3.3V rail & decoupling caps fully recover before VExtOn()
        }
        renderFrameBuffer(forceFull);
        if (!newHash.isEmpty()) {
          strncpy(lastHash, newHash.c_str(), sizeof(lastHash) - 1);
          lastHash[sizeof(lastHash) - 1] = '\0';
        }
        failCount = 0;
        return true;
      }
      return false;
    }

    http.end();
    if (attempt < 3) {
      delay(350 * attempt);
    }
  }
  return false;
}

bool tryConnectSingle(const String& ssid, const String& pass, uint32_t timeoutMs) {
  if (ssid.isEmpty()) return false;
  WiFi.persistent(false);
  WiFi.setAutoReconnect(true);
  // Balanced modem sleep cuts idle battery draw ~4x (preventing LiPo sag/brownout) with <100ms DTIM wake
  WiFi.setSleep(WIFI_PS_MIN_MODEM);
  WiFi.begin(ssid.c_str(), pass.c_str());
  // 15 dBm sweet spot: cuts TX peak spikes nearly in half vs 19.5 dBm while keeping strong indoor range
  WiFi.setTxPower(WIFI_POWER_15dBm);
  Serial.printf("[E290] Trying Wi-Fi: %s", ssid.c_str());
  uint32_t t0 = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - t0 < timeoutMs) {
    esp_task_wdt_reset();
    delay(200);
    Serial.print(".");
  }
  Serial.println();
  if (WiFi.status() == WL_CONNECTED) {
    delay(150); // Let DHCP/ARP settle before first TCP SYN
    Serial.printf("[E290] Connected to %s! IP: %s RSSI: %d\n",
                  ssid.c_str(), WiFi.localIP().toString().c_str(), WiFi.RSSI());
    return true;
  }
  WiFi.disconnect(false);
  return false;
}

bool connectHomeWiFi() {
  WiFi.mode(WIFI_STA);
  if (tryConnectSingle(cfg.ssid, cfg.pass, cfg.ssid2.isEmpty() ? 12000 : 7500)) {
    activeServerUrl = cfg.serverUrl;
    return true;
  }
  if (!cfg.ssid2.isEmpty() && tryConnectSingle(cfg.ssid2, cfg.pass2, 8000)) {
    activeServerUrl = cfg.serverUrl2;
    return true;
  }
  return false;
}

// ---- Main Entry ----

uint32_t lastPollMs = 0;
uint32_t lastWifiCheckMs = 0;
bool lastPollOk = true;

void setup() {
  // 160 MHz CPU sweet spot: full Wi-Fi/SPI speed with ~35% lower power & zero battery brownout
  setCpuFrequencyMhz(160);
  // 60s hardware watchdog (Meshtastic-style continuous stability)
#if ESP_IDF_VERSION_MAJOR >= 5
  esp_task_wdt_config_t wdt_cfg = {
    .timeout_ms = WDT_TIMEOUT_SEC * 1000,
    .idle_core_mask = 0,
    .trigger_panic = true,
  };
  if (esp_task_wdt_init(&wdt_cfg) == ESP_ERR_INVALID_STATE) {
    esp_task_wdt_reconfigure(&wdt_cfg);
  }
#else
  esp_task_wdt_init(WDT_TIMEOUT_SEC, true);
#endif
  esp_task_wdt_add(NULL);
  Serial.begin(115200);
  delay(120);

  rtc_gpio_deinit(GPIO_NUM_21);
  rtc_gpio_deinit(GPIO_NUM_0);
  pinMode(PIN_USER_BTN, INPUT_PULLUP);
  pinMode(PIN_PRG_BTN, INPUT_PULLUP);
  loadConfig();
  albumInit();

  // Detect which button woke us from deep sleep
  const char* wakeBtn = "";
  esp_sleep_wakeup_cause_t cause = esp_sleep_get_wakeup_cause();
  if (cause == ESP_SLEEP_WAKEUP_EXT1) {
    uint64_t mask = esp_sleep_get_ext1_wakeup_status();
    if (mask & (1ULL << PIN_USER_BTN)) wakeBtn = "c";
    else if (mask & (1ULL << PIN_PRG_BTN)) wakeBtn = "p";
  }

  // Hold C button (GPIO 21) on boot/wake for >1.2s -> Setup & Offline Badge AP
  if (digitalRead(PIN_USER_BTN) == LOW) {
    uint32_t holdStart = millis();
    while (digitalRead(PIN_USER_BTN) == LOW && millis() - holdStart < 1500) {
      delay(20);
    }
    if (millis() - holdStart >= 1200) {
      runSetupPortal();
    }
  }

  // Pocket BLE Companion Mode (explicitly saved, Wi-Fi stays OFF for ~2x battery life!)
  if (cfg.pocketMode) {
    Serial.println("[E290] Booting directly into Pocket BLE Companion Mode (ANCS + GATT)...");
    WiFi.mode(WIFI_OFF);
    PocketBle::runPocketModeLoop(PIN_USER_BTN, PIN_PRG_BTN);
  }

  // First boot (no Wi-Fi saved yet) -> Setup AP
  if (cfg.ssid.isEmpty()) {
    runSetupPortal();
  }

  if (!connectHomeWiFi()) {
    failCount++;
    // If woken by P button outside Wi-Fi and Offline Album has photos -> flip next offline photo!
    if (strcmp(wakeBtn, "p") == 0 && albumCount() > 0) {
      albumShowNext();
      if (!cfg.stayAwake) {
        goDeepSleep(0);
      }
    }
    if (!cfg.stayAwake) {
      // Battery deep-sleep mode: keep existing e-ink image intact when outside home Wi-Fi
      goDeepSleep(cfg.sleepSec > 0 ? cfg.sleepSec : 300);
    }
    // Away from Home/Office Wi-Fi -> automatically enter low-power Pocket BLE Companion Mode!
    Serial.println("[E290] No saved Wi-Fi reachable -> auto-entering Pocket BLE Companion Mode!");
    WiFi.disconnect(true);
    WiFi.mode(WIFI_OFF);
    PocketBle::runPocketModeLoop(PIN_USER_BTN, PIN_PRG_BTN);
  } else {
    esp_task_wdt_reset();
    uint32_t nextSleep = cfg.sleepSec;
    uint32_t forceSleep = 0;
    lastPollOk = pollServerAndRender(nextSleep, forceSleep, wakeBtn);
    esp_task_wdt_reset();
    if (!lastPollOk) {
      failCount++;
    }
    if (!cfg.stayAwake) {
      goDeepSleep(nextSleep);
    } else if (forceSleep > 0 && wakeBtn[0] == '\0') {
      Serial.printf("[E290] Night auto-sleep requested (%lu s)\n", (unsigned long)forceSleep);
      goDeepSleep(forceSleep);
    }
  }

  // Always-On Desktop Mode: stay connected, serve /push (<1s live updates), instant C/P buttons
  registerWebRoutes(false);
  server.begin();
  // Also start on-board SX1262 Passive MeshCore RX-Only listener (works even if Mac is off!)
  MeshCoreRx::begin();
  Serial.printf("[E290] Always-On Desktop Mode ACTIVE! Live push ready at http://%s/push\n",
                WiFi.localIP().toString().c_str());
  lastPollMs = millis();
  lastWifiCheckMs = millis();
}

void forwardMeshCoreToServer(const MeshCoreRx::RxMessage& m) {
  if (WiFi.status() != WL_CONNECTED || activeServerUrl.isEmpty()) return;
  HTTPClient http;
  String url = activeServerUrl + "/api/meshtastic";
  http.setTimeout(2500);
  if (!http.begin(url)) return;
  http.addHeader("Content-Type", "application/json");
  auto esc = [](String s) {
    s.replace("\\", "\\\\");
    s.replace("\"", "\\\"");
    s.replace("\n", " ");
    return s;
  };
  String body = "{\"sender\":\"" + esc(m.sender) +
                "\",\"channel\":\"SX1262·" + esc(m.channel) +
                "\",\"text\":\"" + esc(m.text) +
                "\",\"snr\":\"" + String(m.snr, 1) + " dB\"}";
  http.POST(body);
  http.end();
}

void loop() {
  // Continuous event loop (no deep-sleep reboots!)
  esp_task_wdt_reset();

  // Check on-board SX1262 MeshCore Passive RX-Only receiver
  MeshCoreRx::RxMessage mcMsg;
  if (MeshCoreRx::poll(mcMsg)) {
    int pct = mvToPercent(readBatteryMv());
    String appLbl = "LoRa·" + mcMsg.channel;
    String titleLbl = mcMsg.sender + " (" + String(mcMsg.snr, 1) + "dB)";
    fbRenderPocketMessage(frameBuf, appLbl.c_str(), titleLbl.c_str(), mcMsg.text.c_str(),
                          0, 1, 1, pct, WiFi.status() == WL_CONNECTED, false, 0);
    renderFrameBuffer(true);
    lastPollMs = millis(); // Hold LoRa message on screen for a full poll cycle
    forwardMeshCoreToServer(mcMsg);
  }

  // Keep Wi-Fi healthy across router reboots
  if (WiFi.status() != WL_CONNECTED && millis() - lastWifiCheckMs >= 10000UL) {
    lastWifiCheckMs = millis();
    Serial.println("[E290] Wi-Fi lost, reconnecting...");
    if (connectHomeWiFi()) {
      uint32_t s = cfg.sleepSec, fs = 0;
      lastPollOk = pollServerAndRender(s, fs, "");
      lastPollMs = millis();
    }
  }

  server.handleClient();

  if (digitalRead(PIN_USER_BTN) == LOW) {
    uint32_t t0 = millis();
    while (digitalRead(PIN_USER_BTN) == LOW && millis() - t0 < 2200) {
      esp_task_wdt_reset();
      delay(20);
    }
    if (millis() - t0 >= 1800) {
      runSetupPortal();
    } else if (millis() - t0 >= 40) {
      Serial.println("[E290] Button C pressed -> switching mode");
      offlineAlbumPinned = false;
      bleIsAway = false;
      if (WiFi.status() == WL_CONNECTED || connectHomeWiFi()) {
        uint32_t s = cfg.sleepSec, fs = 0;
        lastPollOk = pollServerAndRender(s, fs, "c");
        lastPollMs = millis();
      }
    }
  }

  if (digitalRead(PIN_PRG_BTN) == LOW) {
    uint32_t t0 = millis();
    while (digitalRead(PIN_PRG_BTN) == LOW && millis() - t0 < 1500) {
      esp_task_wdt_reset();
      delay(20);
    }
    uint32_t held = millis() - t0;
    if ((held >= 900 || WiFi.status() != WL_CONNECTED) && albumCount() > 0) {
      // Long-press P (>0.9s) OR any P press while offline -> flip local Flash Offline Album!
      Serial.println("[E290] Button P -> flipping Offline Flash Album");
      albumShowNext();
    } else if (held >= 40) {
      Serial.println("[E290] Button P pressed -> refreshing");
      offlineAlbumPinned = false;
      if (WiFi.status() == WL_CONNECTED || connectHomeWiFi()) {
        uint32_t s = cfg.sleepSec, fs = 0;
        lastPollOk = pollServerAndRender(s, fs, "p");
        lastPollMs = millis();
      }
    }
  }

  // On-device BLE Presence Radar: every 45s when enabled
  if (cfg.bleEnabled && !cfg.bleTarget.isEmpty() && millis() - lastBleScanMs >= 45000UL) {
    lastBleScanMs = millis();
    int bestRssi = -127;
    bool present = scanBleForTarget(2, bestRssi);
    Serial.printf("[E290] BLE Presence: target=%s present=%d bestRssi=%d misses=%u\n",
                  cfg.bleTarget.c_str(), present ? 1 : 0, bestRssi, bleMissCount);
    if (present) {
      bleMissCount = 0;
      if (bleIsAway) {
        bleIsAway = false;
        offlineAlbumPinned = false;
        Serial.println("[E290] BLE target returned -> restoring live screen!");
        if (WiFi.status() == WL_CONNECTED) {
          uint32_t s = cfg.sleepSec, fs = 0;
          lastPollOk = pollServerAndRender(s, fs, "");
          lastPollMs = millis();
        }
      }
    } else {
      if (bleMissCount < 10) bleMissCount++;
      if (!bleIsAway && bleMissCount >= 2) {
        bleIsAway = true;
        Serial.println("[E290] BLE target away -> switching to Away badge!");
        if (!albumShow(cfg.bleAwaySlot, true)) {
          showStatusScreen("AWAY / BACK SOON", "Temporarily away from desk", "Save Slot #0 for custom card", "BLE Auto-Away Active");
          offlineAlbumPinned = true;
        }
      }
    }
  }

  // Periodic sync: skipped while Offline Album or BLE Away badge is pinned
  uint32_t baseSec = (dynamicPollSec > 0) ? dynamicPollSec : (cfg.sleepSec > 0 ? cfg.sleepSec : 300);
  uint32_t intervalMs = lastPollOk ? (baseSec * 1000UL) : 30000UL;
  if (!offlineAlbumPinned && WiFi.status() == WL_CONNECTED && millis() - lastPollMs >= intervalMs) {
    uint32_t s = cfg.sleepSec, fs = 0;
    lastPollOk = pollServerAndRender(s, fs, "");
    lastPollMs = millis();
    if (fs > 0) {
      Serial.printf("[E290] Entering scheduled night deep-sleep (%lu s)\n", (unsigned long)fs);
      goDeepSleep(fs);
    }
    if (lowBatHits >= 2) {
      Serial.println("[E290] Low battery guard triggered -> deep sleep 3600s (press C/P to wake)");
      goDeepSleep(3600);
    }
  }
  delay(10);
}
