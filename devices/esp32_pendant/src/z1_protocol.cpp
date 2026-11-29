#include "z1_protocol.h"

#include <algorithm>
#include <cstdlib>
#include <cstring>

namespace z1 {

uint16_t crc16Xmodem(const uint8_t* data, size_t len) {
    uint16_t crc = 0x0000;
    for (size_t i = 0; i < len; ++i) {
        crc ^= static_cast<uint16_t>(data[i]) << 8;
        for (int b = 0; b < 8; ++b) {
            if (crc & 0x8000) {
                crc = static_cast<uint16_t>((crc << 1) ^ 0x1021);
            } else {
                crc = static_cast<uint16_t>(crc << 1);
            }
        }
    }
    return crc;
}

std::vector<uint8_t> buildFrame(uint8_t ptype, const uint8_t* payload, size_t len) {
    const uint16_t frameLen = static_cast<uint16_t>(1 + len + 2);
    std::vector<uint8_t> pkt;
    pkt.reserve(2 + 2 + 1 + len + 2 + 2);

    pkt.push_back(FRAME_HDR_0);
    pkt.push_back(FRAME_HDR_1);
    pkt.push_back(static_cast<uint8_t>((frameLen >> 8) & 0xFF));
    pkt.push_back(static_cast<uint8_t>(frameLen & 0xFF));
    pkt.push_back(ptype);
    if (payload && len > 0) {
        pkt.insert(pkt.end(), payload, payload + len);
    }

    // CRC16-XMODEM over [len_hi, len_lo, ptype, payload...]
    const uint16_t crc = crc16Xmodem(&pkt[2], 3 + len);
    pkt.push_back(static_cast<uint8_t>((crc >> 8) & 0xFF));
    pkt.push_back(static_cast<uint8_t>(crc & 0xFF));
    pkt.push_back(FRAME_TAIL_0);
    pkt.push_back(FRAME_TAIL_1);
    return pkt;
}

std::vector<uint8_t> buildCtrlSingleFrame(uint8_t rtByte) {
    return buildFrame(PTYPE_CTRL_SINGLE, &rtByte, 1);
}

std::vector<uint8_t> buildCtrlMultiFrame(const char* asciiCmd) {
    if (!asciiCmd) {
        return buildFrame(PTYPE_CTRL_MULTI, nullptr, 0);
    }
    size_t len = std::strlen(asciiCmd);
    // Makera Z1 firmware breaks on trailing \r or \n in 0xA2 frames
    while (len > 0 && (asciiCmd[len - 1] == '\r' || asciiCmd[len - 1] == '\n')) {
        --len;
    }
    return buildFrame(PTYPE_CTRL_MULTI, reinterpret_cast<const uint8_t*>(asciiCmd), len);
}

void FrameStreamDecoder::reset() {
    buf_.clear();
}

void FrameStreamDecoder::push(const uint8_t* data, size_t len) {
    if (!data || len == 0) return;
    if (buf_.size() + len > 32768) {
        buf_.clear();
    }
    buf_.insert(buf_.end(), data, data + len);
}

bool FrameStreamDecoder::nextFrame(MakeraFrame& out) {
    while (buf_.size() >= 9) {
        size_t hdrIdx = buf_.size();
        for (size_t i = 0; i + 1 < buf_.size(); ++i) {
            if (buf_[i] == FRAME_HDR_0 && buf_[i + 1] == FRAME_HDR_1) {
                hdrIdx = i;
                break;
            }
        }
        if (hdrIdx == buf_.size()) {
            const uint8_t last = buf_.back();
            buf_.clear();
            if (last == FRAME_HDR_0) {
                buf_.push_back(last);
            }
            return false;
        }
        if (hdrIdx > 0) {
            buf_.erase(buf_.begin(), buf_.begin() + hdrIdx);
        }
        if (buf_.size() < 9) {
            return false;
        }

        const uint16_t frameLen = (static_cast<uint16_t>(buf_[2]) << 8) | buf_[3];
        if (frameLen < 3 || frameLen > 16384) {
            buf_.erase(buf_.begin(), buf_.begin() + 2);
            continue;
        }
        const size_t totalBytes = 4 + static_cast<size_t>(frameLen) + 2;
        if (buf_.size() < totalBytes) {
            return false;
        }
        if (buf_[totalBytes - 2] != FRAME_TAIL_0 || buf_[totalBytes - 1] != FRAME_TAIL_1) {
            buf_.erase(buf_.begin(), buf_.begin() + 2);
            continue;
        }

        const size_t payloadLen = static_cast<size_t>(frameLen) - 3;
        const uint16_t rxCrc =
            (static_cast<uint16_t>(buf_[5 + payloadLen]) << 8) | buf_[6 + payloadLen];
        const uint16_t calcCrc = crc16Xmodem(&buf_[2], 3 + payloadLen);
        if (rxCrc != calcCrc) {
            buf_.erase(buf_.begin(), buf_.begin() + 2);
            continue;
        }

        out.ptype = buf_[4];
        out.payload.assign(buf_.begin() + 5, buf_.begin() + 5 + payloadLen);
        buf_.erase(buf_.begin(), buf_.begin() + totalBytes);
        return true;
    }
    return false;
}

void ConsoleLineAssembler::reset() {
    partial_.clear();
}

std::vector<String> ConsoleLineAssembler::feed(const uint8_t* data, size_t len) {
    std::vector<String> lines;
    for (size_t i = 0; i < len; ++i) {
        char c = static_cast<char>(data[i]);
        if (c == '\r') continue;
        if (c == '\n') {
            partial_.trim();
            if (partial_.length() > 0) {
                lines.push_back(partial_);
            }
            partial_.clear();
        } else {
            if (partial_.length() < 512) {
                partial_ += c;
            }
        }
    }
    return lines;
}

bool parseDiscoveryDatagram(const char* text, const String& senderIp, uint32_t nowMs, DiscoveredMachine& out) {
    if (!text) return false;
    String s(text);
    s.trim();
    if (s.length() == 0) return false;

    std::vector<String> parts;
    int start = 0;
    while (start <= static_cast<int>(s.length())) {
        int comma = s.indexOf(',', start);
        if (comma < 0) {
            String tok = s.substring(start);
            tok.trim();
            parts.push_back(tok);
            break;
        }
        String tok = s.substring(start, comma);
        tok.trim();
        parts.push_back(tok);
        start = comma + 1;
    }
    if (parts.size() < 2) return false;

    out.name = parts[0].length() ? parts[0] : String("Makera Z1");
    out.ip = parts[1].length() ? parts[1] : senderIp;
    if (out.ip.length() == 0) return false;

    out.port = 2222;
    if (parts.size() >= 3 && parts[2].length() > 0) {
        int p = parts[2].toInt();
        if (p > 0 && p <= 65535) out.port = static_cast<uint16_t>(p);
    }

    out.busy = false;
    if (parts.size() >= 4 && parts[3].length() > 0) {
        String b = parts[3];
        b.toLowerCase();
        out.busy = (b == "1" || b == "true" || b == "yes" || b == "busy");
    }

    out.version = parts.size() >= 5 ? parts[4] : String("");
    out.lastSeenMs = nowMs;
    return true;
}

static int parseFloatCsv(const String& csv, float* dst, int maxCount) {
    int count = 0;
    int start = 0;
    while (start <= static_cast<int>(csv.length()) && count < maxCount) {
        int comma = csv.indexOf(',', start);
        String tok = (comma < 0) ? csv.substring(start) : csv.substring(start, comma);
        tok.trim();
        if (tok.length() > 0) {
            dst[count++] = tok.toFloat();
        }
        if (comma < 0) break;
        start = comma + 1;
    }
    return count;
}

bool parseStatusPayload(const uint8_t* payload, size_t len, uint32_t nowMs, Z1Telemetry& out) {
    if (!payload || len < 3) return false;
    String text;
    text.reserve(len + 1);
    for (size_t i = 0; i < len; ++i) {
        text += static_cast<char>(payload[i]);
    }
    int lt = text.indexOf('<');
    int gt = text.lastIndexOf('>');
    if (lt < 0 || gt <= lt) return false;

    String inner = text.substring(lt + 1, gt);
    inner.trim();
    if (inner.length() == 0) return false;

    out = Z1Telemetry{};
    out.valid = true;
    out.updatedAtMs = nowMs;

    int bar = inner.indexOf('|');
    out.rawState = (bar < 0) ? inner : inner.substring(0, bar);
    out.rawState.trim();
    if (out.rawState.length() == 0) out.rawState = "Idle";
    int colon = out.rawState.indexOf(':');
    out.state = (colon < 0) ? out.rawState : out.rawState.substring(0, colon);
    out.state.trim();
    if (out.state.length() == 0) out.state = "Idle";

    int pos = (bar < 0) ? inner.length() : bar + 1;
    while (pos < static_cast<int>(inner.length())) {
        int nextBar = inner.indexOf('|', pos);
        String tok = (nextBar < 0) ? inner.substring(pos) : inner.substring(pos, nextBar);
        pos = (nextBar < 0) ? inner.length() : nextBar + 1;

        int sep = tok.indexOf(':');
        if (sep < 0) continue;
        String key = tok.substring(0, sep);
        String val = tok.substring(sep + 1);
        key.trim();

        float vals[6] = {0};
        int n = parseFloatCsv(val, vals, 6);
        if (n <= 0) continue;

        if (key == "MPos") {
            for (int i = 0; i < 3 && i < n; ++i) out.mpos[i] = vals[i];
        } else if (key == "WPos") {
            for (int i = 0; i < 3 && i < n; ++i) out.wpos[i] = vals[i];
        } else if (key == "F") {
            out.feedCur = vals[0];
            if (n >= 2) out.feedReq = vals[1];
            if (n >= 3 && vals[2] > 0.0f) out.feedOverridePct = vals[2];
        } else if (key == "S") {
            out.rpm = vals[0];
            if (n >= 2) out.targetRpm = vals[1];
            if (n >= 3 && vals[2] > 0.0f) out.spindleOverridePct = vals[2];
        } else if (key == "T") {
            out.activeTool = static_cast<int>(vals[0] + 0.5f);
            if (n >= 3) out.targetTool = static_cast<int>(vals[2] + 0.5f);
        } else if (key == "P") {
            out.hasPField = true;
            out.playedLines = static_cast<uint32_t>(std::max(0.0f, vals[0]));
            if (n >= 2) out.filePct = std::max(0.0f, std::min(100.0f, vals[1]));
            if (n >= 3) out.elapsedSec = std::max(0.0f, vals[2]);
        }
    }
    return true;
}

void PoliteCoexistenceTracker::reset(uint32_t nowMs) {
    connectedMs = nowMs;
    lastStatusRxMs = nowMs;
    lastPollTxMs = 0;
    sdTransferActiveUntilMs = 0;
    lastProgressTxMs = 0;
    currentPollIntervalMs = pollIdleMs;
    gotAnyStatusSinceConnect = false;
    prevHasPField = false;
    prevPlayedLines = 0;
    prevFilePct = 0.0f;
    prevElapsedSec = 0.0f;
    needProgressQuery = false;
    progressQueriedForJob = false;
    progressUnsupported = false;
    sdFilename = "";
    sdPath = "";
}

void PoliteCoexistenceTracker::setAdaptivePollTier(bool nearToolOrHold, bool isRunning) {
    if (nearToolOrHold) {
        currentPollIntervalMs = pollNearSwapMs;
    } else if (isRunning) {
        currentPollIntervalMs = pollSteadyRunMs;
    } else {
        currentPollIntervalMs = pollIdleMs;
    }
}

bool PoliteCoexistenceTracker::inSdBackoff(uint32_t nowMs) const {
    return static_cast<int32_t>(sdTransferActiveUntilMs - nowMs) > 0;
}

bool PoliteCoexistenceTracker::shouldSendStatusPoll(uint32_t nowMs) const {
    if (inSdBackoff(nowMs)) return false;
    // Wait up to 14s on initial connect if z1-monitor is in its 12s Idle background tier so we
    // stay 100% passive when z1-monitor/Studio is active, or probe once if completely standalone!
    const uint32_t silenceMs = (!gotAnyStatusSinceConnect && lastPollTxMs == 0)
        ? 14000U
        : currentPollIntervalMs;
    if ((nowMs - lastStatusRxMs) < silenceMs) return false;
    if (lastPollTxMs != 0 && (nowMs - lastPollTxMs) < silenceMs) return false;
    return true;
}

bool PoliteCoexistenceTracker::shouldSendProgressQuery(uint32_t nowMs) const {
    if (!needProgressQuery || progressUnsupported || inSdBackoff(nowMs)) return false;
    if (lastProgressTxMs != 0 && (nowMs - lastProgressTxMs) < progressMinIntervalMs) return false;
    return true;
}

void PoliteCoexistenceTracker::onPollSent(uint32_t nowMs) {
    lastPollTxMs = nowMs;
    pollsSentCount++;
}

void PoliteCoexistenceTracker::onProgressSent(uint32_t nowMs) {
    lastProgressTxMs = nowMs;
    needProgressQuery = false;
}

static String decodeX01Spaces(String s) {
    for (size_t i = 0; i < s.length(); ++i) {
        if (s[i] == '\x01') s.setCharAt(i, ' ');
    }
    return s;
}

void PoliteCoexistenceTracker::onFrame(
    const MakeraFrame& frame,
    ConsoleLineAssembler& console,
    uint32_t nowMs,
    Z1Telemetry& telemOut,
    bool& gotTelem
) {
    gotTelem = false;
    if ((frame.ptype >= PTYPE_FILE_START && frame.ptype <= PTYPE_FILE_RETRY) ||
        (frame.ptype >= PTYPE_LOAD_INFO && frame.ptype <= PTYPE_LOAD_ERROR)) {
        sdTransferActiveUntilMs = nowMs + sdBackoffMs;
        return;
    }

    if (frame.ptype == PTYPE_STATUS_RES) {
        Z1Telemetry parsed;
        if (parseStatusPayload(frame.payload.data(), frame.payload.size(), nowMs, parsed)) {
            lastStatusRxMs = nowMs;
            gotAnyStatusSinceConnect = true;
            telemOut = parsed;
            gotTelem = true;

            if (parsed.hasPField) {
                bool regressed = prevHasPField && (
                    (parsed.playedLines + 5 < prevPlayedLines) ||
                    (parsed.filePct + 2.0f < prevFilePct) ||
                    (parsed.elapsedSec + 5.0f < prevElapsedSec)
                );
                if (regressed) {
                    sdFilename = "";
                    sdPath = "";
                    progressQueriedForJob = false;
                    needProgressQuery = false;
                }
                if ((!prevHasPField || regressed) &&
                    !progressQueriedForJob &&
                    sdFilename.length() == 0 &&
                    !progressUnsupported &&
                    parsed.state != "Alarm") {
                    needProgressQuery = true;
                    progressQueriedForJob = true;
                }
                prevPlayedLines = parsed.playedLines;
                prevFilePct = parsed.filePct;
                prevElapsedSec = parsed.elapsedSec;
            } else {
                if (parsed.state == "Idle" || parsed.state == "Sleep") {
                    sdFilename = "";
                    sdPath = "";
                }
                progressQueriedForJob = false;
                needProgressQuery = false;
                prevPlayedLines = 0;
                prevFilePct = 0.0f;
                prevElapsedSec = 0.0f;
            }
            prevHasPField = parsed.hasPField;
        }
        return;
    }

    if (frame.ptype == PTYPE_NORMAL_INFO) {
        std::vector<String> lines = console.feed(frame.payload.data(), frame.payload.size());
        for (const String& ln : lines) {
            String low = ln;
            low.toLowerCase();
            if (low.indexOf("unsupported command") >= 0) {
                progressUnsupported = true;
                needProgressQuery = false;
            }
            if (low.indexOf("file size ") >= 0 || low.startsWith("upload ") || low.startsWith("download ")) {
                sdTransferActiveUntilMs = nowMs + sdBackoffMs;
            }
            if (low.indexOf("not currently playing") >= 0) {
                sdFilename = "";
                sdPath = "";
                needProgressQuery = false;
            } else if (low.startsWith("file:")) {
                int comma = ln.indexOf(',');
                String pathPart = (comma > 5) ? ln.substring(5, comma) : ln.substring(5);
                pathPart.trim();
                pathPart = decodeX01Spaces(pathPart);
                sdPath = pathPart;
                int slash = pathPart.lastIndexOf('/');
                sdFilename = (slash >= 0) ? pathPart.substring(slash + 1) : pathPart;
                needProgressQuery = false;
            } else if (low.startsWith("file opened:")) {
                int szIdx = low.indexOf(" size:");
                String pathPart = (szIdx > 12) ? ln.substring(12, szIdx) : ln.substring(12);
                pathPart.trim();
                pathPart = decodeX01Spaces(pathPart);
                sdPath = pathPart;
                int slash = pathPart.lastIndexOf('/');
                sdFilename = (slash >= 0) ? pathPart.substring(slash + 1) : pathPart;
                needProgressQuery = false;
            }
        }
    }
}

} // namespace z1
