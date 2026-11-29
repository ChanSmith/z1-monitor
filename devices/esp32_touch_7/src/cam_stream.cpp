#include "cam_stream.h"

#include <JPEGDEC.h>
#include <WiFi.h>
#include <WiFiClient.h>
#include <esp_heap_caps.h>
#include <esp_system.h>
#include <algorithm>
#include <cstdio>
#include <cstring>

namespace cam_stream {

namespace {

constexpr uint16_t kDefaultPort = 8421;
constexpr uint32_t kReconnectMinMs = 1000;
constexpr uint32_t kReconnectMaxMs = 4000;
constexpr uint32_t kConnectTimeoutMs = 1200;
constexpr uint32_t kHandshakeTimeoutMs = 1500;
constexpr uint32_t kIdleSocketTimeoutMs = 8000;
constexpr uint32_t kMaxLoopWorkMs = 16;

config_store::AppConfig g_cfg;
StreamStatus g_status;

WiFiClient g_client;
JPEGDEC g_jpeg;

uint16_t* g_camFb = nullptr;
uint8_t* g_rxBuf = nullptr;

bool g_desiredActive = false;
bool g_zoom2x = false;
bool g_glare = true;
uint8_t g_mode = 0; // 0=delta, 1=roi, 2=full

bool g_dirty = false;
uint32_t g_nextReconnectMs = 0;
uint32_t g_reconnectBackoffMs = kReconnectMinMs;
uint32_t g_lastRxMs = 0;

// Rolling FPS tracker
uint32_t g_fpsWindowStartMs = 0;
uint16_t g_fpsWindowFrames = 0;

// Incremental RFC-6455 frame reader state
enum class RxStage : uint8_t {
  Header2 = 0,
  ExtLen,
  MaskKey,
  Payload,
};

RxStage g_rxStage = RxStage::Header2;
uint8_t g_hdrBuf[8] = {0};
uint8_t g_hdrGot = 0;
uint8_t g_hdrNeed = 2;
uint8_t g_opcode = 0;
bool g_masked = false;
uint8_t g_maskKey[4] = {0};
uint64_t g_payloadLen = 0;
uint64_t g_payloadGot = 0;
bool g_dropOversized = false;

// Active JPEGDEC patch offset
int16_t g_patchX = 0;
int16_t g_patchY = 0;

const char* modeToString(uint8_t mode) {
  if (mode == 1) return "roi";
  if (mode == 2) return "full";
  return "delta";
}

bool ensureBuffers() {
  if (!g_camFb) {
    g_camFb = static_cast<uint16_t*>(
        heap_caps_malloc(kCamFbBytes, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT));
    if (g_camFb) {
      std::memset(g_camFb, 0, kCamFbBytes);
    }
  }
  if (!g_rxBuf) {
    g_rxBuf = static_cast<uint8_t*>(
        heap_caps_malloc(kRxBufBytes, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT));
  }
  return (g_camFb != nullptr) && (g_rxBuf != nullptr);
}

void resetRxParser() {
  g_rxStage = RxStage::Header2;
  g_hdrGot = 0;
  g_hdrNeed = 2;
  g_opcode = 0;
  g_masked = false;
  g_payloadLen = 0;
  g_payloadGot = 0;
  g_dropOversized = false;
}

void closeSocket(const char* errText, bool clearFrame) {
  const bool wasConnected = g_status.connected || g_status.connecting;
  if (g_client.connected()) {
    g_client.stop();
  }
  resetRxParser();
  g_status.connected = false;
  g_status.connecting = false;
  g_status.measuredFps = 0.0f;
  g_fpsWindowStartMs = 0;
  g_fpsWindowFrames = 0;
  if (clearFrame) {
    g_status.hasFrame = false;
    g_status.frameW = 0;
    g_status.frameH = 0;
  }
  if (errText != nullptr) {
    g_status.lastError = errText;
  }
  if (wasConnected || clearFrame) {
    g_dirty = true;
  }
}

void base64Encode16(const uint8_t in[16], char out[25]) {
  static constexpr char kB64[] =
      "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
  int o = 0;
  for (int i = 0; i < 16; i += 3) {
    const uint32_t b0 = in[i];
    const uint32_t b1 = (i + 1 < 16) ? in[i + 1] : 0u;
    const uint32_t b2 = (i + 2 < 16) ? in[i + 2] : 0u;
    const uint32_t tri = (b0 << 16) | (b1 << 8) | b2;
    out[o++] = kB64[(tri >> 18) & 0x3Fu];
    out[o++] = kB64[(tri >> 12) & 0x3Fu];
    out[o++] = (i + 1 < 16) ? kB64[(tri >> 6) & 0x3Fu] : '=';
    out[o++] = (i + 2 < 16) ? kB64[tri & 0x3Fu] : '=';
  }
  out[o] = '\0';
}

bool sendWsFrame(uint8_t opcode, const uint8_t* payload, size_t len) {
  if (!g_client.connected() || len > 125) {
    return false;
  }
  uint8_t frame[2 + 4 + 125];
  frame[0] = static_cast<uint8_t>(0x80u | (opcode & 0x0Fu));
  frame[1] = static_cast<uint8_t>(0x80u | static_cast<uint8_t>(len));
  const uint32_t r = esp_random();
  frame[2] = static_cast<uint8_t>(r & 0xFFu);
  frame[3] = static_cast<uint8_t>((r >> 8) & 0xFFu);
  frame[4] = static_cast<uint8_t>((r >> 16) & 0xFFu);
  frame[5] = static_cast<uint8_t>((r >> 24) & 0xFFu);
  for (size_t i = 0; i < len; ++i) {
    frame[6 + i] = static_cast<uint8_t>(payload[i] ^ frame[2 + (i & 3u)]);
  }
  const size_t total = 6 + len;
  return g_client.write(frame, total) == total;
}

void sendReconfigJson() {
  if (!g_status.connected || !g_client.connected()) {
    return;
  }
  char json[120];
  const int n = std::snprintf(
      json,
      sizeof(json),
      "{\"mode\":\"%s\",\"enhance\":%s,\"crop\":\"%s\"}",
      modeToString(g_mode),
      g_glare ? "true" : "false",
      g_zoom2x ? "160,120,320,240" : "");
  if (n > 0 && static_cast<size_t>(n) <= 125) {
    if (!sendWsFrame(0x01, reinterpret_cast<const uint8_t*>(json), static_cast<size_t>(n))) {
      closeSocket("WS send failed", false);
    }
  }
}

int jpegDrawCallback(JPEGDRAW* pDraw) {
  if (!g_camFb || !pDraw || !pDraw->pPixels) {
    return 0;
  }
  const int16_t dstX0 = static_cast<int16_t>(g_patchX + pDraw->x);
  const int16_t dstY0 = static_cast<int16_t>(g_patchY + pDraw->y);
  const int16_t bw = static_cast<int16_t>(pDraw->iWidth);
  const int16_t bh = static_cast<int16_t>(pDraw->iHeight);
  const int16_t stride = static_cast<int16_t>(pDraw->iWidthUsed > 0 ? pDraw->iWidthUsed : bw);

  int16_t srcCol0 = 0;
  int16_t copyW = stride;
  if (dstX0 < 0) {
    srcCol0 = static_cast<int16_t>(-dstX0);
    copyW = static_cast<int16_t>(copyW - srcCol0);
  }
  if (dstX0 + srcCol0 + copyW > kCamMaxW) {
    copyW = static_cast<int16_t>(kCamMaxW - (dstX0 + srcCol0));
  }
  if (copyW <= 0) {
    return 1;
  }

  for (int16_t row = 0; row < bh; ++row) {
    const int16_t dy = static_cast<int16_t>(dstY0 + row);
    if (dy < 0 || dy >= kCamMaxH) {
      continue;
    }
    const uint16_t* srcRow = pDraw->pPixels + static_cast<int32_t>(row) * bw + srcCol0;
    uint16_t* dstRow = g_camFb + static_cast<int32_t>(dy) * kCamMaxW + dstX0 + srcCol0;
    std::memcpy(dstRow, srcRow, static_cast<size_t>(copyW) * sizeof(uint16_t));
  }
  return 1;
}

bool decodeBinaryFrame(uint8_t* data, size_t len, uint32_t nowMs) {
  if (!g_camFb || !data || len < 4) {
    return false;
  }

  bool decoded = false;
  if (len >= 12 && data[0] == 'Z' && data[1] == '1') {
    const uint8_t flags = data[2];
    const uint16_t px = static_cast<uint16_t>(data[4] | (static_cast<uint16_t>(data[5]) << 8));
    const uint16_t py = static_cast<uint16_t>(data[6] | (static_cast<uint16_t>(data[7]) << 8));
    const uint16_t pw = static_cast<uint16_t>(data[8] | (static_cast<uint16_t>(data[9]) << 8));
    const uint16_t ph = static_cast<uint16_t>(data[10] | (static_cast<uint16_t>(data[11]) << 8));

    const bool isKeyframe = (flags & 0x01u) != 0;
    const bool isRgb565 = (flags & 0x02u) != 0;

    if (isKeyframe) {
      g_status.frameW = std::min<uint16_t>(pw, static_cast<uint16_t>(kCamMaxW));
      g_status.frameH = std::min<uint16_t>(ph, static_cast<uint16_t>(kCamMaxH));
    } else if (g_status.frameW == 0 || g_status.frameH == 0) {
      // Ignore delta patch until first keyframe establishes canvas dimensions
      return false;
    }

    uint8_t* body = data + 12;
    const size_t bodyLen = len - 12;

    if (isRgb565) {
      if (pw > 0 && ph > 0 && px < kCamMaxW && py < kCamMaxH) {
        const uint16_t copyW = std::min<uint16_t>(pw, static_cast<uint16_t>(kCamMaxW - px));
        const uint16_t copyH = std::min<uint16_t>(ph, static_cast<uint16_t>(kCamMaxH - py));
        const size_t rowSrcBytes = static_cast<size_t>(pw) * sizeof(uint16_t);
        const size_t rowCopyBytes = static_cast<size_t>(copyW) * sizeof(uint16_t);
        for (uint16_t row = 0; row < copyH; ++row) {
          const size_t off = static_cast<size_t>(row) * rowSrcBytes;
          if (off + rowCopyBytes > bodyLen) {
            break;
          }
          uint16_t* dstRow = g_camFb + static_cast<size_t>(py + row) * kCamMaxW + px;
          std::memcpy(dstRow, body + off, rowCopyBytes);
        }
        decoded = true;
      }
    } else {
      g_patchX = static_cast<int16_t>(px);
      g_patchY = static_cast<int16_t>(py);
      if (bodyLen >= 4 && g_jpeg.openRAM(body, static_cast<int>(bodyLen), jpegDrawCallback)) {
        g_jpeg.setPixelType(RGB565_LITTLE_ENDIAN);
        decoded = (g_jpeg.decode(0, 0, 0) != 0);
        g_jpeg.close();
      }
    }
  } else if (data[0] == 0xFF && data[1] == 0xD8) {
    // Raw baseline JPEG frame (mode == full)
    g_patchX = 0;
    g_patchY = 0;
    if (g_jpeg.openRAM(data, static_cast<int>(len), jpegDrawCallback)) {
      g_status.frameW = std::min<uint16_t>(
          static_cast<uint16_t>(g_jpeg.getWidth()), static_cast<uint16_t>(kCamMaxW));
      g_status.frameH = std::min<uint16_t>(
          static_cast<uint16_t>(g_jpeg.getHeight()), static_cast<uint16_t>(kCamMaxH));
      g_jpeg.setPixelType(RGB565_LITTLE_ENDIAN);
      decoded = (g_jpeg.decode(0, 0, 0) != 0);
      g_jpeg.close();
    }
  }

  if (decoded) {
    g_status.hasFrame = true;
    g_status.lastError = "";
    g_dirty = true;

    if (g_fpsWindowStartMs == 0) {
      g_fpsWindowStartMs = nowMs;
      g_fpsWindowFrames = 1;
    } else {
      ++g_fpsWindowFrames;
      const uint32_t dt = nowMs - g_fpsWindowStartMs;
      if (dt >= 750) {
        g_status.measuredFps = (static_cast<float>(g_fpsWindowFrames) * 1000.0f) / static_cast<float>(dt);
        g_fpsWindowStartMs = nowMs;
        g_fpsWindowFrames = 0;
      }
    }
  }
  return decoded;
}

bool connectWebSocket(uint32_t nowMs) {
  if (!ensureBuffers()) {
    g_status.lastError = "PSRAM alloc failed";
    g_dirty = true;
    return false;
  }

  String host = g_cfg.serverHost;
  host.trim();
  if (host.isEmpty()) {
    g_status.lastError = "No server host";
    g_dirty = true;
    return false;
  }
  if (WiFi.status() != WL_CONNECTED) {
    g_status.lastError = "Wi-Fi offline";
    g_dirty = true;
    return false;
  }

  const uint16_t port = (g_cfg.serverPort == 0) ? kDefaultPort : g_cfg.serverPort;
  g_status.connecting = true;
  g_status.lastError = "";
  g_dirty = true;

  g_client.stop();
  if (!g_client.connect(host.c_str(), port, kConnectTimeoutMs)) {
    g_status.connecting = false;
    g_status.lastError = "Server unreachable";
    g_dirty = true;
    return false;
  }
  g_client.setNoDelay(true);

  uint8_t keyBytes[16];
  for (int i = 0; i < 16; i += 4) {
    const uint32_t r = esp_random();
    keyBytes[i] = static_cast<uint8_t>(r & 0xFFu);
    keyBytes[i + 1] = static_cast<uint8_t>((r >> 8) & 0xFFu);
    keyBytes[i + 2] = static_cast<uint8_t>((r >> 16) & 0xFFu);
    keyBytes[i + 3] = static_cast<uint8_t>((r >> 24) & 0xFFu);
  }
  char wsKey[25];
  base64Encode16(keyBytes, wsKey);

  char req[384];
  const int reqLen = std::snprintf(
      req,
      sizeof(req),
      "GET /api/monitor/camera/ws?w=%d&h=%d&q=72&fps=15&mode=%s&enhance=%d%s HTTP/1.1\r\n"
      "Host: %s:%u\r\n"
      "Upgrade: websocket\r\n"
      "Connection: Upgrade\r\n"
      "Sec-WebSocket-Key: %s\r\n"
      "Sec-WebSocket-Version: 13\r\n"
      "\r\n",
      static_cast<int>(kCamMaxW),
      static_cast<int>(kCamMaxH),
      modeToString(g_mode),
      g_glare ? 1 : 0,
      g_zoom2x ? "&crop=160,120,320,240" : "",
      host.c_str(),
      static_cast<unsigned>(port),
      wsKey);
  if (reqLen <= 0 || static_cast<size_t>(reqLen) >= sizeof(req)) {
    closeSocket("WS request overflow", false);
    return false;
  }

  if (g_client.write(reinterpret_cast<const uint8_t*>(req), static_cast<size_t>(reqLen)) !=
      static_cast<size_t>(reqLen)) {
    closeSocket("Handshake write err", false);
    return false;
  }

  // Read HTTP 101 Switching Protocols headers
  char hdr[512];
  size_t hdrLen = 0;
  const uint32_t deadline = millis() + kHandshakeTimeoutMs;
  bool headerDone = false;
  while (millis() < deadline && g_client.connected()) {
    while (g_client.available() > 0 && hdrLen < sizeof(hdr) - 1) {
      hdr[hdrLen++] = static_cast<char>(g_client.read());
      hdr[hdrLen] = '\0';
      if (hdrLen >= 4 &&
          hdr[hdrLen - 4] == '\r' && hdr[hdrLen - 3] == '\n' &&
          hdr[hdrLen - 2] == '\r' && hdr[hdrLen - 1] == '\n') {
        headerDone = true;
        break;
      }
    }
    if (headerDone) {
      break;
    }
    delay(2);
  }

  if (!headerDone || std::strstr(hdr, " 101 ") == nullptr) {
    closeSocket("Camera WS rejected", false);
    return false;
  }

  resetRxParser();
  g_status.connecting = false;
  g_status.connected = true;
  g_status.lastError = "";
  g_lastRxMs = nowMs;
  g_fpsWindowStartMs = nowMs;
  g_fpsWindowFrames = 0;
  g_reconnectBackoffMs = kReconnectMinMs;
  g_dirty = true;
  Serial.printf("[cam] WS connected (%s, glare=%d, zoom2x=%d)\n",
                modeToString(g_mode), g_glare ? 1 : 0, g_zoom2x ? 1 : 0);
  return true;
}

void pumpIncomingFrames(uint32_t nowMs) {
  const uint32_t startMs = millis();
  int framesHandled = 0;

  while (g_client.connected() && g_client.available() > 0) {
    if (framesHandled >= 2 || (millis() - startMs) >= kMaxLoopWorkMs) {
      break;
    }

    if (g_rxStage == RxStage::Header2) {
      while (g_hdrGot < 2 && g_client.available() > 0) {
        g_hdrBuf[g_hdrGot++] = static_cast<uint8_t>(g_client.read());
      }
      if (g_hdrGot < 2) {
        break;
      }
      g_lastRxMs = nowMs;
      g_opcode = static_cast<uint8_t>(g_hdrBuf[0] & 0x0Fu);
      g_masked = (g_hdrBuf[1] & 0x80u) != 0;
      const uint8_t len7 = static_cast<uint8_t>(g_hdrBuf[1] & 0x7Fu);
      if (len7 < 126) {
        g_payloadLen = len7;
        g_hdrGot = 0;
        g_rxStage = g_masked ? RxStage::MaskKey : RxStage::Payload;
      } else if (len7 == 126) {
        g_hdrGot = 0;
        g_hdrNeed = 2;
        g_rxStage = RxStage::ExtLen;
      } else {
        g_hdrGot = 0;
        g_hdrNeed = 8;
        g_rxStage = RxStage::ExtLen;
      }
      g_payloadGot = 0;
      g_dropOversized = (g_payloadLen > kRxBufBytes);
    }

    if (g_rxStage == RxStage::ExtLen) {
      while (g_hdrGot < g_hdrNeed && g_client.available() > 0) {
        g_hdrBuf[g_hdrGot++] = static_cast<uint8_t>(g_client.read());
      }
      if (g_hdrGot < g_hdrNeed) {
        break;
      }
      if (g_hdrNeed == 2) {
        g_payloadLen = (static_cast<uint64_t>(g_hdrBuf[0]) << 8) |
                       static_cast<uint64_t>(g_hdrBuf[1]);
      } else {
        uint64_t v = 0;
        for (int i = 0; i < 8; ++i) {
          v = (v << 8) | static_cast<uint64_t>(g_hdrBuf[i]);
        }
        g_payloadLen = v;
      }
      g_hdrGot = 0;
      g_payloadGot = 0;
      g_dropOversized = (g_payloadLen > kRxBufBytes);
      g_rxStage = g_masked ? RxStage::MaskKey : RxStage::Payload;
    }

    if (g_rxStage == RxStage::MaskKey) {
      while (g_hdrGot < 4 && g_client.available() > 0) {
        g_maskKey[g_hdrGot++] = static_cast<uint8_t>(g_client.read());
      }
      if (g_hdrGot < 4) {
        break;
      }
      g_hdrGot = 0;
      g_rxStage = RxStage::Payload;
    }

    if (g_rxStage == RxStage::Payload) {
      const uint64_t rem = g_payloadLen - g_payloadGot;
      if (rem > 0) {
        const int avail = g_client.available();
        if (avail <= 0) {
          break;
        }
        const size_t toRead = static_cast<size_t>(
            std::min<uint64_t>(rem, static_cast<uint64_t>(avail)));
        if (g_dropOversized) {
          uint8_t sink[256];
          const size_t chunk = std::min<size_t>(toRead, sizeof(sink));
          const int got = g_client.read(sink, chunk);
          if (got > 0) {
            g_payloadGot += static_cast<uint64_t>(got);
            g_lastRxMs = nowMs;
          }
        } else {
          const int got = g_client.read(g_rxBuf + g_payloadGot, toRead);
          if (got > 0) {
            if (g_masked) {
              for (int i = 0; i < got; ++i) {
                const uint64_t idx = g_payloadGot + static_cast<uint64_t>(i);
                g_rxBuf[idx] ^= g_maskKey[idx & 3u];
              }
            }
            g_payloadGot += static_cast<uint64_t>(got);
            g_lastRxMs = nowMs;
          }
        }
      }

      if (g_payloadGot >= g_payloadLen) {
        const uint8_t op = g_opcode;
        const size_t plen = g_dropOversized ? 0 : static_cast<size_t>(g_payloadLen);
        const bool dropped = g_dropOversized;
        resetRxParser();
        ++framesHandled;

        if (op == 0x02 && !dropped && plen > 0) {
          decodeBinaryFrame(g_rxBuf, plen, nowMs);
        } else if (op == 0x09) {
          // Ping -> Pong
          const size_t pongLen = std::min<size_t>(plen, 125);
          sendWsFrame(0x0A, g_rxBuf, pongLen);
        } else if (op == 0x08) {
          closeSocket("Stream closed", false);
          return;
        }
      }
    }
  }
}

} // namespace

void init(const config_store::AppConfig& cfg) {
  g_cfg = cfg;
  ensureBuffers();
}

void applyConfig(const config_store::AppConfig& cfg) {
  const bool endpointChanged =
      (cfg.serverHost != g_cfg.serverHost) || (cfg.serverPort != g_cfg.serverPort);
  g_cfg = cfg;
  if (endpointChanged && (g_status.connected || g_status.connecting)) {
    closeSocket(nullptr, true);
    g_nextReconnectMs = 0;
  }
}

void setDesiredActive(bool active) {
  if (active == g_desiredActive) {
    return;
  }
  g_desiredActive = active;
  if (!g_desiredActive) {
    closeSocket(nullptr, true);
    g_nextReconnectMs = 0;
    g_reconnectBackoffMs = kReconnectMinMs;
  } else {
    g_nextReconnectMs = 0;
    g_reconnectBackoffMs = kReconnectMinMs;
    g_dirty = true;
  }
}

void setStreamOptions(bool zoom2x, bool glare, uint8_t mode) {
  const uint8_t clampedMode = (mode <= 2) ? mode : 0;
  const bool changed = (zoom2x != g_zoom2x) || (glare != g_glare) || (clampedMode != g_mode);
  g_zoom2x = zoom2x;
  g_glare = glare;
  g_mode = clampedMode;
  if (changed && g_status.connected) {
    sendReconfigJson();
  }
}

void forceReconnect() {
  closeSocket(nullptr, true);
  g_nextReconnectMs = 0;
  g_reconnectBackoffMs = kReconnectMinMs;
  g_dirty = true;
}

void loop(uint32_t nowMs) {
  if (!g_desiredActive) {
    if (g_status.connected || g_client.connected()) {
      closeSocket(nullptr, true);
    }
    return;
  }

  if (!g_status.connected) {
    if (g_nextReconnectMs == 0 || static_cast<int32_t>(nowMs - g_nextReconnectMs) >= 0) {
      if (!connectWebSocket(nowMs)) {
        g_nextReconnectMs = nowMs + g_reconnectBackoffMs;
        g_reconnectBackoffMs = std::min<uint32_t>(kReconnectMaxMs, g_reconnectBackoffMs + 1000);
      }
    }
    return;
  }

  if (!g_client.connected()) {
    closeSocket("Stream disconnected", false);
    g_nextReconnectMs = nowMs + kReconnectMinMs;
    return;
  }

  pumpIncomingFrames(nowMs);

  if (g_status.connected && (nowMs - g_lastRxMs) >= kIdleSocketTimeoutMs) {
    closeSocket("Camera stream timeout", false);
    g_nextReconnectMs = nowMs + kReconnectMinMs;
  }
}

bool consumeNewFrame() {
  if (!g_dirty) {
    return false;
  }
  g_dirty = false;
  return true;
}

const StreamStatus& status() {
  return g_status;
}

bool hasFrame() {
  return g_status.hasFrame && (g_camFb != nullptr) && g_status.frameW > 0 && g_status.frameH > 0;
}

const uint16_t* framebuffer() {
  return g_camFb;
}

uint16_t frameWidth() {
  return g_status.frameW;
}

uint16_t frameHeight() {
  return g_status.frameH;
}

} // namespace cam_stream
