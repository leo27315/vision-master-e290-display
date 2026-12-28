#pragma once
#include <Arduino.h>
#include <WiFi.h>
#include <esp_wifi.h>
#include <NimBLEDevice.h>
#include <Preferences.h>
#include <esp_task_wdt.h>
#include "cjk_renderer.h"
#include "meshcore_rx.h"

// External hooks from main.cpp
extern uint8_t frameBuf[];
extern void renderFrameBuffer(bool forceFull);
extern int readBatteryMv();
extern int mvToPercent(int mv);
extern int albumCount();
extern bool albumShowNext();
extern int albumSave(int idx, const uint8_t* data, const String& title);
extern bool offlineAlbumPinned;
extern void savePocketMode(bool enabled);
extern void goDeepSleep(uint32_t seconds);

// Apple ANCS UUIDs (standard spec)
static const NimBLEUUID ANCS_SVC_UUID("7905F431-B5CE-4E99-A40F-4B1E122D00D0");
static const NimBLEUUID ANCS_NS_UUID ("9FBF120D-6301-42D9-8C58-25E699A21DBD");
static const NimBLEUUID ANCS_CP_UUID ("69D1D8F3-45E1-49A8-9821-9BBDFDAAD9D9");
static const NimBLEUUID ANCS_DS_UUID ("22EAC6E9-24D6-4BB5-BE44-B36ACE7C7BFB");

// Custom E290-Pocket GATT Push Service (for mobile web / Bluefy / Android Chrome)
static constexpr const char* POCKET_SVC_UUID   = "e2900001-b5a3-f393-e0a9-e50e24dcca9e";
static constexpr const char* POCKET_TEXT_UUID  = "e2900002-b5a3-f393-e0a9-e50e24dcca9e";
static constexpr const char* POCKET_FRAME_UUID = "e2900003-b5a3-f393-e0a9-e50e24dcca9e";

namespace PocketBle {

struct MsgItem {
  String app;
  String title;
  String body;
  uint32_t rxMs = 0;
};

static constexpr int MAX_HISTORY = 10;
static MsgItem history[MAX_HISTORY];
static int histCount = 0;
static int viewIdx = 0;
static int viewPage = 0;
static int viewTotalPages = 1;

static bool filterAiOnly = false;
static uint16_t privacyMin = 10;  // Auto privacy shield after N idle minutes (0 = disabled)
static bool privacyActive = false;
static uint32_t lastActivityMs = 0;
static uint16_t activeConnHandle = 0xFFFF;
static bool connParamsRelaxed = false;
static bool requestSwitchWifi = false;
static volatile bool needRedraw = false;
static volatile bool forceFullRedraw = true;
static volatile bool customFrameReady = false;
static int customFrameSaveSlot = -1;

// NimBLE 2.x Server -> Client ANCS handles
static NimBLEClient* pClient = nullptr;
static NimBLERemoteCharacteristic* pCP = nullptr;
static volatile bool bleConnected = false;
static volatile bool authReady = false;
static volatile bool ancsReady = false;
static uint32_t lastAncsTryMs = 0;
static volatile int ancsLastRc = 0;
static volatile uint32_t ancsNsRxCount = 0;
static volatile uint32_t ancsDsRxCount = 0;

// Pending ANCS notification UID queue
static constexpr int UID_Q_LEN = 8;
static uint32_t uidQueue[UID_Q_LEN];
static volatile uint8_t uidHead = 0, uidTail = 0;
static bool fetchingUid = false;
static uint32_t activeUid = 0;
static uint32_t fetchStartMs = 0;

// ANCS Data Source reassembly buffer
static uint8_t dsBuf[640];
static volatile size_t dsLen = 0;
static volatile uint32_t dsLastRxMs = 0;

// GATT raw 4736-byte bitmap staging buffer
static uint8_t gattFrameBuf[4736];

// Thread-safe pending message from GATT callback -> main loop
static portMUX_TYPE pocketMux = portMUX_INITIALIZER_UNLOCKED;
static volatile bool hasIncomingMsg = false;
static String incomingApp, incomingTitle, incomingBody;

inline void loadFilterPref() {
  Preferences p;
  p.begin("e290cfg", true);
  filterAiOnly = p.getBool("pkt_ai_flt", false);
  privacyMin   = p.getUShort("pkt_priv_m", 10);
  p.end();
}

inline void saveFilterPref(bool aiOnly) {
  filterAiOnly = aiOnly;
  Preferences p;
  p.begin("e290cfg", false);
  p.putBool("pkt_ai_flt", filterAiOnly);
  p.end();
}

inline void savePrivacyMin(uint16_t mins) {
  privacyMin = mins;
  Preferences p;
  p.begin("e290cfg", false);
  p.putUShort("pkt_priv_m", privacyMin);
  p.end();
}

inline uint16_t getPrivacyMin() { return privacyMin; }
inline bool getFilterAiOnly() { return filterAiOnly; }

inline String mapBundleId(const String& bid) {
  String b = bid;
  b.toLowerCase();
  if (b.indexOf("shortcuts") >= 0 || b.indexOf("workflow") >= 0) return "快捷指令";
  if (b.indexOf("tencent.xin") >= 0) return "微信";
  if (b.indexOf("mobilesms") >= 0) return "短信";
  if (b.indexOf("openai") >= 0) return "ChatGPT";
  if (b.indexOf("anthropic") >= 0 || b.indexOf("claude") >= 0) return "Claude";
  if (b.indexOf("gemini") >= 0 || b.indexOf("google.bard") >= 0) return "Gemini";
  if (b.indexOf("grok") >= 0 || b.indexOf("ai.x.") >= 0) return "Grok";
  if (b.indexOf("deepseek") >= 0) return "DeepSeek";
  if (b.indexOf("larus.nova") >= 0 || b.indexOf("doubao") >= 0) return "豆包";
  if (b.indexOf("moonshot") >= 0 || b.indexOf("kimi") >= 0) return "Kimi";
  if (b.indexOf("mobilemail") >= 0) return "邮件";
  if (b.indexOf("mobilecal") >= 0) return "日历";
  if (b.indexOf("reminders") >= 0) return "提醒";
  if (b.indexOf("dingtalk") >= 0 || b.indexOf("laiwang") >= 0) return "钉钉";
  if (b.indexOf("feishu") >= 0 || b.indexOf("lark") >= 0) return "飞书";
  int dot = bid.lastIndexOf('.');
  return (dot >= 0 && dot + 1 < (int)bid.length()) ? bid.substring(dot + 1) : bid;
}

inline bool passesFilter(const String& rawBundleId) {
  if (!filterAiOnly) return true;
  String b = rawBundleId;
  b.toLowerCase();
  const char* allow[] = {
    "shortcuts", "workflow", "openai", "anthropic", "claude",
    "gemini", "bard", "grok", "ai.x.", "deepseek", "doubao", "larus.nova",
    "kimi", "moonshot", "tencent.xin", "mobilesms", "mobilecal", "reminders",
    "dingtalk", "feishu", "lark"
  };
  for (const char* k : allow) {
    if (b.indexOf(k) >= 0) return true;
  }
  return false;
}

inline void pushMessageMain(const String& app, const String& title, const String& body) {
  int limit = (histCount < MAX_HISTORY) ? histCount : (MAX_HISTORY - 1);
  for (int i = limit; i > 0; i--) {
    history[i] = history[i - 1];
  }
  history[0].app = app;
  history[0].title = title;
  history[0].body = body;
  history[0].rxMs = millis();
  if (histCount < MAX_HISTORY) histCount++;
  viewIdx = 0;
  viewPage = 0;
  privacyActive = false;
  lastActivityMs = millis();
  offlineAlbumPinned = false;
  needRedraw = true;
  forceFullRedraw = true;
}

inline void enqueueUid(uint32_t uid) {
  portENTER_CRITICAL(&pocketMux);
  uint8_t next = (uidHead + 1) % UID_Q_LEN;
  if (next != uidTail) {
    uidQueue[uidHead] = uid;
    uidHead = next;
  }
  portEXIT_CRITICAL(&pocketMux);
}

inline bool dequeueUid(uint32_t& uid) {
  bool ok = false;
  portENTER_CRITICAL(&pocketMux);
  if (uidHead != uidTail) {
    uid = uidQueue[uidTail];
    uidTail = (uidTail + 1) % UID_Q_LEN;
    ok = true;
  }
  portEXIT_CRITICAL(&pocketMux);
  return ok;
}

// ---- Official NimBLE 2.x ANCS Notify Callbacks ----

static void onNotifSourceNotify(NimBLERemoteCharacteristic* pChr, uint8_t* pData, size_t len, bool isNotify) {
  if (!pData || len < 8) return;
  uint8_t evId = pData[0];
  uint8_t evFlags = pData[1];
  uint8_t catId = pData[2];
  uint32_t uid = (uint32_t)pData[4] | ((uint32_t)pData[5] << 8) |
                 ((uint32_t)pData[6] << 16) | ((uint32_t)pData[7] << 24);
  ancsNsRxCount++;
  Serial.printf("[ANCS] NS RX! ev=%u flags=0x%02x cat=%u uid=%lu\n", evId, evFlags, catId, (unsigned long)uid);
  // EventID 0 = Added, 1 = Modified; Apple ANCS EventFlagPreExisting is bit 2 (0x04), NOT bit 4 (0x10 = NegativeAction)!
  if ((evId == 0 || evId == 1) && !(evFlags & 0x04)) {
    enqueueUid(uid);
  } else if (histCount == 0 && (ancsNsRxCount <= 5 || (ancsNsRxCount % 50 == 0))) {
    needRedraw = true;
  }
}

static void onDataSourceNotify(NimBLERemoteCharacteristic* pChr, uint8_t* pData, size_t len, bool isNotify) {
  if (!pData || len == 0) return;
  ancsDsRxCount++;
  Serial.printf("[ANCS] DS RX! len=%u\n", (unsigned)len);
  portENTER_CRITICAL(&pocketMux);
  size_t avail = sizeof(dsBuf) - dsLen;
  size_t take = (len < avail) ? len : avail;
  if (take > 0) {
    memcpy(dsBuf + dsLen, pData, take);
    dsLen += take;
  }
  dsLastRxMs = millis();
  portEXIT_CRITICAL(&pocketMux);
}

static bool tryParseAncsDataSource(bool allowPartial) {
  uint8_t local[sizeof(dsBuf)];
  size_t n = 0;
  portENTER_CRITICAL(&pocketMux);
  n = dsLen;
  if (n > 0) memcpy(local, dsBuf, n);
  portEXIT_CRITICAL(&pocketMux);

  if (n < 5 || local[0] != 0x00) return false;
  uint32_t respUid = (uint32_t)local[1] | ((uint32_t)local[2] << 8) |
                     ((uint32_t)local[3] << 16) | ((uint32_t)local[4] << 24);
  if (respUid != activeUid) return false;

  String appId, title, msg;
  bool gotApp = false, gotTitle = false, gotMsg = false;
  size_t pos = 5;
  while (pos + 3 <= n) {
    uint8_t aid = local[pos];
    uint16_t alen = (uint16_t)local[pos + 1] | ((uint16_t)local[pos + 2] << 8);
    pos += 3;
    if (pos + alen > n) {
      if (!allowPartial) return false;
      alen = (uint16_t)(n - pos);
    }
    String val;
    val.reserve(alen + 1);
    for (size_t i = 0; i < alen; i++) val += (char)local[pos + i];
    pos += alen;
    if (aid == 0x00) { appId = val; gotApp = true; }
    else if (aid == 0x01) { title = val; gotTitle = true; }
    else if (aid == 0x03) { msg = val; gotMsg = true; }
  }

  if ((gotApp && gotTitle && gotMsg) || (allowPartial && (gotTitle || gotMsg))) {
    Serial.printf("[ANCS] Parsed! app=%s title=%s msgLen=%u\n", appId.c_str(), title.c_str(), (unsigned)msg.length());
    if (passesFilter(appId)) {
      String label = mapBundleId(appId);
      if (msg.isEmpty() && !title.isEmpty()) {
        msg = title;
        title = "";
      }
      pushMessageMain(label, title, msg);
    } else {
      Serial.printf("[ANCS] Filtered out app=%s\n", appId.c_str());
    }
    return true;
  }
  return false;
}

static String jsonExtractStr(const String& s, const char* key) {
  String pat = String("\"") + key + "\"";
  int k = s.indexOf(pat);
  if (k < 0) return "";
  int col = s.indexOf(':', k + pat.length());
  if (col < 0) return "";
  int q1 = s.indexOf('"', col + 1);
  if (q1 < 0) return "";
  String out;
  for (int i = q1 + 1; i < (int)s.length(); i++) {
    char c = s[i];
    if (c == '\\' && i + 1 < (int)s.length()) {
      char nx = s[++i];
      if (nx == 'n') out += '\n';
      else if (nx == 't') out += ' ';
      else out += nx;
    } else if (c == '"') {
      break;
    } else {
      out += c;
    }
  }
  return out;
}

class PocketServerCB : public NimBLEServerCallbacks {
  void onConnect(NimBLEServer* pServer, NimBLEConnInfo& connInfo) override {
    Serial.printf("[PocketBLE] Connected: %s (enc=%d auth=%d bonded=%d)\n",
                  connInfo.getAddress().toString().c_str(),
                  connInfo.isEncrypted() ? 1 : 0,
                  connInfo.isAuthenticated() ? 1 : 0,
                  connInfo.isBonded() ? 1 : 0);
    pClient = pServer->getClient(connInfo);
    pCP = nullptr;
    activeConnHandle = connInfo.getConnHandle();
    connParamsRelaxed = false;
    bleConnected = true;
    authReady = connInfo.isEncrypted();
    ancsReady = false;
    ancsLastRc = 0;
    fetchingUid = false;
    lastAncsTryMs = millis();
    if (!connInfo.isEncrypted()) {
      NimBLEDevice::startSecurity(connInfo.getConnHandle());
    }
    needRedraw = true;
    forceFullRedraw = true;
  }

  void onConfirmPassKey(NimBLEConnInfo& connInfo, uint32_t pin) override {
    Serial.printf("[PocketBLE] Confirming Numeric Comparison PIN: %06lu\n", (unsigned long)pin);
    NimBLEDevice::injectConfirmPasskey(connInfo, true);
  }

  void onAuthenticationComplete(NimBLEConnInfo& connInfo) override {
    Serial.printf("[PocketBLE] Auth complete: enc=%d auth=%d bonded=%d\n",
                  connInfo.isEncrypted() ? 1 : 0,
                  connInfo.isAuthenticated() ? 1 : 0,
                  connInfo.isBonded() ? 1 : 0);
    if (connInfo.isEncrypted()) {
      authReady = true;
      lastAncsTryMs = millis();
    }
  }

  void onDisconnect(NimBLEServer* pServer, NimBLEConnInfo& connInfo, int reason) override {
    Serial.printf("[PocketBLE] Disconnected (reason=%d) -> advertising\n", reason);
    bleConnected = false;
    authReady = false;
    ancsReady = false;
    activeConnHandle = 0xFFFF;
    connParamsRelaxed = false;
    pClient = nullptr;
    pCP = nullptr;
    fetchingUid = false;
    needRedraw = true;
    forceFullRedraw = true;
  }
};

class PocketTextCharCB : public NimBLECharacteristicCallbacks {
  void onWrite(NimBLECharacteristic* pChar, NimBLEConnInfo& connInfo) override {
    std::string val = pChar->getValue();
    if (val.empty()) return;
    String s(val.c_str(), val.length());
    s.trim();
    if (s.startsWith("{")) {
      String cmd = jsonExtractStr(s, "cmd");
      if (cmd == "wifi") { requestSwitchWifi = true; return; }
      if (cmd == "clear") {
        histCount = 0; viewIdx = 0; viewPage = 0;
        needRedraw = true; forceFullRedraw = true;
        return;
      }
      if (cmd == "filter") {
        String mode = jsonExtractStr(s, "mode");
        saveFilterPref(mode == "ai" || mode == "ai_social");
        needRedraw = true;
        return;
      }
      String app = jsonExtractStr(s, "app");
      String title = jsonExtractStr(s, "title");
      String body = jsonExtractStr(s, "body");
      if (app.isEmpty()) app = "AI 推送";
      if (!body.isEmpty() || !title.isEmpty()) {
        portENTER_CRITICAL(&pocketMux);
        incomingApp = app; incomingTitle = title; incomingBody = body;
        hasIncomingMsg = true;
        portEXIT_CRITICAL(&pocketMux);
      }
    } else {
      portENTER_CRITICAL(&pocketMux);
      incomingApp = "蓝牙直推"; incomingTitle = ""; incomingBody = s;
      hasIncomingMsg = true;
      portEXIT_CRITICAL(&pocketMux);
    }
  }
};

class PocketFrameCharCB : public NimBLECharacteristicCallbacks {
  void onWrite(NimBLECharacteristic* pChar, NimBLEConnInfo& connInfo) override {
    std::string val = pChar->getValue();
    if (val.size() < 2) return;
    const uint8_t* p = reinterpret_cast<const uint8_t*>(val.data());
    uint16_t off = (uint16_t)p[0] | ((uint16_t)p[1] << 8);
    if (off == 0xFFFF) {
      customFrameSaveSlot = (val.size() >= 3 && p[2] < 16) ? (int)p[2] : -1;
      customFrameReady = true;
      return;
    }
    size_t payLen = val.size() - 2;
    if ((size_t)off + payLen <= sizeof(gattFrameBuf)) {
      memcpy(gattFrameBuf + off, p + 2, payLen);
    }
  }
};

inline void startPocketBle() {
  loadFilterPref();
  NimBLEDevice::init("E290-Pocket");
  NimBLEDevice::setMTU(256);
  NimBLEDevice::setPower(9);

  // Clear old NimBLE 1.4.x bonds once so NimBLE 2.6.x creates a fresh MITM-authenticated (auth=1) ANCS bond
  {
    Preferences bp;
    bp.begin("e290cfg", false);
    if (!bp.getBool("ancs_nim2_clr", false)) {
      NimBLEDevice::deleteAllBonds();
      bp.putBool("ancs_nim2_clr", true);
      Serial.println("[PocketBLE] Cleared legacy bonds for NimBLE 2.6 MITM ANCS.");
    }
    bp.end();
  }

  // Official h2zero NimBLE 2.x ANCS security setup: Bonding + MITM + LESC + Numeric Comparison
  NimBLEDevice::setSecurityAuth(true, true, true);
  NimBLEDevice::setSecurityIOCap(BLE_HS_IO_DISPLAY_YESNO);

  NimBLEServer* srv = NimBLEDevice::createServer();
  srv->setCallbacks(new PocketServerCB());
  srv->advertiseOnDisconnect(true);

  NimBLEService* svc = srv->createService(POCKET_SVC_UUID);
  NimBLECharacteristic* txtCh = svc->createCharacteristic(
    POCKET_TEXT_UUID, NIMBLE_PROPERTY::WRITE | NIMBLE_PROPERTY::WRITE_NR
  );
  txtCh->setCallbacks(new PocketTextCharCB());

  NimBLECharacteristic* frmCh = svc->createCharacteristic(
    POCKET_FRAME_UUID, NIMBLE_PROPERTY::WRITE | NIMBLE_PROPERTY::WRITE_NR
  );
  frmCh->setCallbacks(new PocketFrameCharCB());
  srv->start();

  // Official NimBLE 2.x ANCS advertising: Flags + ANCS Service Solicitation + Scan Response name & GATT UUID
  NimBLEAdvertising* adv = srv->getAdvertising();
  NimBLEAdvertisementData advData;
  advData.setFlags(0x06);
  advData.setAppearance(0x00C0);
  uint8_t solicit[18] = {
    17, 0x15, // AD Type 0x15: List of 128-bit Service Solicitation UUIDs (ANCS)
    0xd0, 0x00, 0x2d, 0x12, 0x1e, 0x4b, 0x0f, 0xa4,
    0x99, 0x4e, 0xce, 0xb5, 0x31, 0xf4, 0x05, 0x79
  };
  advData.addData(solicit, sizeof(solicit));
  adv->setAdvertisementData(advData);

  NimBLEAdvertisementData scanResp;
  scanResp.setName("E290-Pocket");
  scanResp.addServiceUUID(POCKET_SVC_UUID);
  adv->setScanResponseData(scanResp);

  adv->setMinInterval(160);
  adv->setMaxInterval(240);
  adv->start();
  Serial.println("[PocketBLE] NimBLE 2.x Advertising E290-Pocket (ANCS + GATT)!");
}

inline void redrawPocketScreen() {
  int mv = readBatteryMv();
  int pct = mvToPercent(mv);
  if (privacyActive && histCount > 0) {
    fbRenderPrivacyShield(frameBuf, pct, bleConnected, histCount, MeshCoreRx::isActive(), MeshCoreRx::getMsgPkts());
    viewTotalPages = 1;
  } else if (histCount == 0) {
    fbRenderPocketStandby(frameBuf, bleConnected, ancsReady, pct, filterAiOnly, ancsReady ? 2 : 1, ancsLastRc, ancsNsRxCount, ancsDsRxCount);
    viewTotalPages = 1;
  } else {
    if (viewIdx >= histCount) viewIdx = 0;
    MsgItem& m = history[viewIdx];
    uint32_t ageSec = (millis() >= m.rxMs) ? ((millis() - m.rxMs) / 1000UL) : 0;
    viewTotalPages = fbRenderPocketMessage(
      frameBuf,
      m.app.c_str(),
      m.title.c_str(),
      m.body.c_str(),
      viewPage,
      viewIdx + 1,
      histCount,
      pct,
      bleConnected,
      filterAiOnly,
      ageSec
    );
  }
  renderFrameBuffer(forceFullRedraw);
  needRedraw = false;
  forceFullRedraw = false;
}

inline void stepAncsClient() {
  if (!bleConnected || !pClient || !pClient->isConnected()) return;
  uint32_t now = millis();

  // Discover & subscribe to Apple ANCS using official NimBLE 2.x RemoteService / RemoteCharacteristic API
  if (authReady && !ancsReady && (now - lastAncsTryMs >= 1000)) {
    lastAncsTryMs = now + 2000; // retry every 3s if iOS hasn't granted notification access yet
    esp_task_wdt_reset();
    Serial.println("[ANCS] Discovering ANCS service via NimBLE 2.x client...");
    auto pSvc = pClient->getService(ANCS_SVC_UUID);
    if (!pSvc) {
      Serial.println("[ANCS] Service not found yet, retrying in 3s...");
      ancsLastRc = -1;
      return;
    }
    auto pNS = pSvc->getCharacteristic(ANCS_NS_UUID);
    auto pDS = pSvc->getCharacteristic(ANCS_DS_UUID);
    pCP = pSvc->getCharacteristic(ANCS_CP_UUID);
    if (!pNS || !pDS || !pCP) {
      Serial.println("[ANCS] Characteristics incomplete, retrying...");
      ancsLastRc = -2;
      return;
    }
    auto dsCccd = pDS->getDescriptor(NimBLEUUID((uint16_t)0x2902));
    auto nsCccd = pNS->getDescriptor(NimBLEUUID((uint16_t)0x2902));
    Serial.printf("[ANCS] Handles: NS=0x%04x(cccd=%p:0x%04x) DS=0x%04x(cccd=%p:0x%04x) CP=0x%04x\n",
                  pNS->getHandle(), (void*)nsCccd, nsCccd ? nsCccd->getHandle() : 0,
                  pDS->getHandle(), (void*)dsCccd, dsCccd ? dsCccd->getHandle() : 0,
                  pCP->getHandle());
    bool okDS = pDS->subscribe(true, onDataSourceNotify, true);
    bool okNS = pNS->subscribe(true, onNotifSourceNotify, true);
    uint16_t dsVal = dsCccd ? dsCccd->readValue<uint16_t>() : 0xFFFF;
    uint16_t nsVal = nsCccd ? nsCccd->readValue<uint16_t>() : 0xFFFF;
    Serial.printf("[ANCS] Subscribe DS=%d(read=0x%04x) NS=%d(read=0x%04x)\n",
                  okDS ? 1 : 0, dsVal, okNS ? 1 : 0, nsVal);
    if (okDS && okNS) {
      ancsReady = true;
      ancsLastRc = 0;
      delay(200); // Let any initial pre-existing ANCS burst settle before E-Ink SPI refresh
      needRedraw = true;
      forceFullRedraw = true;
    } else {
      ancsLastRc = -3;
    }
    return;
  }

  // Fetch notification details for queued UIDs
  if (ancsReady && pCP) {
    if (!fetchingUid) {
      uint32_t uid = 0;
      if (dequeueUid(uid)) {
        fetchingUid = true;
        activeUid = uid;
        fetchStartMs = now;
        portENTER_CRITICAL(&pocketMux);
        dsLen = 0;
        dsLastRxMs = now;
        portEXIT_CRITICAL(&pocketMux);

        // GetNotificationAttributes: AppID (0x00), Title (0x01, max 64B), Message (0x03, max 384B)
        uint8_t cmd[12] = {
          0x00,
          (uint8_t)(uid & 0xFF),
          (uint8_t)((uid >> 8) & 0xFF),
          (uint8_t)((uid >> 16) & 0xFF),
          (uint8_t)((uid >> 24) & 0xFF),
          0x00,
          0x01, 0x40, 0x00,
          0x03, 0x80, 0x01
        };
        Serial.printf("[ANCS] Requesting attrs for uid=%lu...\n", (unsigned long)uid);
        if (!pCP->writeValue(cmd, sizeof(cmd), true)) {
          Serial.println("[ANCS] CP writeValue failed!");
          ancsLastRc = -4;
          fetchingUid = false;
          if (histCount == 0) needRedraw = true;
        }
      }
    } else {
      bool done = tryParseAncsDataSource(false);
      if (!done && (now - fetchStartMs > 1800)) {
        tryParseAncsDataSource(true);
        done = true;
        if (histCount == 0) needRedraw = true;
      }
      if (done) {
        fetchingUid = false;
      }
    }
  }
}

inline void runPocketModeLoop(uint8_t pinUserBtn, uint8_t pinPrgBtn) {
  // Power-save: shut down Wi-Fi baseband completely & drop ESP32-S3 to 80 MHz (~45% less MCU power!)
  WiFi.disconnect(true);
  WiFi.mode(WIFI_OFF);
  esp_wifi_stop();
  setCpuFrequencyMhz(80);
  Serial.println("[PocketBLE] Power-save active: Wi-Fi OFF + CPU 80 MHz");

  startPocketBle();
  MeshCoreRx::begin(); // Passive RX-only SX1262 listener (safe even without antenna)

  lastActivityMs = millis();
  privacyActive = false;
  needRedraw = true;
  forceFullRedraw = true;

  uint32_t lastPClickMs = 0;
  uint32_t lastHbMs = 0;
  uint32_t lastBatCheckMs = 0;
  uint8_t lowBatHits = 0;

  while (true) {
    esp_task_wdt_reset();

    // Relax BLE connection interval once ANCS is ready (50-100ms, latency=2 -> huge BLE power savings)
    if (bleConnected && ancsReady && !connParamsRelaxed && activeConnHandle != 0xFFFF) {
      NimBLEServer* srv = NimBLEDevice::getServer();
      if (srv) {
        srv->updateConnParams(activeConnHandle, 40, 80, 2, 600);
        connParamsRelaxed = true;
        Serial.println("[PocketBLE] Relaxed BLE conn params (50-100ms, latency=2)");
      }
    }

    // Periodic heartbeat (every 30s to save UART/CPU cycles)
    if (millis() - lastHbMs >= 30000) {
      lastHbMs = millis();
      int rssi = (pClient && pClient->isConnected()) ? pClient->getRssi() : 0;
      int mitm = (pClient && pClient->isConnected()) ? (pClient->getConnInfo().isAuthenticated() ? 1 : 0) : 0;
      Serial.printf("[HB] 80MHz conn=%d enc=%d mitm=%d ancs=%d ns=%lu ds=%lu hist=%d rssi=%d mc_pkts=%lu\n",
                    bleConnected ? 1 : 0, authReady ? 1 : 0, mitm, ancsReady ? 1 : 0,
                    (unsigned long)ancsNsRxCount, (unsigned long)ancsDsRxCount,
                    histCount, rssi, (unsigned long)MeshCoreRx::getTotalPkts());
    }

    // Low-battery protection guard every 60s (<3420mV twice -> deep sleep to protect LiPo)
    if (millis() - lastBatCheckMs >= 60000) {
      lastBatCheckMs = millis();
      int mv = readBatteryMv();
      if (mv > 2500 && mv < 3420) {
        lowBatHits++;
        if (lowBatHits >= 2) {
          Serial.printf("[PocketBLE] Low battery (%d mV) -> deep sleep 3600s\n", mv);
          MeshCoreRx::stop();
          fbClear(frameBuf, false);
          fbFillRect(frameBuf, 0, 0, FB_W, 22, true);
          fbDrawText(frameBuf, 6, 3, FB_W - 6, "E290 低电休眠保护", true);
          fbDrawText(frameBuf, 6, 42, FB_W - 6, "电量过低，已进入深睡保护电池", false);
          fbDrawText(frameBuf, 6, 68, FB_W - 6, "充电后按 C/P 键即可唤醒", false);
          renderFrameBuffer(true);
          goDeepSleep(3600);
        }
      } else {
        lowBatHits = 0;
      }
    }

    // Auto Privacy Shield: hide private notifications after N idle minutes
    if (privacyMin > 0 && !privacyActive && !offlineAlbumPinned && histCount > 0) {
      if (millis() - lastActivityMs >= (uint32_t)privacyMin * 60000UL) {
        privacyActive = true;
        needRedraw = true;
        forceFullRedraw = true;
        Serial.printf("[PocketBLE] Privacy shield activated after %u min idle\n", (unsigned)privacyMin);
      }
    }

    if (requestSwitchWifi) {
      MeshCoreRx::stop();
      savePocketMode(false);
      delay(150);
      ESP.restart();
    }

    // Poll on-board SX1262 MeshCore passive RX (works 100% off-grid without phone/Mac!)
    MeshCoreRx::RxMessage mcMsg;
    if (MeshCoreRx::poll(mcMsg)) {
      String appLbl = "MC·" + mcMsg.channel;
      String titleLbl = mcMsg.sender + " (" + String(mcMsg.snr, 1) + "dB)";
      pushMessageMain(appLbl, titleLbl, mcMsg.text);
    }

    if (hasIncomingMsg) {
      String a, t, b;
      portENTER_CRITICAL(&pocketMux);
      a = incomingApp; t = incomingTitle; b = incomingBody;
      hasIncomingMsg = false;
      portEXIT_CRITICAL(&pocketMux);
      pushMessageMain(a, t, b);
    }

    if (customFrameReady) {
      customFrameReady = false;
      lastActivityMs = millis();
      privacyActive = false;
      memcpy(frameBuf, gattFrameBuf, sizeof(gattFrameBuf));
      if (customFrameSaveSlot >= 0) {
        albumSave(customFrameSaveSlot, frameBuf, "BLE Push");
      }
      offlineAlbumPinned = true;
      renderFrameBuffer(true);
    }

    stepAncsClient();

    if (needRedraw && !offlineAlbumPinned) {
      redrawPocketScreen();
    }

    // Button C: Long-press (>1.8s) -> switch back to Desk Wi-Fi Mode (waits for release!)
    if (digitalRead(pinUserBtn) == LOW) {
      uint32_t t0 = millis();
      while (digitalRead(pinUserBtn) == LOW && millis() - t0 < 2000) {
        esp_task_wdt_reset();
        delay(20);
      }
      uint32_t held = millis() - t0;
      if (held >= 1800) {
        Serial.println("[PocketBLE] Hold C -> switching back to Desk Wi-Fi Mode!");
        MeshCoreRx::stop();
        savePocketMode(false);
        while (digitalRead(pinUserBtn) == LOW) {
          esp_task_wdt_reset();
          delay(20);
        }
        delay(150);
        ESP.restart();
      } else if (held >= 40) {
        lastActivityMs = millis();
        if (privacyActive) {
          privacyActive = false;
          needRedraw = true;
          forceFullRedraw = true;
        } else if (offlineAlbumPinned) {
          offlineAlbumPinned = false;
          needRedraw = true;
          forceFullRedraw = true;
        } else if (histCount > 1) {
          viewIdx = (viewIdx + 1) % histCount;
          viewPage = 0;
          needRedraw = true;
          forceFullRedraw = true;
        } else {
          needRedraw = true;
          forceFullRedraw = true;
        }
      }
    }

    // Button P: Short-press -> Next page; Double-press -> Toggle filter; Long-press -> Offline Album
    if (digitalRead(pinPrgBtn) == LOW) {
      uint32_t t0 = millis();
      while (digitalRead(pinPrgBtn) == LOW && millis() - t0 < 1200) {
        esp_task_wdt_reset();
        delay(20);
      }
      uint32_t held = millis() - t0;
      lastActivityMs = millis();
      if (held >= 900 && albumCount() > 0) {
        privacyActive = false;
        albumShowNext();
      } else if (held >= 40) {
        uint32_t now = millis();
        if (now - lastPClickMs < 550) {
          lastPClickMs = 0;
          saveFilterPref(!filterAiOnly);
          privacyActive = false;
          offlineAlbumPinned = false;
          needRedraw = true;
          forceFullRedraw = true;
        } else {
          lastPClickMs = now;
          if (privacyActive) {
            privacyActive = false;
            needRedraw = true;
            forceFullRedraw = true;
          } else if (offlineAlbumPinned && albumCount() > 0) {
            albumShowNext();
          } else if (viewTotalPages > 1) {
            viewPage = (viewPage + 1) % viewTotalPages;
            needRedraw = true;
            forceFullRedraw = false;
          }
        }
      }
    }

    delay(30);
  }
}

} // namespace PocketBle
