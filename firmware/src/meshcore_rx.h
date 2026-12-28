#pragma once
#include <Arduino.h>
#include <SPI.h>
#include <Preferences.h>
#include <RadioLib.h>
#include <mbedtls/aes.h>
#include <mbedtls/base64.h>
#include <mbedtls/md.h>
#include <mbedtls/sha256.h>

// ============================================================================
// Heltec Vision Master E290 On-Board SX1262 Passive MeshCore RX-Only Receiver
// - Hardware Safety: STRICTLY RX-ONLY (zero transmit calls anywhere) so even
//   without an external antenna attached, the SX1262 PA can NEVER be damaged!
// - SPI Isolation: Uses FSPI (SCK=9, MISO=11, MOSI=10, NSS=8, RST=12, BUSY=13,
//   DIO1=14), completely separate from the E-Ink panel's HSPI bus.
// - Protocol: Bit-exact MeshCore v1 GRP_TXT (0x05) packet parser +
//   HMAC-SHA256 (32B zero-padded key, 2B MAC) + AES-128-ECB decryption.
// ============================================================================

namespace MeshCoreRx {

static constexpr int MC_PIN_NSS  = 8;
static constexpr int MC_PIN_SCK  = 9;
static constexpr int MC_PIN_MOSI = 10;
static constexpr int MC_PIN_MISO = 11;
static constexpr int MC_PIN_RST  = 12;
static constexpr int MC_PIN_BUSY = 13;
static constexpr int MC_PIN_DIO1 = 14;

static constexpr uint8_t  MC_SYNC_WORD    = 0x12;
static constexpr uint16_t MC_PREAMBLE_LEN = 16;
static constexpr uint8_t  PAYLOAD_TYPE_ADVERT  = 0x04;
static constexpr uint8_t  PAYLOAD_TYPE_GRP_TXT = 0x05;

// Standard MeshCore Public Channel key (well-known public constant, hash = 0x11)
static constexpr const char* PUBLIC_PSK_B64 = "izOH6cXN6mrJ5e26oRXNcg==";

struct RxConfig {
  bool enabled = true;
  float freqMhz = 495.2f;   // Default matches CN MeshCore band (configurable via Web Studio)
  float bwKhz = 125.0f;
  uint8_t sf = 9;
  uint8_t cr = 5;
  String customChannel = ""; // "#hashtag" (auto SHA-256) or label for custom PSK
  String customPskB64 = "";  // Optional 16-byte Base64 PSK
};

struct ChannelKey {
  bool valid = false;
  String name;
  uint8_t secret[32]; // Bytes 0..15 = AES-128 key; bytes 16..31 = 0x00 (MeshCore PUB_KEY_SIZE=32 HMAC)
  uint8_t hash = 0;   // SHA256(secret[0..15])[0]
};

struct RxMessage {
  String channel;
  String sender;
  String text;
  float rssi = 0.0f;
  float snr = 0.0f;
  uint32_t timestamp = 0;
};

static RxConfig cfg;
static ChannelKey channels[2];
static SPIClass loraSpi(FSPI);
static Module* radioMod = nullptr;
static SX1262* radio = nullptr;

static bool initialized = false;
static bool active = false;
static int16_t lastInitCode = 0;
static volatile bool irqFlag = false;

static uint32_t rxTotalPkts = 0;
static uint32_t rxAdvPkts = 0;
static uint32_t rxMsgPkts = 0;
static float lastRssi = 0.0f;
static float lastSnr = 0.0f;
static String lastSender = "";

// 16-entry flood dedup ring buffer
static uint32_t seenSig[16] = {0};
static uint8_t seenHead = 0;

static void IRAM_ATTR onDio1Rise() {
  irqFlag = true;
}

inline void computeChannelHash(ChannelKey& ck) {
  uint8_t digest[32];
  mbedtls_sha256_context ctx;
  mbedtls_sha256_init(&ctx);
  mbedtls_sha256_starts(&ctx, 0);
  mbedtls_sha256_update(&ctx, ck.secret, 16);
  mbedtls_sha256_finish(&ctx, digest);
  mbedtls_sha256_free(&ctx);
  ck.hash = digest[0];
}

inline bool setChannelFromB64(ChannelKey& ck, const String& name, const char* b64) {
  memset(ck.secret, 0, sizeof(ck.secret));
  size_t outLen = 0;
  int rc = mbedtls_base64_decode(
    ck.secret, 16, &outLen,
    reinterpret_cast<const unsigned char*>(b64), strlen(b64)
  );
  if (rc != 0 || outLen != 16) {
    ck.valid = false;
    return false;
  }
  ck.name = name;
  computeChannelHash(ck);
  ck.valid = true;
  return true;
}

inline bool setChannelFromHashtag(ChannelKey& ck, const String& hashtag) {
  memset(ck.secret, 0, sizeof(ck.secret));
  uint8_t digest[32];
  mbedtls_sha256_context ctx;
  mbedtls_sha256_init(&ctx);
  mbedtls_sha256_starts(&ctx, 0);
  mbedtls_sha256_update(&ctx, reinterpret_cast<const unsigned char*>(hashtag.c_str()), hashtag.length());
  mbedtls_sha256_finish(&ctx, digest);
  mbedtls_sha256_free(&ctx);
  memcpy(ck.secret, digest, 16);
  ck.name = hashtag;
  computeChannelHash(ck);
  ck.valid = true;
  return true;
}

inline void rebuildChannels() {
  setChannelFromB64(channels[0], "Public", PUBLIC_PSK_B64);
  channels[1].valid = false;
  String psk = cfg.customPskB64;
  psk.trim();
  String ch = cfg.customChannel;
  ch.trim();
  if (!psk.isEmpty()) {
    setChannelFromB64(channels[1], ch.isEmpty() ? "Private" : ch, psk.c_str());
  } else if (ch.startsWith("#") && ch.length() > 1) {
    setChannelFromHashtag(channels[1], ch);
  }
}

inline void loadConfig() {
  Preferences p;
  p.begin("e290cfg", true);
  cfg.enabled       = p.getBool("mc_on", true);
  cfg.freqMhz       = p.getFloat("mc_freq", 495.2f);
  cfg.bwKhz         = p.getFloat("mc_bw", 125.0f);
  cfg.sf            = (uint8_t)p.getUChar("mc_sf", 9);
  cfg.cr            = (uint8_t)p.getUChar("mc_cr", 5);
  cfg.customChannel = p.getString("mc_ch", "");
  cfg.customPskB64  = p.getString("mc_psk", "");
  p.end();
  if (cfg.freqMhz < 150.0f || cfg.freqMhz > 960.0f) cfg.freqMhz = 495.2f;
  if (cfg.bwKhz < 7.8f || cfg.bwKhz > 500.0f) cfg.bwKhz = 125.0f;
  if (cfg.sf < 5 || cfg.sf > 12) cfg.sf = 9;
  if (cfg.cr < 5 || cfg.cr > 8) cfg.cr = 5;
  rebuildChannels();
}

inline void saveConfig(bool enabled, float freqMhz, float bwKhz, uint8_t sf, uint8_t cr,
                       const String& customChannel, const String& customPskB64) {
  cfg.enabled = enabled;
  cfg.freqMhz = constrain(freqMhz, 150.0f, 960.0f);
  cfg.bwKhz   = constrain(bwKhz, 7.8f, 500.0f);
  cfg.sf      = constrain(sf, (uint8_t)5, (uint8_t)12);
  cfg.cr      = constrain(cr, (uint8_t)5, (uint8_t)8);
  cfg.customChannel = customChannel;
  cfg.customPskB64  = customPskB64;
  Preferences p;
  p.begin("e290cfg", false);
  p.putBool("mc_on", cfg.enabled);
  p.putFloat("mc_freq", cfg.freqMhz);
  p.putFloat("mc_bw", cfg.bwKhz);
  p.putUChar("mc_sf", cfg.sf);
  p.putUChar("mc_cr", cfg.cr);
  p.putString("mc_ch", cfg.customChannel);
  p.putString("mc_psk", cfg.customPskB64);
  p.end();
  rebuildChannels();
}

inline bool isActive() { return active; }
inline int16_t getInitCode() { return lastInitCode; }
inline uint32_t getTotalPkts() { return rxTotalPkts; }
inline uint32_t getAdvPkts() { return rxAdvPkts; }
inline uint32_t getMsgPkts() { return rxMsgPkts; }
inline float getLastRssi() { return lastRssi; }
inline float getLastSnr() { return lastSnr; }
inline const RxConfig& getConfig() { return cfg; }

inline void stop() {
  if (radio && active) {
    radio->clearPacketReceivedAction();
    radio->sleep(false);
  }
  active = false;
  irqFlag = false;
}

inline bool begin() {
  loadConfig();
  if (!cfg.enabled) {
    stop();
    Serial.println("[MeshCoreRX] Disabled in config (SX1262 sleeping).");
    return false;
  }

  if (!initialized) {
    loraSpi.begin(MC_PIN_SCK, MC_PIN_MISO, MC_PIN_MOSI, MC_PIN_NSS);
    radioMod = new Module(MC_PIN_NSS, MC_PIN_DIO1, MC_PIN_RST, MC_PIN_BUSY, loraSpi);
    radio = new SX1262(radioMod);
    initialized = true;
  }

  // Heltec Vision Master E290 SX1262: TCXO 1.8V on DIO3, RF switch on DIO2, DC-DC regulator
  int16_t st = radio->begin(
    cfg.freqMhz,
    cfg.bwKhz,
    cfg.sf,
    cfg.cr,
    MC_SYNC_WORD,
    10,              // power param unused (we NEVER transmit)
    MC_PREAMBLE_LEN,
    1.8f,            // TCXO voltage
    false            // use DC-DC regulator (lower RX current!)
  );
  lastInitCode = st;
  if (st != RADIOLIB_ERR_NONE) {
    active = false;
    Serial.printf("[MeshCoreRX] SX1262 init failed (rc=%d) at %.3f MHz\n", st, cfg.freqMhz);
    return false;
  }

  radio->setDio2AsRfSwitch(true);
  radio->setCRC(2);
  radio->setRxBoostedGainMode(true);
  radio->setPacketReceivedAction(onDio1Rise);
  irqFlag = false;

  st = radio->startReceive();
  lastInitCode = st;
  active = (st == RADIOLIB_ERR_NONE);
  Serial.printf("[MeshCoreRX] SX1262 Passive RX-ONLY %s: %.3f MHz BW=%.1f SF=%u CR=4/%u (ch0=0x%02X%s)\n",
                active ? "READY" : "START_FAIL",
                cfg.freqMhz, cfg.bwKhz, cfg.sf, cfg.cr,
                channels[0].hash,
                channels[1].valid ? (" ch1=" + channels[1].name).c_str() : "");
  return active;
}

inline bool isDup(uint32_t sig) {
  for (int i = 0; i < 16; i++) {
    if (seenSig[i] == sig) return true;
  }
  seenSig[seenHead] = sig;
  seenHead = (seenHead + 1) & 0x0F;
  return false;
}

inline bool macThenDecrypt(const ChannelKey& ck, const uint8_t* macAndData, size_t len, uint8_t* outPlain, size_t& outLen) {
  if (len <= 2) return false;
  size_t encLen = len - 2;
  if ((encLen % 16) != 0 || encLen > 240) return false;

  // MeshCore HMAC-SHA256 uses 32-byte key (16B PSK + 16 zero bytes) over ciphertext
  uint8_t digest[32];
  const mbedtls_md_info_t* md = mbedtls_md_info_from_type(MBEDTLS_MD_SHA256);
  if (mbedtls_md_hmac(md, ck.secret, 32, macAndData + 2, encLen, digest) != 0) {
    return false;
  }
  if (digest[0] != macAndData[0] || digest[1] != macAndData[1]) {
    return false;
  }

  // AES-128-ECB decrypt with first 16 bytes of secret
  mbedtls_aes_context aes;
  mbedtls_aes_init(&aes);
  mbedtls_aes_setkey_dec(&aes, ck.secret, 128);
  for (size_t off = 0; off < encLen; off += 16) {
    mbedtls_aes_crypt_ecb(&aes, MBEDTLS_AES_DECRYPT, macAndData + 2 + off, outPlain + off);
  }
  mbedtls_aes_free(&aes);
  outLen = encLen;
  return true;
}

// Poll for received MeshCore packets (non-blocking; returns true if a GRP_TXT message decoded)
inline bool poll(RxMessage& outMsg) {
  if (!active || !radio || !irqFlag) return false;
  irqFlag = false;

  uint8_t raw[256];
  size_t pktLen = radio->getPacketLength();
  if (pktLen == 0 || pktLen > sizeof(raw)) {
    radio->startReceive();
    return false;
  }
  int16_t st = radio->readData(raw, pktLen);
  float rssi = radio->getRSSI();
  float snr  = radio->getSNR();
  // Immediately re-arm RX so we never miss a back-to-back packet
  radio->startReceive();

  if (st != RADIOLIB_ERR_NONE || pktLen < 4) {
    return false;
  }

  rxTotalPkts++;
  lastRssi = rssi;
  lastSnr  = snr;

  uint8_t header = raw[0];
  uint8_t routeType   = header & 0x03;
  uint8_t payloadType = (header >> 2) & 0x0F;

  size_t pos = 1;
  if (routeType == 0x00 || routeType == 0x03) {
    pos += 4; // transport_codes
  }
  if (pos >= pktLen) return false;

  uint8_t pathLenByte = raw[pos++];
  uint8_t hashSize  = (pathLenByte >> 6) + 1;
  uint8_t hashCount = pathLenByte & 0x3F;
  size_t pathBytes  = (size_t)hashSize * (size_t)hashCount;
  if (pos + pathBytes >= pktLen) return false;
  pos += pathBytes;

  const uint8_t* payload = raw + pos;
  size_t payloadLen = pktLen - pos;

  if (payloadType == PAYLOAD_TYPE_ADVERT) {
    rxAdvPkts++;
    Serial.printf("[MeshCoreRX] ADVERT beacon (%uB) RSSI=%.0f SNR=%.1f\n", (unsigned)pktLen, rssi, snr);
    return false;
  }

  if (payloadType != PAYLOAD_TYPE_GRP_TXT || payloadLen < 19) {
    Serial.printf("[MeshCoreRX] Pkt type=0x%02X len=%u RSSI=%.0f SNR=%.1f\n",
                  payloadType, (unsigned)pktLen, rssi, snr);
    return false;
  }

  uint8_t chHash = payload[0];
  const uint8_t* macAndData = payload + 1;
  size_t macAndDataLen = payloadLen - 1;

  for (int i = 0; i < 2; i++) {
    if (!channels[i].valid || channels[i].hash != chHash) continue;
    uint8_t plain[256];
    size_t plainLen = 0;
    if (!macThenDecrypt(channels[i], macAndData, macAndDataLen, plain, plainLen)) {
      continue;
    }
    if (plainLen < 6) return false;

    uint32_t ts = (uint32_t)plain[0] | ((uint32_t)plain[1] << 8) |
                  ((uint32_t)plain[2] << 16) | ((uint32_t)plain[3] << 24);
    uint32_t sig = ((uint32_t)chHash << 24) ^ ((uint32_t)macAndData[0] << 16) ^
                   ((uint32_t)macAndData[1] << 8) ^ ts;
    if (isDup(sig)) return false;

    // byte 4 is txt_type/flags; byte 5.. is null-terminated UTF-8 "Sender: Text"
    plain[min(plainLen, sizeof(plain) - 1)] = '\0';
    String fullText = String(reinterpret_cast<const char*>(plain + 5));
    fullText.trim();
    if (fullText.isEmpty()) return false;

    String sender = "MeshCore";
    String body = fullText;
    int sep = fullText.indexOf(": ");
    if (sep > 0 && sep <= 28) {
      sender = fullText.substring(0, sep);
      body   = fullText.substring(sep + 2);
      sender.trim();
      body.trim();
    }

    rxMsgPkts++;
    lastSender = sender;
    outMsg.channel = channels[i].name;
    outMsg.sender = sender;
    outMsg.text = body;
    outMsg.rssi = rssi;
    outMsg.snr = snr;
    outMsg.timestamp = ts;

    Serial.printf("[MeshCoreRX] MSG [%s] %s: %s (RSSI=%.0f SNR=%.1f)\n",
                  outMsg.channel.c_str(), outMsg.sender.c_str(), outMsg.text.c_str(), rssi, snr);
    return true;
  }

  Serial.printf("[MeshCoreRX] GRP_TXT unknown key (hash=0x%02X, %uB) RSSI=%.0f SNR=%.1f\n",
                chHash, (unsigned)payloadLen, rssi, snr);
  return false;
}

} // namespace MeshCoreRx
