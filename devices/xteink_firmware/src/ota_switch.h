#pragma once
// ============================================================================
// ota_switch.h — Safe Dual-Boot OTA Slot Switcher for Xteink + CrossPoint
//
// Byte-compatible with CrossPoint Reader's `src/network/OtaBootSwitch.cpp`
// and `src/util/FirmwareBoardTag.cpp`:
//   1. Embeds the `CROSSPOINT-BOARD-V1:<board>;` marker in `.rodata` so
//      CrossPoint's "Settings -> System -> SD Card Firmware Update" validates
//      that the right `.bin` (`x4pro`, `x4c`, or `x4`) is being flashed.
//   2. Uses the exact ESP-IDF `esp_ota_select_entry_t` 32-byte sector layout
//      and `esp_rom_crc32_le(UINT32_MAX, &seq, 4)` CRC calculation to flip
//      between `ota_0` and `ota_1` on the inactive 4 KiB `otadata` sector,
//      preserving power-loss rollback safety.
//   3. Verifies the target OTA partition starts with ESP image magic `0xE9`
//      before switching so an empty secondary slot can never brick boot.
// ============================================================================

#include <Arduino.h>
#include <esp_ota_ops.h>
#include <esp_partition.h>
#include <esp_rom_crc.h>
#include <esp_system.h>

#include <cstdint>
#include <cstring>

namespace ota_boot {

// Embedded board marker scanned by CrossPoint's FirmwareFlasher / FirmwareBoardTag
#if defined(BOARD_XTEINK_X4PRO)
alignas(4) extern const char kCrossPointBoardTag[] __attribute__((used)) =
    "CROSSPOINT-BOARD-V1:x4pro;";
static constexpr const char* kBoardShortName = "Xteink X4 Pro";
static constexpr const char* kBoardSlug = "x4pro";
#elif defined(BOARD_XTEINK_X4C)
alignas(4) extern const char kCrossPointBoardTag[] __attribute__((used)) =
    "CROSSPOINT-BOARD-V1:x4c;";
static constexpr const char* kBoardShortName = "Xteink X4 Classic";
static constexpr const char* kBoardSlug = "x4c";
#else
alignas(4) extern const char kCrossPointBoardTag[] __attribute__((used)) =
    "CROSSPOINT-BOARD-V1:x4;";
static constexpr const char* kBoardShortName = "Xteink X4";
static constexpr const char* kBoardSlug = "x4";
#endif

// Touch every byte of the board tag through a volatile sink so --gc-sections never strips it.
inline const char* retainBoardTag() {
  volatile uint32_t acc = 0;
  for (size_t i = 0; i < sizeof(kCrossPointBoardTag); ++i) {
    acc ^= static_cast<uint8_t>(kCrossPointBoardTag[i]);
  }
  (void)acc;
  return kCrossPointBoardTag;
}

enum class Status : uint8_t {
  OK = 0,
  INVALID_TARGET,
  OTADATA_NOT_FOUND,
  TARGET_EMPTY,
  FLASH_IO_ERROR,
};

inline const char* statusMessage(Status s) {
  switch (s) {
    case Status::OK:
      return "OK";
    case Status::INVALID_TARGET:
      return "Other OTA partition not found";
    case Status::OTADATA_NOT_FOUND:
      return "otadata partition missing";
    case Status::TARGET_EMPTY:
      return "Other OTA slot has no firmware";
    case Status::FLASH_IO_ERROR:
      return "otadata flash write failed";
  }
  return "Unknown error";
}

namespace detail {

constexpr size_t kSectorSize = 0x1000;  // 4 KiB SPI flash erase sector

enum OtaImgState : uint32_t {
  IMG_PENDING_VERIFY = 0x1U,
  IMG_VALID = 0x2U,    // ESP_OTA_IMG_VALID in esp_flash_partitions.h
  IMG_INVALID = 0x3U,  // ESP_OTA_IMG_INVALID
  IMG_ABORTED = 0x4U,  // ESP_OTA_IMG_ABORTED
};

struct SelectEntry {
  uint32_t otaSeq;
  uint8_t seqLabel[20];
  uint32_t otaState;
  uint32_t crc;  // esp_rom_crc32_le(UINT32_MAX, &otaSeq, 4)
};
static_assert(sizeof(SelectEntry) == 32, "SelectEntry must match esp_ota_select_entry_t");

inline uint32_t seqCrc(uint32_t seq) {
  return esp_rom_crc32_le(UINT32_MAX, reinterpret_cast<const uint8_t*>(&seq), sizeof(seq));
}

inline bool entryValid(const SelectEntry& e) {
  return e.otaSeq != UINT32_MAX && e.otaState != IMG_INVALID && e.otaState != IMG_ABORTED &&
         e.crc == seqCrc(e.otaSeq);
}

inline bool partitionHasValidAppHeader(const esp_partition_t* part) {
  if (!part || part->size < 0x1000) return false;
  uint8_t hdr[16] = {};
  if (esp_partition_read(part, 0, hdr, sizeof(hdr)) != ESP_OK) return false;
  // Standard ESP32/S3/C3 app image magic is 0xE9 at offset 0.
  return hdr[0] == 0xE9;
}

}  // namespace detail

// Exact port of CrossPoint's ota_boot::switchBootTarget(), writing the next
// monotonic ota_seq whose `(seq - 1) % 2 == destOtaIdx` into the inactive
// otadata sector while keeping the currently active sector untouched.
inline Status switchBootTarget(const esp_partition_t* target) {
  if (!target || target->type != ESP_PARTITION_TYPE_APP ||
      (target->subtype != ESP_PARTITION_SUBTYPE_APP_OTA_0 &&
       target->subtype != ESP_PARTITION_SUBTYPE_APP_OTA_1)) {
    return Status::INVALID_TARGET;
  }

  if (!detail::partitionHasValidAppHeader(target)) {
    return Status::TARGET_EMPTY;
  }

  const esp_partition_t* otadata =
      esp_partition_find_first(ESP_PARTITION_TYPE_DATA, ESP_PARTITION_SUBTYPE_DATA_OTA, nullptr);
  if (!otadata || otadata->size < 2 * detail::kSectorSize) {
    return Status::OTADATA_NOT_FOUND;
  }

  detail::SelectEntry s0{}, s1{};
  if (esp_partition_read(otadata, 0, &s0, sizeof(s0)) != ESP_OK ||
      esp_partition_read(otadata, detail::kSectorSize, &s1, sizeof(s1)) != ESP_OK) {
    return Status::FLASH_IO_ERROR;
  }

  const bool v0 = detail::entryValid(s0);
  const bool v1 = detail::entryValid(s1);

  uint32_t curSeq = 0;
  size_t writeOffset = 0;
  if (v0 && v1) {
    if (s0.otaSeq >= s1.otaSeq) {
      curSeq = s0.otaSeq;
      writeOffset = detail::kSectorSize;
    } else {
      curSeq = s1.otaSeq;
      writeOffset = 0;
    }
  } else if (v0) {
    curSeq = s0.otaSeq;
    writeOffset = detail::kSectorSize;
  } else if (v1) {
    curSeq = s1.otaSeq;
    writeOffset = 0;
  }

  // Bootloader slot mapping for 2 OTA partitions: slot = (ota_seq - 1) % 2.
  const uint32_t destIdx = static_cast<uint32_t>(target->subtype - ESP_PARTITION_SUBTYPE_APP_OTA_0);
  uint32_t newSeq = curSeq + 1;
  if (((newSeq - 1) % 2) != destIdx) {
    newSeq++;
  }

  detail::SelectEntry next{};
  std::memset(&next, 0xFF, sizeof(next));
  next.otaSeq = newSeq;
  next.otaState = detail::IMG_VALID;
  next.crc = detail::seqCrc(newSeq);

  if (esp_partition_erase_range(otadata, writeOffset, detail::kSectorSize) != ESP_OK) {
    return Status::FLASH_IO_ERROR;
  }
  if (esp_partition_write(otadata, writeOffset, &next, sizeof(next)) != ESP_OK) {
    return Status::FLASH_IO_ERROR;
  }
  return Status::OK;
}

// Finds the non-running OTA slot (ota_0 if running from ota_1, or ota_1 if
// running from ota_0) and switches otadata to boot it on next restart.
inline Status switchToOtherSlot(const char** outSlotLabel = nullptr) {
  const esp_partition_t* running = esp_ota_get_running_partition();
  esp_partition_subtype_t targetSub = ESP_PARTITION_SUBTYPE_APP_OTA_0;
  if (running && running->subtype == ESP_PARTITION_SUBTYPE_APP_OTA_0) {
    targetSub = ESP_PARTITION_SUBTYPE_APP_OTA_1;
  }
  const esp_partition_t* target =
      esp_partition_find_first(ESP_PARTITION_TYPE_APP, targetSub, nullptr);
  if (!target) {
    target = esp_ota_get_next_update_partition(nullptr);
  }
  if (outSlotLabel && target) {
    *outSlotLabel = target->label;
  }
  return switchBootTarget(target);
}

inline const char* runningSlotLabel() {
  const esp_partition_t* running = esp_ota_get_running_partition();
  return running ? running->label : "unknown";
}

}  // namespace ota_boot
