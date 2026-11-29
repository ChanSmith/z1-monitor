#pragma once

#include <Arduino.h>
#include <stdint.h>
#include "config_store.h"

namespace cam_stream {

constexpr int16_t kCamMaxW = 560;
constexpr int16_t kCamMaxH = 420;
constexpr size_t kCamFbBytes = static_cast<size_t>(kCamMaxW) * static_cast<size_t>(kCamMaxH) * sizeof(uint16_t);
constexpr size_t kRxBufBytes = 65536;

enum class StreamMode : uint8_t {
  Delta = 0,
  Roi = 1,
  Full = 2,
};

struct StreamStatus {
  bool connected = false;
  bool connecting = false;
  bool hasFrame = false;
  uint16_t frameW = 0;
  uint16_t frameH = 0;
  float measuredFps = 0.0f;
  String lastError;
};

void init(const config_store::AppConfig& cfg);
void applyConfig(const config_store::AppConfig& cfg);

// Lifecycle: ONLY connects when active == true; closes socket immediately when false.
void setDesiredActive(bool active);

// Live stream options (sends JSON text frame when connected, without reconnecting).
void setStreamOptions(bool zoom2x, bool glare, uint8_t mode);

// Close and immediately re-establish WebSocket connection on next loop() tick.
void forceReconnect();

// Non-blocking WebSocket pump & JPEGDEC/RGB565 patch decoder.
void loop(uint32_t nowMs);

// Returns true once whenever a new frame or status transition needs a UI redraw.
bool consumeNewFrame();

const StreamStatus& status();
bool hasFrame();
const uint16_t* framebuffer();
uint16_t frameWidth();
uint16_t frameHeight();

} // namespace cam_stream
