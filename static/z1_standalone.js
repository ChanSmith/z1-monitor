/*
 * Makera Z1 Monitor — Client-Side Standalone Engine (Zero External Dependencies)
 * MIT License — Copyright (c) 2026 ChanSmith + Antigravity
 *
 * Provides full client-side capability when running as a static web app (e.g. GitHub Pages):
 *   1. RFC 1321 MD5 + CRC16-XMODEM + Makera Z1 binary frame codec (0x8668..0x55AA)
 *   2. Direct USB WebSerial Makera Z1 client (telemetry, controls, jog/goto, tool-change confirm,
 *      SD list/download, MD5-skip framed SD upload 0xB0..0xB6, M331.1/M495/play job start)
 *   3. Pure-JS .NC G-code timeline parser, thumbnail extractor, and feed-override ETA evaluator
 *   4. Built-in offline Demo Simulator matching the Python MonitorStatus JSON schema
 */
(function initZ1StandaloneModule(rootScope) {
  "use strict";

  const FRAME_HEADER_0 = 0x86;
  const FRAME_HEADER_1 = 0x68;
  const FRAME_TAIL_0 = 0x55;
  const FRAME_TAIL_1 = 0xaa;

  const PTYPE_STATUS_RES = 0x81;
  const PTYPE_DIAG_RES = 0x82;
  const PTYPE_LOAD_INFO = 0x83;
  const PTYPE_LOAD_FINISH = 0x84;
  const PTYPE_LOAD_ERROR = 0x85;
  const PTYPE_NORMAL_INFO = 0x90;
  const PTYPE_CTRL_SINGLE = 0xa1;
  const PTYPE_CTRL_MULTI = 0xa2;
  const PTYPE_FILE_START = 0xb0;
  const PTYPE_FILE_MD5 = 0xb1;
  const PTYPE_FILE_VIEW = 0xb2;
  const PTYPE_FILE_DATA = 0xb3;
  const PTYPE_FILE_END = 0xb4;
  const PTYPE_FILE_CAN = 0xb5;
  const PTYPE_FILE_RETRY = 0xb6;

  // USB CDC RX buffer on LPC1768 is 513 bytes (SerialConsole.cpp), so USB framed transfers
  // use 128-byte blocks (matching OEM USBMode) while Wi-Fi uses 8192-byte blocks.
  const USB_FILE_BLOCK_BYTES = 128;
  const JOG_MAX_STEP_MM = 50.0;
  const JOG_MIN_FEED = 30.0;
  const JOG_MAX_FEED = 2500.0;

  const textEncoder = new TextEncoder();
  const textDecoder = new TextDecoder("utf-8", { fatal: false });

  // --------------------------------------------------------------------------
  // CRC-16/XMODEM (poly 0x1021, init 0x0000)
  // --------------------------------------------------------------------------
  const CRC16_TABLE = new Uint16Array(256);
  for (let i = 0; i < 256; i++) {
    let crc = i << 8;
    for (let b = 0; b < 8; b++) {
      crc = crc & 0x8000 ? ((crc << 1) ^ 0x1021) & 0xffff : (crc << 1) & 0xffff;
    }
    CRC16_TABLE[i] = crc;
  }

  function crc16Xmodem(bytes, start = 0, end = bytes.length) {
    let crc = 0x0000;
    for (let i = start; i < end; i++) {
      crc = ((crc << 8) & 0xffff) ^ CRC16_TABLE[((crc >> 8) ^ bytes[i]) & 0xff];
    }
    return crc;
  }

  // --------------------------------------------------------------------------
  // Pure-JS RFC 1321 MD5 (for SD upload/download verification)
  // --------------------------------------------------------------------------
  const MD5_S = [
    7, 12, 17, 22, 7, 12, 17, 22, 7, 12, 17, 22, 7, 12, 17, 22,
    5, 9, 14, 20, 5, 9, 14, 20, 5, 9, 14, 20, 5, 9, 14, 20,
    4, 11, 16, 23, 4, 11, 16, 23, 4, 11, 16, 23, 4, 11, 16, 23,
    6, 10, 15, 21, 6, 10, 15, 21, 6, 10, 15, 21, 6, 10, 15, 21,
  ];
  const MD5_K = new Uint32Array(64);
  for (let i = 0; i < 64; i++) {
    MD5_K[i] = Math.floor(Math.abs(Math.sin(i + 1)) * 0x100000000) >>> 0;
  }

  function md5Hex(input) {
    const data = input instanceof Uint8Array ? input : textEncoder.encode(String(input || ""));
    const origLen = data.length;
    const padLen = ((56 - ((origLen + 1) % 64)) + 64) % 64;
    const totalLen = origLen + 1 + padLen + 8;
    const buf = new Uint8Array(totalLen);
    buf.set(data, 0);
    buf[origLen] = 0x80;
    const view = new DataView(buf.buffer);
    const bitLenLo = (origLen * 8) >>> 0;
    const bitLenHi = Math.floor((origLen * 8) / 0x100000000) >>> 0;
    view.setUint32(totalLen - 8, bitLenLo, true);
    view.setUint32(totalLen - 4, bitLenHi, true);

    let a0 = 0x67452301;
    let b0 = 0xefcdab89;
    let c0 = 0x98badcfe;
    let d0 = 0x10325476;
    const M = new Uint32Array(16);

    for (let off = 0; off < totalLen; off += 64) {
      for (let j = 0; j < 16; j++) {
        M[j] = view.getUint32(off + j * 4, true);
      }
      let A = a0;
      let B = b0;
      let C = c0;
      let D = d0;
      for (let i = 0; i < 64; i++) {
        let F;
        let g;
        if (i < 16) {
          F = (B & C) | (~B & D);
          g = i;
        } else if (i < 32) {
          F = (D & B) | (~D & C);
          g = (5 * i + 1) & 15;
        } else if (i < 48) {
          F = B ^ C ^ D;
          g = (3 * i + 5) & 15;
        } else {
          F = C ^ (B | ~D);
          g = (7 * i) & 15;
        }
        F = (F + A + MD5_K[i] + M[g]) >>> 0;
        A = D;
        D = C;
        C = B;
        const rot = MD5_S[i];
        B = (B + (((F << rot) | (F >>> (32 - rot))) >>> 0)) >>> 0;
      }
      a0 = (a0 + A) >>> 0;
      b0 = (b0 + B) >>> 0;
      c0 = (c0 + C) >>> 0;
      d0 = (d0 + D) >>> 0;
    }

    const out = new Uint8Array(16);
    const outView = new DataView(out.buffer);
    outView.setUint32(0, a0, true);
    outView.setUint32(4, b0, true);
    outView.setUint32(8, c0, true);
    outView.setUint32(12, d0, true);
    let hex = "";
    for (let i = 0; i < 16; i++) {
      hex += out[i].toString(16).padStart(2, "0");
    }
    return hex;
  }

  // --------------------------------------------------------------------------
  // Makera Z1 Binary Frame Builders & Streaming Decoder
  // --------------------------------------------------------------------------
  function buildFrame(ptype, payload) {
    const pl =
      payload instanceof Uint8Array
        ? payload
        : typeof payload === "string"
          ? textEncoder.encode(payload)
          : new Uint8Array(0);
    const length = 1 + pl.length + 2;
    const out = new Uint8Array(2 + 2 + 1 + pl.length + 2 + 2);
    out[0] = FRAME_HEADER_0;
    out[1] = FRAME_HEADER_1;
    out[2] = (length >> 8) & 0xff;
    out[3] = length & 0xff;
    out[4] = ptype & 0xff;
    out.set(pl, 5);
    const crc = crc16Xmodem(out, 2, 5 + pl.length);
    out[5 + pl.length] = (crc >> 8) & 0xff;
    out[6 + pl.length] = crc & 0xff;
    out[7 + pl.length] = FRAME_TAIL_0;
    out[8 + pl.length] = FRAME_TAIL_1;
    return out;
  }

  function buildCtrlMultiFrame(cmd) {
    const clean = String(cmd || "").replace(/[\r\n]+$/, "");
    return buildFrame(PTYPE_CTRL_MULTI, textEncoder.encode(clean));
  }

  function formatGcodeNum(val) {
    const n = Number(val);
    if (!Number.isFinite(n)) throw new Error(`Invalid numeric value: ${val}`);
    const s = n.toFixed(3).replace(/0+$/, "").replace(/\.$/, "");
    return s === "" || s === "-0" ? "0" : s;
  }

  function clampOverridePct(pct) {
    return Math.max(10, Math.min(300, Math.round(Number(pct) || 100)));
  }

  function normalizeSdGcodePath(pathOrName, defaultDir = "/sd/gcodes") {
    const raw = String(pathOrName || "").replace(/\x01/g, " ").replace(/\\/g, "/").trim();
    if (!raw || raw.includes("\x00") || raw.includes("\r") || raw.includes("\n")) {
      throw new Error("SD file path is required");
    }
    const parts = raw.split("/").filter((p) => p && p !== ".");
    if (!parts.length || parts.some((p) => p === "..")) {
      throw new Error(`Invalid SD file path: ${pathOrName}`);
    }
    const cleanName = parts[parts.length - 1].trim();
    if (!cleanName || cleanName.startsWith(".")) {
      throw new Error(`Invalid SD filename: ${pathOrName}`);
    }
    let sdPath;
    if (raw.startsWith("/sd/")) {
      sdPath = "/" + parts.join("/");
    } else {
      const baseDir = "/" + String(defaultDir || "/sd/gcodes").replace(/\x01/g, " ").replace(/\\/g, "/").split("/").filter(Boolean).join("/");
      sdPath = `${baseDir}/${cleanName}`;
    }
    return { cleanName, sdPath };
  }

  function encodeSdPathForConsole(sdPath) {
    return String(sdPath || "").replace(/\\/g, "/").replace(/ /g, "\x01");
  }

  function buildAutoBlowFrame(enable = true, power = null) {
    if (!enable) return buildCtrlMultiFrame("M332.1");
    if (power !== null && power !== undefined && power !== "") {
      const pwr = Number(power);
      if (!Number.isInteger(pwr) || pwr < 0 || pwr > 100) {
        throw new Error(`auto_blow_power must be an integer 0..100 (got ${power})`);
      }
      return buildCtrlMultiFrame(`M331.1 S${pwr}`);
    }
    return buildCtrlMultiFrame("M331.1");
  }

  function buildBufferZprobeFrame(xmin = 0, ymin = 0, offsetX = 0, offsetY = 0) {
    // Always include BOTH O and F together to prevent 4th-axis zprobe_abs mode!
    return buildCtrlMultiFrame(
      `buffer M495 X${formatGcodeNum(xmin)}Y${formatGcodeNum(ymin)}O${formatGcodeNum(offsetX)}F${formatGcodeNum(offsetY)}`
    );
  }

  function buildPlayFrame(sdPath) {
    const { sdPath: norm } = normalizeSdGcodePath(sdPath);
    return buildCtrlMultiFrame(`play ${encodeSdPathForConsole(norm)}`);
  }

  function buildJogFrames({ dx = null, dy = null, dz = null, feed = 600 } = {}) {
    const parts = ["G0"];
    for (const [axis, val] of [
      ["X", dx],
      ["Y", dy],
      ["Z", dz],
    ]) {
      if (val !== null && val !== undefined) {
        const f = Number(val);
        if (!Number.isFinite(f) || Math.abs(f) > JOG_MAX_STEP_MM) {
          throw new Error(`Jog step ${axis}=${val} mm exceeds safety limit (±${JOG_MAX_STEP_MM} mm)`);
        }
        if (Math.abs(f) >= 1e-4) {
          parts.push(`${axis}${formatGcodeNum(f)}`);
        }
      }
    }
    if (parts.length === 1) throw new Error("Jog requires a non-zero axis delta");
    if (feed !== null && feed !== undefined) {
      const cf = Math.max(JOG_MIN_FEED, Math.min(JOG_MAX_FEED, Number(feed) || 600));
      parts.push(`F${formatGcodeNum(cf)}`);
    }
    return [
      buildCtrlMultiFrame("G91"),
      buildCtrlMultiFrame(parts.join(" ")),
      buildCtrlMultiFrame("G90"),
    ];
  }

  function buildGotoFrames({ x = null, y = null, z = null, feed = 1000 } = {}) {
    const parts = ["G0"];
    for (const [axis, val] of [
      ["X", x],
      ["Y", y],
      ["Z", z],
    ]) {
      if (val !== null && val !== undefined) {
        const f = Number(val);
        if (!Number.isFinite(f) || Math.abs(f) > 1000) {
          throw new Error(`Goto coordinate ${axis}=${val} mm out of range`);
        }
        parts.push(`${axis}${formatGcodeNum(f)}`);
      }
    }
    if (parts.length === 1) throw new Error("Goto requires at least one coordinate");
    if (feed !== null && feed !== undefined) {
      const cf = Math.max(JOG_MIN_FEED, Math.min(JOG_MAX_FEED, Number(feed) || 1000));
      parts.push(`F${formatGcodeNum(cf)}`);
    }
    return [buildCtrlMultiFrame("G90"), buildCtrlMultiFrame(parts.join(" "))];
  }

  const QUICK_MOVE_TARGETS = {
    clearance: "M496.1",
    work_origin: "M496.2",
    anchor1: "M496.3",
    anchor2: "M496.4",
  };

  const QUICK_MOVE_ALIASES = {
    clearance: "clearance",
    park: "clearance",
    "m496.1": "clearance",
    work_origin: "work_origin",
    "work-origin": "work_origin",
    workorigin: "work_origin",
    origin: "work_origin",
    "m496.2": "work_origin",
    anchor1: "anchor1",
    anchor_1: "anchor1",
    "anchor-1": "anchor1",
    "m496.3": "anchor1",
    anchor2: "anchor2",
    anchor_2: "anchor2",
    "anchor-2": "anchor2",
    "m496.4": "anchor2",
  };

  function normalizeQuickMoveTarget(target) {
    const raw = String(target || "").trim().toLowerCase();
    const canon = QUICK_MOVE_ALIASES[raw];
    if (!canon) {
      throw new Error(`Unsupported quick_move target '${target}'. Expected clearance, work_origin, anchor1, or anchor2`);
    }
    return { target: canon, gcode: QUICK_MOVE_TARGETS[canon] };
  }

  function buildQuickMoveFrame(target) {
    const { gcode } = normalizeQuickMoveTarget(target);
    return buildCtrlMultiFrame(gcode);
  }

  class FrameStreamDecoder {
    constructor() {
      this._buf = [];
      this.crcErrors = 0;
    }

    reset() {
      this._buf = [];
    }

    feed(chunk) {
      if (!chunk || !chunk.length) return [];
      for (let i = 0; i < chunk.length; i++) {
        this._buf.push(chunk[i]);
      }
      const out = [];
      while (true) {
        const n = this._buf.length;
        if (n < 2) break;
        let idx = -1;
        for (let i = 0; i < n - 1; i++) {
          if (this._buf[i] === FRAME_HEADER_0 && this._buf[i + 1] === FRAME_HEADER_1) {
            idx = i;
            break;
          }
        }
        if (idx < 0) {
          if (this._buf[n - 1] === FRAME_HEADER_0) {
            this._buf = [FRAME_HEADER_0];
          } else {
            this._buf = [];
          }
          break;
        }
        if (idx > 0) {
          this._buf.splice(0, idx);
        }
        if (this._buf.length < 4) break;
        const length = (this._buf[2] << 8) | this._buf[3];
        if (length < 3 || length > 32768) {
          this._buf.shift();
          continue;
        }
        const totalSize = 4 + length + 2;
        if (this._buf.length < totalSize) break;
        if (this._buf[totalSize - 2] !== FRAME_TAIL_0 || this._buf[totalSize - 1] !== FRAME_TAIL_1) {
          this._buf.shift();
          continue;
        }
        const crcOff = 4 + length - 2;
        const expectedCrc = (this._buf[crcOff] << 8) | this._buf[crcOff + 1];
        const actualCrc = crc16Xmodem(this._buf, 2, crcOff);
        if (actualCrc !== expectedCrc) {
          this.crcErrors += 1;
          this._buf.shift();
          continue;
        }
        const ptype = this._buf[4];
        const payload = new Uint8Array(this._buf.slice(5, crcOff));
        this._buf.splice(0, totalSize);
        out.push({ ptype, payload });
      }
      return out;
    }
  }

  function hmsToSeconds(hms) {
    const parts = String(hms || "").trim().split(":");
    if (parts.length !== 3) return 0;
    const h = parseInt(parts[0], 10);
    const m = parseInt(parts[1], 10);
    const s = parseInt(parts[2], 10);
    return Number.isFinite(h) && Number.isFinite(m) && Number.isFinite(s) ? h * 3600 + m * 60 + s : 0;
  }

  function parseFloatList(csv) {
    return String(csv || "")
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean)
      .map((s) => {
        const n = Number(s);
        return Number.isFinite(n) ? n : 0;
      });
  }

  function parseStatusPayload(payload) {
    const text = payload instanceof Uint8Array ? textDecoder.decode(payload) : String(payload || "");
    const start = text.indexOf("<");
    const end = text.lastIndexOf(">");
    if (start < 0 || end <= start) return null;
    const inner = text.slice(start + 1, end).trim();
    if (!inner) return null;
    const parts = inner.split("|");
    const rawState = (parts[0] || "Idle").trim() || "Idle";
    const baseState = rawState.split(":")[0].trim() || "Idle";
    const telem = {
      state: baseState,
      raw_state: rawState,
      mpos: [0, 0, 0],
      wpos: [0, 0, 0],
      feed_cur: 0,
      feed_req: 0,
      feed_override_pct: 100,
      rpm: 0,
      target_rpm: 0,
      spindle_override_pct: 100,
      blowing_mode: false,
      active_tool: -1,
      tlo_mm: 0,
      target_tool: null,
      has_p_field: false,
      played_lines: 0,
      file_pct: 0,
      elapsed_sec: 0,
      model_id: null,
    };

    for (let i = 1; i < parts.length; i++) {
      const tok = parts[i];
      const colon = tok.indexOf(":");
      if (colon < 0) continue;
      const key = tok.slice(0, colon).trim();
      const valStr = tok.slice(colon + 1);
      if (key === "Time") {
        const first = valStr.split(",")[0].trim();
        telem.elapsed_sec = first.includes(":") ? Math.max(0, hmsToSeconds(first)) : Math.max(0, Number(first) || 0);
        continue;
      }
      const vals = parseFloatList(valStr);
      if (!vals.length) continue;
      if (key === "MPos") {
        telem.mpos = [vals[0] || 0, vals[1] || 0, vals[2] || 0];
      } else if (key === "WPos") {
        telem.wpos = [vals[0] || 0, vals[1] || 0, vals[2] || 0];
      } else if (key === "F") {
        telem.feed_cur = vals[0] || 0;
        if (vals.length >= 2) telem.feed_req = vals[1] || 0;
        if (vals.length >= 3 && vals[2] > 0) telem.feed_override_pct = vals[2];
      } else if (key === "S") {
        telem.rpm = vals[0] || 0;
        if (vals.length >= 2) telem.target_rpm = vals[1] || 0;
        if (vals.length >= 3 && vals[2] > 0) telem.spindle_override_pct = vals[2];
        if (vals.length >= 7) telem.blowing_mode = Boolean(Math.round(vals[6]));
      } else if (key === "T") {
        telem.active_tool = Math.round(vals[0]);
        if (vals.length >= 2) telem.tlo_mm = vals[1];
        if (vals.length >= 3) {
          const targ = Math.round(vals[2]);
          telem.target_tool = targ >= 0 ? targ : null;
        }
      } else if (key === "P") {
        telem.has_p_field = true;
        telem.played_lines = Math.max(0, Math.round(vals[0]));
        if (vals.length >= 2) telem.file_pct = Math.max(0, Math.min(100, vals[1]));
        if (vals.length >= 3) telem.elapsed_sec = Math.max(0, vals[2]);
      } else if (key === "C") {
        telem.model_id = Math.round(vals[0]);
      }
    }
    return telem;
  }

  function parseMd5sumOutput(rawText) {
    if (!rawText) return null;
    for (const rawLine of String(rawText).split(/\r?\n/)) {
      const line = rawLine.replace(/\x01/g, " ").trim();
      if (!line) continue;
      const low = line.toLowerCase();
      if (low.includes("file not found") || low.includes("error") || low.includes("could not open")) {
        return null;
      }
      const m = low.match(/^([0-9a-f]{32})(?:$|[\s/\\])/);
      if (m && m[1] !== "00000000000000000000000000000000") {
        return m[1];
      }
    }
    return null;
  }

  function parseSdLsOutput(rawText, directory = "/sd/gcodes") {
    const baseDir = "/" + String(directory || "/sd/gcodes").replace(/\x01/g, " ").replace(/\\/g, "/").split("/").filter(Boolean).join("/");
    const entries = [];
    const seen = new Set();
    for (const rawLine of String(rawText || "").split(/\r?\n/)) {
      const line = rawLine.trim();
      if (!line) continue;
      const low = line.replace(/\x01/g, " ").trim().toLowerCase();
      if (
        low === "ok" ||
        low === "begin file list" ||
        low === "end file list" ||
        low.startsWith("load directory finished") ||
        low.startsWith("could not open directory") ||
        low.startsWith("file:") ||
        (line.startsWith("<") && line.endsWith(">"))
      ) {
        continue;
      }
      let rest = line;
      let sizeBytes = 0;
      let ts = "";
      const mTs = rest.match(/^(.+?)\s+(\d{12,14})$/);
      if (mTs) {
        const mSzAfter = mTs[1].trim().match(/^(.+?)\s+(\d+)$/);
        if (mSzAfter) {
          ts = mTs[2];
          sizeBytes = parseInt(mSzAfter[2], 10) || 0;
          rest = mSzAfter[1].trim();
        }
      }
      if (!ts) {
        const mSz = rest.match(/^(.+?)\s+(\d+)$/);
        if (mSz) {
          sizeBytes = parseInt(mSz[2], 10) || 0;
          rest = mSz[1].trim();
        }
      }
      const norm = rest.replace(/\x01/g, " ").replace(/\\/g, "/").trim();
      if (!norm || norm.endsWith("/")) continue;
      const parts = norm.split("/");
      const basename = parts[parts.length - 1];
      if (!basename || basename.startsWith(".")) continue;
      if (!/\.(nc|gcode|ngc|tap|cnc)$/i.test(basename)) continue;
      const sdPath = norm.startsWith("/sd/") ? "/" + parts.filter(Boolean).join("/") : `${baseDir}/${basename}`;
      const key = basename.toLowerCase();
      if (seen.has(key)) continue;
      seen.add(key);
      entries.push({ name: basename, path: sdPath, size_bytes: Math.max(0, sizeBytes), timestamp: ts });
    }
    return entries;
  }

  // --------------------------------------------------------------------------
  // Pure-JS .NC G-Code Timeline Parser & Feed-Override Evaluator
  // --------------------------------------------------------------------------
  function cleanJobTitle(rawTitle, fallbackFilename = "") {
    let c = String(rawTitle || "").trim();
    if (!c && fallbackFilename) {
      const parts = String(fallbackFilename).replace(/\\/g, "/").split("/");
      c = parts[parts.length - 1].trim();
    }
    while (c && /\.(nc|gcode|ngc|tap|cnc)$/i.test(c)) {
      c = c.replace(/\.(nc|gcode|ngc|tap|cnc)$/i, "").trim();
    }
    return c || "Untitled Job";
  }

  function parseNcTimeline(rawContent, filename = "job.nc", source = "upload") {
    const text = rawContent instanceof Uint8Array ? textDecoder.decode(rawContent) : String(rawContent || "");
    const rawBytes = rawContent instanceof Uint8Array ? rawContent : textEncoder.encode(text);
    const lines = text.split(/\r?\n/);
    const totalLines = lines.length;
    const tCum = new Float64Array(totalLines + 1);

    let jobTitle = "";
    let stockDia = 40.0;
    const toolNames = new Map();
    let inThumb = false;
    const thumbChunks = [];

    let x = 0, y = 0, z = 0;
    let absMode = true;
    let unitScale = 1.0; // 1.0 mm, 25.4 in
    let motionMode = 0; // 0=rapid, 1=linear, 2/3=arc
    let feedMmMin = 500.0;
    const rapidMmMin = 2500.0;
    let cumSec = 0.0;
    let currentTool = null;
    let currentOpName = "";

    const rawSegs = [];
    const openSeg = (startLine, opName, toolNum, tcLine, reqChange) => {
      rawSegs.push({
        name: opName || (toolNum !== null ? `Tool T${toolNum} Pass` : "Machining"),
        tool_number: toolNum,
        start_line: startLine,
        end_line: startLine,
        tool_change_line: tcLine,
        start_cum_sec: cumSec,
        end_cum_sec: cumSec,
        requires_tool_change: Boolean(reqChange),
      });
    };

    const wordRe = /([A-Z])([+-]?(?:\d+\.?\d*|\.\d+))/g;

    for (let idx = 0; idx < totalLines; idx++) {
      const lineNo = idx + 1;
      const rawLine = lines[idx];
      const trimmed = rawLine.trim();

      // Embedded PNG thumbnail (; thumbnail begin ... ; thumbnail end)
      if (/^;\s*thumbnail\s+begin\b/i.test(trimmed)) {
        inThumb = true;
        thumbChunks.length = 0;
        tCum[lineNo] = cumSec;
        continue;
      }
      if (inThumb) {
        if (/^;\s*thumbnail\s+end\b/i.test(trimmed)) {
          inThumb = false;
        } else if (trimmed.startsWith(";")) {
          thumbChunks.push(trimmed.slice(1).trim());
        }
        tCum[lineNo] = cumSec;
        continue;
      }

      // Extract comments
      const semiPos = rawLine.indexOf(";");
      const semiComment = semiPos >= 0 ? rawLine.slice(semiPos).trim() : "";
      const codeBeforeSemi = semiPos >= 0 ? rawLine.slice(0, semiPos) : rawLine;
      const parenComments = [];
      const codeOnly = codeBeforeSemi.replace(/\(([^)]*)\)/g, (_, inner) => {
        parenComments.push(inner.trim());
        return " ";
      });

      if (semiComment) {
        const mProg = semiComment.match(/^;\s*(?:Program|Project|Title)\s*:\s*(.+)$/i);
        if (mProg && !jobTitle) jobTitle = mProg[1].trim();
        const mTool = semiComment.match(/^;\s*T(\d+)\s*[-:]\s*(.+)$/i);
        if (mTool) toolNames.set(parseInt(mTool[1], 10), mTool[2].trim());
        const mReq = semiComment.match(/Tool\s+Req\s*:\s*T(\d+)\s*:\s*(.+)$/i);
        if (mReq) toolNames.set(parseInt(mReq[1], 10), mReq[2].trim());
        const mDia = semiComment.match(/(?:Blank|Stock)[^0-9\n]*(?:D|Dia|Diameter)\s*[=:]?\s*([0-9]+(?:\.[0-9]+)?)/i);
        if (mDia) stockDia = Number(mDia[1]) || stockDia;
        const mOp = semiComment.match(/^;\s*Operation\s*:\s*(.+)$/i);
        if (mOp) {
          currentOpName = mOp[1].replace(/^(?:\[\s*T\d+\s*\]\s*)+/i, "").trim();
          if (rawSegs.length > 0 && rawSegs[rawSegs.length - 1].end_cum_sec - rawSegs[rawSegs.length - 1].start_cum_sec > 0.5) {
            openSeg(lineNo, currentOpName, currentTool, null, false);
          } else if (rawSegs.length > 0) {
            rawSegs[rawSegs.length - 1].name = currentOpName;
          }
        }
      }
      for (const pc of parenComments) {
        const mProg = pc.match(/^(?:Program|Project|Title)\s*:\s*(.+)$/i);
        if (mProg && !jobTitle) jobTitle = mProg[1].trim();
        const mTool = pc.match(/^Tool\s*:\s*T(\d+)\s*[-:]\s*(.+)$/i);
        if (mTool) toolNames.set(parseInt(mTool[1], 10), mTool[2].trim());
        const mOp = pc.match(/^Operation\s*:\s*(.+)$/i);
        if (mOp) {
          currentOpName = mOp[1].replace(/^(?:\[\s*T\d+\s*\]\s*)+/i, "").trim();
          if (rawSegs.length > 0 && rawSegs[rawSegs.length - 1].end_cum_sec - rawSegs[rawSegs.length - 1].start_cum_sec > 0.5) {
            openSeg(lineNo, currentOpName, currentTool, null, false);
          }
        }
      }

      const upper = codeOnly.toUpperCase();
      let hasToolChange = false;
      let lineT = null;
      let nx = x, ny = y, nz = z;
      let hasMove = false;
      let dwellSec = 0;

      wordRe.lastIndex = 0;
      let match;
      while ((match = wordRe.exec(upper)) !== null) {
        const letter = match[1];
        const num = Number(match[2]);
        if (!Number.isFinite(num)) continue;
        if (letter === "G") {
          const gi = Math.round(num);
          if (gi === 0 || gi === 1 || gi === 2 || gi === 3) motionMode = gi;
          else if (gi === 20) unitScale = 25.4;
          else if (gi === 21) unitScale = 1.0;
          else if (gi === 90) absMode = true;
          else if (gi === 91) absMode = false;
          else if (gi === 4) dwellSec = 0.25;
        } else if (letter === "M") {
          if (Math.round(num) === 6) hasToolChange = true;
        } else if (letter === "T") {
          lineT = Math.round(num);
        } else if (letter === "F") {
          if (num > 0) feedMmMin = num * unitScale;
        } else if (letter === "X") {
          nx = absMode ? num * unitScale : x + num * unitScale;
          hasMove = true;
        } else if (letter === "Y") {
          ny = absMode ? num * unitScale : y + num * unitScale;
          hasMove = true;
        } else if (letter === "Z") {
          nz = absMode ? num * unitScale : z + num * unitScale;
          hasMove = true;
        } else if (letter === "P" && dwellSec > 0) {
          dwellSec = num > 50 ? num / 1000 : num;
        }
      }

      if (hasToolChange || (lineT !== null && currentTool === null && rawSegs.length === 0)) {
        const nextTool = lineT !== null ? lineT : currentTool;
        const toolChanged = currentTool !== null && nextTool !== null && nextTool !== currentTool;
        currentTool = nextTool;
        const segTitle = currentOpName || (toolNames.get(currentTool) || `Tool T${currentTool ?? "?"}`);
        openSeg(lineNo, segTitle, currentTool, hasToolChange ? lineNo : null, rawSegs.length > 0 && (toolChanged || hasToolChange));
      } else if (hasMove && rawSegs.length === 0) {
        openSeg(lineNo, currentOpName || "Machining", currentTool, null, false);
      }

      if (hasMove) {
        const dist = Math.hypot(nx - x, ny - y, nz - z);
        if (dist > 1e-6) {
          const effFeed = motionMode === 0 ? rapidMmMin : Math.max(10, feedMmMin);
          const dt = (dist / effFeed) * 60.0;
          cumSec += dt;
        }
        x = nx;
        y = ny;
        z = nz;
      }
      if (dwellSec > 0) {
        cumSec += Math.min(30, dwellSec);
      }

      tCum[lineNo] = cumSec;
      if (rawSegs.length > 0) {
        const cur = rawSegs[rawSegs.length - 1];
        cur.end_line = lineNo;
        cur.end_cum_sec = cumSec;
      }
    }

    if (rawSegs.length === 0) {
      rawSegs.push({
        name: cleanJobTitle(jobTitle, filename),
        tool_number: currentTool,
        start_line: 1,
        end_line: Math.max(1, totalLines),
        tool_change_line: null,
        start_cum_sec: 0,
        end_cum_sec: cumSec,
        requires_tool_change: false,
      });
    }

    const segments = rawSegs.map((s, idx) => ({
      index: idx,
      name: s.name,
      tool_number: s.tool_number,
      tool_name: s.tool_number !== null ? toolNames.get(s.tool_number) || `Tool T${s.tool_number}` : "Default Tool",
      start_line: s.start_line,
      end_line: s.end_line,
      tool_change_line: s.tool_change_line,
      base_duration_sec: Math.max(0.5, s.end_cum_sec - s.start_cum_sec),
      start_cum_sec: s.start_cum_sec,
      end_cum_sec: s.end_cum_sec,
      requires_tool_change: idx > 0 && s.requires_tool_change,
    }));

    const thumbB64 = thumbChunks.length ? thumbChunks.join("") : null;
    const distinctTools = new Set(segments.map((s) => s.tool_number).filter((t) => t !== null && t !== undefined));

    return {
      filename,
      title: cleanJobTitle(jobTitle, filename),
      source,
      rawBytes,
      totalLines,
      tCum,
      baseTotalSec: cumSec,
      segments,
      toolNames,
      toolCount: Math.max(distinctTools.size, toolNames.size, 1),
      stockDiameterMm: stockDia,
      thumbnailDataUrl: thumbB64 ? `data:image/png;base64,${thumbB64}` : null,
    };
  }

  function evaluateTimeline(tl, { playedLine = 0, pct = 0, feedOverridePct = 100, state = "Idle", activeTool = -1, targetTool = null } = {}) {
    const scale = 100.0 / Math.max(10.0, Number(feedOverridePct) || 100.0);
    const nLines = tl.totalLines;
    const baseTotal = tl.baseTotalSec;
    const stLow = String(state || "Idle").toLowerCase();

    let effLine = Math.max(0, Math.min(nLines, Math.round(Number(playedLine) || 0)));
    if (effLine <= 0 && pct > 0 && nLines > 0) {
      effLine = Math.round((Math.min(100, Math.max(0, pct)) / 100) * nLines);
    }
    const isIdleUnstarted = effLine <= 0 && pct <= 0 && (stLow === "idle" || stLow === "sleep" || stLow === "disconnected");
    const isCompleted = !isIdleUnstarted && nLines > 0 && (effLine >= nLines || pct >= 99.95) && stLow === "idle";
    const tDoneBase = isCompleted ? baseTotal : isIdleUnstarted ? 0 : tl.tCum[effLine] || 0;
    const remBase = Math.max(0, baseTotal - tDoneBase);

    const segsOut = [];
    let activeSegIdx = 0;
    let nextTc = {
      has_upcoming: false,
      waiting_now: stLow === "tool",
      eta_sec: null,
      base_eta_sec: null,
      at_line: null,
      next_tool_number: targetTool,
      next_tool_name: targetTool !== null ? tl.toolNames.get(targetTool) || `Tool T${targetTool}` : null,
      next_op_name: null,
      remaining_tool_changes: 0,
    };

    let upcomingSwaps = 0;
    let firstUpcoming = null;
    for (let i = 0; i < tl.segments.length; i++) {
      const seg = tl.segments[i];
      let status = "upcoming";
      let segPct = 0;
      let segRemBase = seg.base_duration_sec;

      if (isCompleted || (!isIdleUnstarted && effLine >= seg.end_line)) {
        status = "completed";
        segPct = 100;
        segRemBase = 0;
      } else if (!isIdleUnstarted && effLine >= seg.start_line) {
        status = stLow === "tool" && seg.requires_tool_change && effLine <= seg.start_line + 5 ? "waiting_tool" : "active";
        activeSegIdx = i;
        segRemBase = Math.max(0, seg.end_cum_sec - tDoneBase);
        segPct = seg.base_duration_sec > 0 ? Math.min(100, Math.max(0, ((seg.base_duration_sec - segRemBase) / seg.base_duration_sec) * 100)) : 0;
      } else if (isIdleUnstarted && i === 0) {
        activeSegIdx = 0;
      }

      if (seg.requires_tool_change && (status === "upcoming" || status === "waiting_tool")) {
        upcomingSwaps += 1;
        if (!firstUpcoming) {
          firstUpcoming = seg;
        }
      }

      segsOut.push({
        index: seg.index,
        name: seg.name,
        tool_number: seg.tool_number,
        tool_name: seg.tool_name,
        start_line: seg.start_line,
        end_line: seg.end_line,
        tool_change_line: seg.tool_change_line,
        base_duration_sec: Number(seg.base_duration_sec.toFixed(2)),
        scaled_duration_sec: Number((seg.base_duration_sec * scale).toFixed(2)),
        scaled_remaining_sec: Number((segRemBase * scale).toFixed(2)),
        pct: Number(segPct.toFixed(1)),
        status,
        requires_tool_change: seg.requires_tool_change,
      });
    }

    if (stLow === "tool" && targetTool === 0) {
      nextTc = {
        has_upcoming: true,
        waiting_now: true,
        eta_sec: 0,
        base_eta_sec: 0,
        at_line: effLine > 0 ? effLine : null,
        next_tool_number: 0,
        next_tool_name: tl.toolNames.get(0) || "Wireless Probe",
        next_op_name: "Auto Z-Probe",
        remaining_tool_changes: 1 + upcomingSwaps,
      };
    } else if (firstUpcoming) {
      const baseEta = Math.max(0, firstUpcoming.start_cum_sec - tDoneBase);
      nextTc = {
        has_upcoming: true,
        waiting_now: stLow === "tool",
        eta_sec: Number((baseEta * scale).toFixed(2)),
        base_eta_sec: Number(baseEta.toFixed(2)),
        at_line: firstUpcoming.tool_change_line || firstUpcoming.start_line,
        next_tool_number: firstUpcoming.tool_number,
        next_tool_name: firstUpcoming.tool_name,
        next_op_name: firstUpcoming.name,
        remaining_tool_changes: upcomingSwaps,
      };
    }

    // Collapse segments into tool stages
    const toolsOut = [];
    for (const seg of segsOut) {
      const prev = toolsOut[toolsOut.length - 1];
      if (prev && prev.tool_number === seg.tool_number && !seg.requires_tool_change) {
        prev.base_duration_sec += seg.base_duration_sec;
        prev.scaled_duration_sec += seg.scaled_duration_sec;
        prev.scaled_remaining_sec += seg.scaled_remaining_sec;
        prev.op_names.push(seg.name);
        if (seg.status === "active" || seg.status === "waiting_tool") prev.status = seg.status;
        else if (prev.status === "completed" && seg.status === "upcoming") prev.status = "active";
      } else {
        toolsOut.push({
          tool_number: seg.tool_number ?? 1,
          tool_name: seg.tool_name,
          status: seg.status,
          base_duration_sec: seg.base_duration_sec,
          scaled_duration_sec: seg.scaled_duration_sec,
          scaled_remaining_sec: seg.scaled_remaining_sec,
          op_names: [seg.name],
        });
      }
    }

    const overallPct = baseTotal > 0 ? Math.min(100, Math.max(0, (tDoneBase / baseTotal) * 100)) : pct;
    const curSeg = segsOut[activeSegIdx] || segsOut[0];
    return {
      overall_pct: Number(overallPct.toFixed(2)),
      scaled_total_sec: Number((baseTotal * scale).toFixed(2)),
      scaled_remaining_sec: Number((remBase * scale).toFixed(2)),
      current_segment_index: activeSegIdx,
      current_op_name: curSeg ? curSeg.name : "",
      active_tool_name:
        activeTool === 0
          ? tl.toolNames.get(0) || "Wireless Probe"
          : (activeTool > 0 && tl.toolNames.get(activeTool)) || curSeg?.tool_name || "",
      segments: segsOut,
      tools: toolsOut,
      next_tool_change: nextTc,
    };
  }

  // --------------------------------------------------------------------------
  // Built-in Demo .NC Job (zero server required)
  // --------------------------------------------------------------------------
  function buildDemoNcText() {
    const lines = [
      "; Program: Makera Z1 Demo Medallion",
      "; Stock Dia: 40.0",
      "; T1 - 3.175mm Flat Endmill (Roughing)",
      "; T2 - 0.5mm Tapered Ballnose (3D Relief)",
      "; T3 - 1.5mm Engraving Bit (Rim & Chamfer)",
      "G21",
      "G90",
      "; Operation: Adaptive Roughing",
      "T1 " + "M" + "6",
      "M3 S12000",
      "G0 X0 Y0 Z5",
    ];
    for (let i = 0; i < 65; i++) {
      const ang = i * 0.45;
      const r = 4 + (i % 14);
      lines.push(`G1 X${(Math.cos(ang) * r).toFixed(2)} Y${(Math.sin(ang) * r).toFixed(2)} Z-1.0 F420`);
    }
    lines.push("; Operation: 3D Relief Finishing");
    lines.push("T2 " + "M" + "6");
    lines.push("M3 S14000");
    for (let i = 0; i < 95; i++) {
      const y = -16 + i * 0.34;
      const x = i % 2 === 0 ? 16 : -16;
      lines.push(`G1 X${x.toFixed(2)} Y${y.toFixed(2)} Z-0.4 F360`);
    }
    lines.push("; Operation: Rim Chamfer & Profile");
    lines.push("T3 " + "M" + "6");
    lines.push("M3 S12000");
    for (let i = 0; i < 45; i++) {
      const ang = (i / 45) * Math.PI * 2;
      lines.push(`G1 X${(Math.cos(ang) * 19.5).toFixed(2)} Y${(Math.sin(ang) * 19.5).toFixed(2)} Z-0.8 F300`);
    }
    lines.push("M5");
    lines.push("G0 Z15");
    lines.push("M30");
    return lines.join("\n") + "\n";
  }

  // --------------------------------------------------------------------------
  // Direct USB WebSerial Makera Z1 Client (Desktop Chrome / Edge / Brave)
  // --------------------------------------------------------------------------
  class Z1WebSerialClient {
    constructor(onUpdate) {
      this.onUpdate = typeof onUpdate === "function" ? onUpdate : () => {};
      this.port = null;
      this.reader = null;
      this.writer = null;
      this.connected = false;
      this.portLabel = "";
      this.lastError = null;
      this.lastRxMono = 0;
      this.telem = {
        state: "Idle",
        mpos: [0, 0, 0],
        wpos: [0, 0, 0],
        feed_cur: 0,
        feed_req: 0,
        feed_override_pct: 100,
        rpm: 0,
        target_rpm: 0,
        spindle_override_pct: 100,
        blowing_mode: false,
        active_tool: -1,
        tlo_mm: 0,
        target_tool: null,
        has_p_field: false,
        played_lines: 0,
        file_pct: 0,
        elapsed_sec: 0,
        model_id: 3,
      };
      this.sdFilename = null;
      this.sdPath = null;
      this._decoder = new FrameStreamDecoder();
      this._asciiBuf = "";
      this._pollTimer = null;
      this._rpcBusy = false;
      this._rpcWaiters = [];
      this._rpcQueue = [];
      this._lastManualJogMono = 0;
      this._closing = false;
    }

    static isSupported() {
      return typeof navigator !== "undefined" && Boolean(navigator.serial && typeof navigator.serial.requestPort === "function");
    }

    canManualJog() {
      if (!this.connected) return false;
      const stLow = String(this.telem.state || "").toLowerCase();
      if (this.telem.rpm >= 10) return false;
      if (stLow === "hold" || stLow === "pause") return true;
      const hasJob =
        Boolean(this.sdFilename) ||
        this.telem.has_p_field ||
        this.telem.played_lines > 0 ||
        this.telem.file_pct > 0;
      if (hasJob) return false;
      if (stLow === "idle" || stLow === "check" || stLow === "jog") return true;
      if (stLow === "run") return performance.now() - this._lastManualJogMono <= 10000;
      return false;
    }

    async connect() {
      if (!Z1WebSerialClient.isSupported()) {
        throw new Error("WebSerial requires Desktop Chrome, Edge, or Brave over HTTPS/localhost.");
      }
      await this.disconnect();
      const port = await navigator.serial.requestPort();
      await port.open({ baudRate: 115200 });
      this.port = port;
      this.writer = port.writable.getWriter();
      this.reader = port.readable.getReader();
      this.connected = true;
      this.lastError = null;
      this._closing = false;
      this._decoder.reset();
      this._asciiBuf = "";
      const info = typeof port.getInfo === "function" ? port.getInfo() : {};
      this.portLabel = info.usbVendorId
        ? `USB ${info.usbVendorId.toString(16).padStart(4, "0")}:${(info.usbProductId || 0).toString(16).padStart(4, "0")}`
        : "USB Serial";
      this._startReadLoop();
      this._pollTimer = setInterval(() => {
        if (this.connected && !this._rpcBusy) {
          this._writeBytes(buildFrame(PTYPE_CTRL_SINGLE, new Uint8Array([0x3f]))).catch(() => {});
        }
      }, 1500);
      await this._writeBytes(buildFrame(PTYPE_CTRL_SINGLE, new Uint8Array([0x3f]))).catch(() => {});
      this.onUpdate();
    }

    async disconnect() {
      this._closing = true;
      if (this._pollTimer !== null) {
        clearInterval(this._pollTimer);
        this._pollTimer = null;
      }
      this._pushRpcFrame({ ptype: 0xff, payload: new Uint8Array(0) });
      try {
        if (this.reader) {
          await this.reader.cancel().catch(() => {});
          this.reader.releaseLock();
        }
      } catch (_) {}
      try {
        if (this.writer) {
          this.writer.releaseLock();
        }
      } catch (_) {}
      try {
        if (this.port) {
          await this.port.close().catch(() => {});
        }
      } catch (_) {}
      this.reader = null;
      this.writer = null;
      this.port = null;
      this.connected = false;
      this.onUpdate();
    }

    async _writeBytes(u8) {
      if (!this.connected || !this.writer) {
        throw new Error("Makera Z1 USB port is not connected");
      }
      await this.writer.write(u8);
    }

    _pushRpcFrame(frm) {
      if (this._rpcWaiters.length > 0) {
        const resolve = this._rpcWaiters.shift();
        resolve(frm);
      } else {
        this._rpcQueue.push(frm);
      }
    }

    _nextRpcFrame(timeoutMs) {
      if (this._rpcQueue.length > 0) {
        return Promise.resolve(this._rpcQueue.shift());
      }
      return new Promise((resolve) => {
        let done = false;
        const cb = (frm) => {
          if (done) return;
          done = true;
          clearTimeout(tid);
          resolve(frm);
        };
        const tid = setTimeout(() => {
          if (done) return;
          done = true;
          const idx = this._rpcWaiters.indexOf(cb);
          if (idx >= 0) this._rpcWaiters.splice(idx, 1);
          resolve(null);
        }, Math.max(20, timeoutMs));
        this._rpcWaiters.push(cb);
      });
    }

    async _startReadLoop() {
      try {
        while (this.connected && this.reader) {
          const { value, done } = await this.reader.read();
          if (done) break;
          if (!value || !value.length) continue;
          this.lastRxMono = performance.now();
          const frames = this._decoder.feed(value);
          if (frames.length > 0) {
            for (const frm of frames) {
              if (frm.ptype === PTYPE_STATUS_RES) {
                const parsed = parseStatusPayload(frm.payload);
                if (parsed) {
                  this.telem = parsed;
                  if (!parsed.has_p_field && (parsed.state === "Idle" || parsed.state === "Sleep")) {
                    this.sdFilename = null;
                    this.sdPath = null;
                  }
                  this.onUpdate();
                }
              } else if (frm.ptype === PTYPE_DIAG_RES) {
                const txt = textDecoder.decode(frm.payload);
                const mLight = txt.match(/\|G:\s*([01])/);
                if (mLight) {
                  this.lightOn = mLight[1] === "1";
                  this.onUpdate();
                }
              } else if (this._rpcBusy) {
                this._pushRpcFrame(frm);
              } else if (frm.ptype === PTYPE_NORMAL_INFO) {
                const txt = textDecoder.decode(frm.payload);
                const mOpen = txt.replace(/\x01/g, " ").match(/file\s+opened:\s*(.+?)(?:,|\s)+size:/i);
                if (mOpen) {
                  const p = mOpen[1].trim();
                  this.sdPath = p;
                  const segs = p.replace(/\\/g, "/").split("/");
                  this.sdFilename = segs[segs.length - 1] || p;
                  this.onUpdate();
                }
              }
            }
          } else {
            // Fallback: handle plain ASCII `<Idle|...>` lines if machine is in Smoothie text mode
            const str = textDecoder.decode(value);
            if (str.includes("<") || this._asciiBuf.length > 0) {
              this._asciiBuf += str;
              if (this._asciiBuf.length > 4096) this._asciiBuf = this._asciiBuf.slice(-2048);
              const s = this._asciiBuf.indexOf("<");
              const e = this._asciiBuf.indexOf(">", s + 1);
              if (s >= 0 && e > s) {
                const parsed = parseStatusPayload(this._asciiBuf.slice(s, e + 1));
                this._asciiBuf = this._asciiBuf.slice(e + 1);
                if (parsed) {
                  this.telem = parsed;
                  this.onUpdate();
                }
              }
            }
          }
        }
      } catch (err) {
        if (!this._closing) {
          this.lastError = err?.message || String(err);
        }
      } finally {
        if (!this._closing) {
          await this.disconnect();
        }
      }
    }

    async _withRpc(fn) {
      if (!this.connected) throw new Error("Makera Z1 USB port is not connected");
      if (this._rpcBusy) throw new Error("Another USB transfer or command is already in progress");
      this._rpcBusy = true;
      this._rpcQueue = [];
      this._rpcWaiters = [];
      try {
        return await fn();
      } finally {
        this._rpcBusy = false;
        this._rpcQueue = [];
        this._rpcWaiters = [];
      }
    }

    async sendConsoleCommand(frameBytes, { expectTokens = ["ok"], timeoutMs = 4000, allowTimeout = false } = {}) {
      const toks = expectTokens.map((t) => t.toLowerCase());
      const isErr = (ln) => {
        const low = ln.trim().toLowerCase();
        return (
          low.startsWith("alarm:") ||
          low.startsWith("error:") ||
          low.includes(" alarm:") ||
          low.includes(" error:") ||
          low.includes("currently printing") ||
          low.includes("file not found") ||
          low.includes("could not open") ||
          low.includes("e_states") ||
          low.includes("not homed")
        );
      };
      return this._withRpc(async () => {
        await this._writeBytes(frameBytes);
        const deadline = performance.now() + timeoutMs;
        let lineBuf = "";
        const lines = [];
        while (true) {
          const rem = deadline - performance.now();
          if (rem <= 0) {
            const left = lineBuf.trim();
            if (left) {
              if (isErr(left)) throw new Error(left);
              lines.push(left);
              if (toks.some((t) => left.toLowerCase().includes(t))) return lines;
            }
            if (allowTimeout) return lines;
            throw new Error("Timed out waiting for CNC command reply");
          }
          const frm = await this._nextRpcFrame(Math.min(rem, 300));
          if (!frm) continue;
          if (frm.ptype === 0xff) throw new Error("USB connection closed during command");
          if (frm.ptype === PTYPE_LOAD_ERROR || frm.ptype === PTYPE_FILE_CAN) {
            throw new Error(textDecoder.decode(frm.payload).trim() || "CNC rejected command");
          }
          if (frm.ptype === PTYPE_NORMAL_INFO) {
            lineBuf += textDecoder.decode(frm.payload);
            while (lineBuf.includes("\n")) {
              const nl = lineBuf.indexOf("\n");
              const ln = lineBuf.slice(0, nl).replace(/\r/g, "").trim();
              lineBuf = lineBuf.slice(nl + 1);
              if (!ln) continue;
              if (isErr(ln)) throw new Error(ln);
              lines.push(ln);
              if (toks.some((t) => ln.toLowerCase().includes(t))) return lines;
            }
          }
        }
      });
    }

    async sendRealtimeControl(action) {
      const act = String(action || "").trim().toLowerCase();
      let pkt;
      if (act === "hold" || act === "suspend") pkt = buildCtrlMultiFrame("suspend");
      else if (act === "resume") pkt = buildCtrlMultiFrame("resume");
      else if (act === "abort") pkt = buildCtrlMultiFrame("abort");
      else if (act === "unlock") pkt = buildCtrlMultiFrame("$X");
      else if (act === "confirm_tool_change" || act === "tool_change_confirm") {
        pkt = buildCtrlMultiFrame("M490.2");
      } else {
        throw new Error(`Unsupported control action: ${action}`);
      }
      await this._writeBytes(pkt);
      if (act === "resume" && String(this.telem.state || "").toLowerCase() === "hold") {
        await this._writeBytes(buildFrame(PTYPE_CTRL_SINGLE, new Uint8Array([0x7e]))).catch(() => {});
      }
      await this._writeBytes(buildFrame(PTYPE_CTRL_SINGLE, new Uint8Array([0x3f]))).catch(() => {});
    }

    async setFeedOverride(pct) {
      const c = clampOverridePct(pct);
      await this._writeBytes(buildCtrlMultiFrame(`M220 S${c}`));
      this.telem.feed_override_pct = c;
      this.onUpdate();
      return c;
    }

    async setSpindleOverride(pct) {
      const c = clampOverridePct(pct);
      await this._writeBytes(buildCtrlMultiFrame(`M223 S${c}`));
      this.telem.spindle_override_pct = c;
      this.onUpdate();
      return c;
    }

    async setLight(on) {
      const target = Boolean(on);
      await this._writeBytes(buildCtrlMultiFrame(target ? "M821" : "M822"));
      this.lightOn = target;
      this.onUpdate();
      await this._writeBytes(buildCtrlMultiFrame("diagnose")).catch(() => {});
      return target;
    }

    async sendJog(opts) {
      if (!this.canManualJog()) {
        throw new Error(`Jog blocked while machine is ${this.telem.state} (must be Idle or Hold/Pause)`);
      }
      this._lastManualJogMono = performance.now();
      const frames = buildJogFrames(opts);
      for (const f of frames) {
        await this._writeBytes(f);
        await new Promise((r) => setTimeout(r, 15));
      }
    }

    async sendGoto(opts) {
      if (!this.canManualJog()) {
        throw new Error(`Goto blocked while machine is ${this.telem.state} (must be Idle or Hold/Pause)`);
      }
      this._lastManualJogMono = performance.now();
      const frames = buildGotoFrames(opts);
      for (const f of frames) {
        await this._writeBytes(f);
        await new Promise((r) => setTimeout(r, 15));
      }
    }

    async sendQuickMove(target) {
      if (!this.canManualJog()) {
        throw new Error(`Quick Move blocked while machine is ${this.telem.state} (must be Idle or Hold/Pause)`);
      }
      const info = normalizeQuickMoveTarget(target);
      this._lastManualJogMono = performance.now();
      await this._writeBytes(buildCtrlMultiFrame(info.gcode));
      return info;
    }

    async listSdFiles(directory = "/sd/gcodes") {
      return this._withRpc(async () => {
        await this._writeBytes(buildCtrlMultiFrame(`ls -s ${encodeSdPathForConsole(directory)}`));
        const deadline = performance.now() + 8000;
        let loadText = "";
        let normText = "";
        while (performance.now() < deadline) {
          const frm = await this._nextRpcFrame(400);
          if (!frm) {
            if (normText && !loadText) break;
            continue;
          }
          if (frm.ptype === 0xff) throw new Error("USB closed while listing SD files");
          if (frm.ptype === PTYPE_LOAD_INFO) {
            loadText += textDecoder.decode(frm.payload);
          } else if (frm.ptype === PTYPE_LOAD_FINISH) {
            loadText += textDecoder.decode(frm.payload);
            break;
          } else if (frm.ptype === PTYPE_LOAD_ERROR || frm.ptype === PTYPE_FILE_CAN) {
            throw new Error(textDecoder.decode(frm.payload).trim() || "Could not list SD directory");
          } else if (frm.ptype === PTYPE_NORMAL_INFO) {
            const txt = textDecoder.decode(frm.payload);
            normText += txt;
            if (/load directory finished|end file list/i.test(normText)) break;
          }
        }
        return parseSdLsOutput(loadText + "\n" + normText, directory);
      });
    }

    async getSdFileMd5(sdPath) {
      const { sdPath: norm } = normalizeSdGcodePath(sdPath);
      return this._withRpc(async () => {
        let probeStarted = false;
        let probeClosed = false;
        const closeProbe = async () => {
          if (probeClosed || !probeStarted) return;
          probeClosed = true;
          try {
            await this._writeBytes(buildFrame(PTYPE_FILE_CAN, new Uint8Array(0)));
          } catch (_) {}
          const ackDeadline = performance.now() + 300;
          while (performance.now() < ackDeadline) {
            const ack = await this._nextRpcFrame(80);
            if (!ack || ack.ptype === PTYPE_FILE_CAN || ack.ptype === PTYPE_FILE_END || ack.ptype === 0xff) break;
          }
        };
        try {
          await this._writeBytes(buildFrame(PTYPE_FILE_START, `download ${encodeSdPathForConsole(norm)}\n`));
          probeStarted = true;
          const deadline = performance.now() + 8000;
          let normText = "";
          while (performance.now() < deadline) {
            const frm = await this._nextRpcFrame(250);
            if (!frm) continue;
            if (frm.ptype === 0xff) {
              probeClosed = true;
              throw new Error("USB closed during MD5 check");
            }
            if (frm.ptype === PTYPE_FILE_MD5) {
              const digest = parseMd5sumOutput(textDecoder.decode(frm.payload));
              await closeProbe();
              return digest;
            }
            if (frm.ptype === PTYPE_LOAD_ERROR || frm.ptype === PTYPE_FILE_CAN) {
              probeClosed = true;
              return null;
            }
            if (frm.ptype === PTYPE_NORMAL_INFO) {
              normText += textDecoder.decode(frm.payload);
              if (/file not found|could not open|failed to open/i.test(normText)) {
                probeClosed = true;
                return null;
              }
            }
          }
          await closeProbe();
          return null;
        } finally {
          if (probeStarted && !probeClosed) {
            try {
              await this._writeBytes(buildFrame(PTYPE_FILE_CAN, new Uint8Array(0)));
            } catch (_) {}
          }
        }
      });
    }

    async downloadSdFile(sdPath, onProgress = null) {
      const { sdPath: norm } = normalizeSdGcodePath(sdPath);
      return this._withRpc(async () => {
        let started = false;
        let closed = false;
        try {
          await this._writeBytes(buildFrame(PTYPE_FILE_START, `download ${encodeSdPathForConsole(norm)}\n`));
          started = true;
          let expectedMd5 = null;
          let deadline = performance.now() + 15000;
          while (performance.now() < deadline) {
            const frm = await this._nextRpcFrame(500);
            if (!frm) continue;
            if (frm.ptype === 0xff) throw new Error("USB closed during download");
            if (frm.ptype === PTYPE_FILE_CAN || frm.ptype === PTYPE_LOAD_ERROR) {
              throw new Error(textDecoder.decode(frm.payload).trim() || "CNC rejected download");
            }
            if (frm.ptype === PTYPE_FILE_MD5) {
              expectedMd5 = parseMd5sumOutput(textDecoder.decode(frm.payload));
              break;
            }
          }

          await this._writeBytes(buildFrame(PTYPE_FILE_VIEW, new Uint8Array(0)));
          let blocks = 0;
          deadline = performance.now() + 8000;
          while (performance.now() < deadline) {
            const frm = await this._nextRpcFrame(500);
            if (!frm) continue;
            if (frm.ptype === PTYPE_FILE_VIEW) {
              const viewTxt = textDecoder.decode(frm.payload).trim();
              if (/^\d+,\d+$/.test(viewTxt)) {
                blocks = parseInt(viewTxt.split(",")[0], 10);
              } else if (frm.payload.length >= 4) {
                const dv = new DataView(frm.payload.buffer, frm.payload.byteOffset, frm.payload.byteLength);
                blocks = dv.getUint32(0, false);
              }
              break;
            }
            if (frm.ptype === PTYPE_FILE_CAN) throw new Error("CNC cancelled download");
          }

          const chunks = [];
          let totalBytes = 0;
          for (let seq = 1; seq <= blocks; seq++) {
            const req = new Uint8Array(4);
            new DataView(req.buffer).setUint32(0, seq, false);
            await this._writeBytes(buildFrame(PTYPE_FILE_DATA, req));
            const blkDeadline = performance.now() + 5000;
            let got = false;
            while (performance.now() < blkDeadline) {
              const frm = await this._nextRpcFrame(400);
              if (!frm) continue;
              if (frm.ptype === PTYPE_FILE_DATA && frm.payload.length >= 4) {
                const rxSeq = new DataView(frm.payload.buffer, frm.payload.byteOffset, 4).getUint32(0, false);
                if (rxSeq === seq) {
                  const slice = frm.payload.slice(4);
                  chunks.push(slice);
                  totalBytes += slice.length;
                  got = true;
                  if (onProgress) onProgress(seq, blocks, totalBytes);
                  break;
                }
              } else if (frm.ptype === PTYPE_FILE_CAN) {
                throw new Error("CNC cancelled download");
              }
            }
            if (!got) throw new Error(`Download timed out at block ${seq}/${blocks}`);
          }

          await this._writeBytes(buildFrame(PTYPE_FILE_END, new Uint8Array(0)));
          closed = true;
          await this._nextRpcFrame(800);

          const out = new Uint8Array(totalBytes);
          let off = 0;
          for (const c of chunks) {
            out.set(c, off);
            off += c.length;
          }
          if (expectedMd5 && md5Hex(out) !== expectedMd5) {
            throw new Error("Downloaded file MD5 mismatch");
          }
          return out;
        } catch (err) {
          if (started && !closed) {
            await this._writeBytes(buildFrame(PTYPE_FILE_CAN, new Uint8Array(0))).catch(() => {});
          }
          throw err;
        }
      });
    }

    async uploadSdFile(sdPath, rawData, onProgress = null) {
      const { sdPath: norm } = normalizeSdGcodePath(sdPath);
      const data = rawData instanceof Uint8Array ? rawData : textEncoder.encode(String(rawData || ""));
      const localMd5 = md5Hex(data);
      const md5Bytes = textEncoder.encode(localMd5);
      const blockSize = USB_FILE_BLOCK_BYTES;
      const totalBlocks = data.length > 0 ? Math.ceil(data.length / blockSize) : 0;

      return this._withRpc(async () => {
        let started = false;
        let done = false;
        try {
          await this._writeBytes(buildFrame(PTYPE_FILE_START, `upload ${encodeSdPathForConsole(norm)}\n`));
          started = true;
          let lastCmd = PTYPE_FILE_MD5;
          let lastPayload = md5Bytes;
          await this._writeBytes(buildFrame(PTYPE_FILE_MD5, md5Bytes));

          let stallDeadline = performance.now() + 12000;
          let retries = 0;
          while (true) {
            if (performance.now() >= stallDeadline) {
              throw new Error(`Upload stalled waiting for CNC (${norm})`);
            }
            const frm = await this._nextRpcFrame(500);
            if (!frm) continue;
            if (frm.ptype === 0xff) throw new Error("USB connection closed during upload");
            if (frm.ptype === PTYPE_NORMAL_INFO) {
              const txt = textDecoder.decode(frm.payload).trim();
              if (/alarm:|error:|currently printing|open failed|e_states/i.test(txt)) {
                throw new Error(txt);
              }
              continue;
            }
            if (frm.ptype < PTYPE_FILE_MD5) continue;
            stallDeadline = performance.now() + 12000;

            if (frm.ptype === PTYPE_FILE_CAN) {
              throw new Error(textDecoder.decode(frm.payload).trim() || "CNC cancelled upload");
            }
            if (frm.ptype === PTYPE_FILE_RETRY) {
              retries += 1;
              if (retries > 50) throw new Error("Too many upload retries");
              await this._writeBytes(buildFrame(lastCmd, lastPayload));
            } else if (frm.ptype === PTYPE_FILE_MD5) {
              lastCmd = PTYPE_FILE_MD5;
              lastPayload = md5Bytes;
              await this._writeBytes(buildFrame(PTYPE_FILE_MD5, md5Bytes));
            } else if (frm.ptype === PTYPE_FILE_VIEW) {
              const viewBuf = new Uint8Array(6);
              const dv = new DataView(viewBuf.buffer);
              dv.setUint32(0, totalBlocks, false);
              dv.setUint16(4, blockSize, false);
              lastCmd = PTYPE_FILE_VIEW;
              lastPayload = viewBuf;
              await this._writeBytes(buildFrame(PTYPE_FILE_VIEW, viewBuf));
            } else if (frm.ptype === PTYPE_FILE_DATA && frm.payload.length >= 4) {
              const seq = new DataView(frm.payload.buffer, frm.payload.byteOffset, 4).getUint32(0, false);
              const startOff = (seq - 1) * blockSize;
              const chunk = data.slice(startOff, startOff + blockSize);
              const pkt = new Uint8Array(4 + chunk.length);
              new DataView(pkt.buffer).setUint32(0, seq, false);
              pkt.set(chunk, 4);
              lastCmd = PTYPE_FILE_DATA;
              lastPayload = pkt;
              await this._writeBytes(buildFrame(PTYPE_FILE_DATA, pkt));
              if (onProgress) onProgress(seq, totalBlocks, Math.min(data.length, startOff + chunk.length));
            } else if (frm.ptype === PTYPE_FILE_END) {
              done = true;
              return { ok: true, remote_path: norm, md5: localMd5, bytes: data.length, blocks: totalBlocks };
            }
          }
        } catch (err) {
          if (started && !done) {
            await this._writeBytes(buildFrame(PTYPE_FILE_CAN, new Uint8Array(0))).catch(() => {});
          }
          throw err;
        }
      });
    }

    async startSdJob(sdPath, opts = {}) {
      const { cleanName, sdPath: norm } = normalizeSdGcodePath(sdPath);
      const autoBlow = opts.auto_blow !== false;
      const autoZProbe = opts.auto_z_probe !== false;
      const blowPkt = buildAutoBlowFrame(autoBlow, opts.auto_blow_power ?? null);
      const probePkt = autoZProbe
        ? buildBufferZprobeFrame(
            Number(opts.xmin || 0),
            Number(opts.ymin || 0),
            Number(opts.z_probe_offset_x || 0),
            Number(opts.z_probe_offset_y || 0)
          )
        : null;
      const playPkt = buildPlayFrame(norm);

      await this.sendConsoleCommand(blowPkt, { expectTokens: ["ok"], timeoutMs: 2500, allowTimeout: true });
      if (probePkt) {
        await this.sendConsoleCommand(probePkt, {
          expectTokens: ["command buffered:", "ok"],
          timeoutMs: 5000,
          allowTimeout: false,
        });
      }
      await this.sendConsoleCommand(playPkt, {
        expectTokens: ["file opened:", "playing", "ok"],
        timeoutMs: 3000,
        allowTimeout: true,
      });
      this.sdFilename = cleanName;
      this.sdPath = norm;
      this.telem.blowing_mode = autoBlow;
      this.onUpdate();
    }

    async confirmToolChange() {
      await this.sendConsoleCommand(buildCtrlMultiFrame("M490.2"), {
        expectTokens: ["ok"],
        timeoutMs: 2500,
        allowTimeout: true,
      });
      await this._writeBytes(buildFrame(PTYPE_CTRL_SINGLE, new Uint8Array([0x3f]))).catch(() => {});
    }
  }

  // --------------------------------------------------------------------------
  // Standalone Browser Backend (Offline Demo + Local .NC + USB WebSerial)
  // --------------------------------------------------------------------------
  class StandaloneMonitorBackend {
    constructor(onChange) {
      this.onChange = typeof onChange === "function" ? onChange : () => {};
      this.usb = new Z1WebSerialClient(() => this.onChange());
      this.jobs = new Map();
      this.activeJobName = null;

      // Offline Demo Simulator state
      this.demoActive = false;
      this.demoPaused = false;
      this.demoState = "Idle";
      this.demoSpeedMult = 1.0;
      this.demoFeedOv = 100.0;
      this.demoSpindleOv = 100.0;
      this.demoLightOn = true;
      this.demoBaseSec = 0.0;
      this.demoElapsedSec = 0.0;
      this.demoLine = 0;
      this.demoActiveTool = 1;
      this.demoTargetTool = null;
      this.demoLastTickMs = performance.now();
      this.demoCompletedSwaps = new Set();
      this.demoPendingSwapIdx = null;
    }

    registerGcode(filename, rawContent, source = "upload", select = true) {
      const cleanName = String(filename || "job.nc").replace(/\\/g, "/").split("/").pop() || "job.nc";
      const tl = parseNcTimeline(rawContent, cleanName, source);
      this.jobs.set(cleanName, tl);
      if (select || !this.activeJobName) {
        this.activeJobName = cleanName;
      }
      this.onChange();
      return tl;
    }

    selectJob(filename) {
      if (!this.jobs.has(filename)) return false;
      this.activeJobName = filename;
      this.onChange();
      return true;
    }

    getActiveJob() {
      return this.activeJobName ? this.jobs.get(this.activeJobName) || null : null;
    }

    _advanceDemo() {
      const now = performance.now();
      const dtWall = Math.max(0, Math.min(2.5, (now - this.demoLastTickMs) / 1000));
      this.demoLastTickMs = now;
      if (!this.demoActive || this.demoPaused || this.demoState !== "Run") return;
      const tl = this.getActiveJob();
      if (!tl) return;
      const dtBase = dtWall * this.demoSpeedMult * (this.demoFeedOv / 100.0);
      this.demoElapsedSec += dtWall * this.demoSpeedMult;
      const nextBase = Math.min(tl.baseTotalSec, this.demoBaseSec + dtBase);

      // Pause at first uncompleted tool-change segment boundary
      for (const seg of tl.segments) {
        if (seg.requires_tool_change && !this.demoCompletedSwaps.has(seg.index)) {
          if (this.demoBaseSec < seg.start_cum_sec && nextBase >= seg.start_cum_sec) {
            this.demoBaseSec = seg.start_cum_sec;
            this.demoLine = seg.tool_change_line || seg.start_line;
            this.demoState = "Tool";
            this.demoPaused = true;
            this.demoTargetTool = seg.tool_number;
            this.demoPendingSwapIdx = seg.index;
            return;
          }
        }
      }

      this.demoBaseSec = nextBase;
      // Binary search line number for demoBaseSec
      let lo = 1;
      let hi = tl.totalLines;
      while (lo < hi) {
        const mid = (lo + hi) >> 1;
        if (tl.tCum[mid] < this.demoBaseSec) lo = mid + 1;
        else hi = mid;
      }
      this.demoLine = lo;
      for (const seg of tl.segments) {
        if (this.demoLine >= seg.start_line && this.demoLine <= seg.end_line && seg.tool_number !== null) {
          this.demoActiveTool = seg.tool_number;
        }
      }
      if (this.demoBaseSec >= tl.baseTotalSec) {
        this.demoState = "Idle";
        this.demoPaused = true;
      }
    }

    demoAction(action, payload = {}) {
      const act = String(action || "").trim().toLowerCase();
      this._advanceDemo();
      if (act === "start") {
        if (!this.getActiveJob()) {
          this.registerGcode("z1_demo_medallion.nc", buildDemoNcText(), "demo", true);
        }
        this.demoActive = true;
        this.demoPaused = false;
        this.demoState = "Run";
        this.demoBaseSec = 0;
        this.demoElapsedSec = 0;
        this.demoLine = 1;
        this.demoCompletedSwaps.clear();
        this.demoPendingSwapIdx = null;
        this.demoTargetTool = null;
        this.demoLastTickMs = performance.now();
        const tl = this.getActiveJob();
        this.demoActiveTool = tl?.segments[0]?.tool_number ?? 1;
      } else if (act === "stop") {
        this.demoActive = false;
        this.demoPaused = false;
        this.demoState = "Idle";
      } else if (act === "pause") {
        this.demoPaused = true;
        if (this.demoState === "Run") this.demoState = "Hold";
      } else if (act === "resume") {
        this.demoPaused = false;
        this.demoState = "Run";
        this.demoLastTickMs = performance.now();
      } else if (act === "jump_next_tool") {
        const tl = this.getActiveJob();
        if (tl) {
          const next = tl.segments.find((s) => s.requires_tool_change && !this.demoCompletedSwaps.has(s.index));
          if (next) {
            this.demoBaseSec = next.start_cum_sec;
            this.demoLine = next.tool_change_line || next.start_line;
            this.demoState = "Tool";
            this.demoPaused = true;
            this.demoTargetTool = next.tool_number;
            this.demoPendingSwapIdx = next.index;
          }
        }
      } else if (act === "resume_tool" || act === "confirm_tool_change") {
        if (this.demoPendingSwapIdx !== null) {
          this.demoCompletedSwaps.add(this.demoPendingSwapIdx);
          const tl = this.getActiveJob();
          const seg = tl?.segments[this.demoPendingSwapIdx];
          if (seg?.tool_number !== null && seg?.tool_number !== undefined) {
            this.demoActiveTool = seg.tool_number;
          }
          this.demoPendingSwapIdx = null;
        }
        this.demoTargetTool = null;
        this.demoPaused = false;
        this.demoState = "Run";
        this.demoLastTickMs = performance.now();
      } else if (act === "set_override") {
        const v = Number(payload.override_pct ?? payload.feed_override_pct ?? payload.value ?? 100);
        this.demoFeedOv = clampOverridePct(v);
      } else if (act === "set_spindle_override") {
        const v = Number(payload.spindle_override_pct ?? payload.value ?? 100);
        this.demoSpindleOv = clampOverridePct(v);
      } else if (act === "set_speed") {
        this.demoSpeedMult = Math.max(0.1, Math.min(200, Number(payload.speed_mult ?? payload.speed ?? 1)));
      } else if (act === "seek_pct") {
        const tl = this.getActiveJob();
        if (tl) {
          const pct = Math.max(0, Math.min(100, Number(payload.pct ?? payload.seek_pct ?? 0)));
          this.demoBaseSec = (pct / 100) * tl.baseTotalSec;
          this.demoLine = Math.max(1, Math.round((pct / 100) * tl.totalLines));
          this.demoCompletedSwaps.clear();
          for (const seg of tl.segments) {
            if (seg.requires_tool_change && seg.start_cum_sec < this.demoBaseSec) {
              this.demoCompletedSwaps.add(seg.index);
            }
          }
        }
      }
      this.onChange();
    }

    async machineAction(payload) {
      const act = String(payload?.action || "").trim().toLowerCase();
      if (this.demoActive) {
        if (act === "hold" || act === "suspend") this.demoAction("pause");
        else if (act === "resume") this.demoAction(this.demoState === "Tool" ? "resume_tool" : "resume");
        else if (act === "abort") this.demoAction("stop");
        else if (act === "unlock") {
          this.demoState = "Idle";
          this.demoPaused = true;
        } else if (act === "confirm_tool_change" || act === "tool_change_confirm") {
          if (this.demoState !== "Tool") throw new Error(`Not waiting for a tool change (state: ${this.demoState})`);
          this.demoAction("resume_tool");
        } else if (act === "light_on") {
          this.demoLightOn = true;
          this.onChange();
          return { ok: true, action: act, light_on: true };
        } else if (act === "light_off") {
          this.demoLightOn = false;
          this.onChange();
          return { ok: true, action: act, light_on: false };
        } else if (act === "light_toggle") {
          this.demoLightOn = !this.demoLightOn;
          this.onChange();
          return { ok: true, action: act, light_on: this.demoLightOn };
        } else if (act === "feed_up") this.demoFeedOv = clampOverridePct(this.demoFeedOv + 10);
        else if (act === "feed_down") this.demoFeedOv = clampOverridePct(this.demoFeedOv - 10);
        else if (act === "feed_reset") this.demoFeedOv = 100;
        else if (act === "spindle_up" || act === "speed_up") this.demoSpindleOv = clampOverridePct(this.demoSpindleOv + 10);
        else if (act === "spindle_down" || act === "speed_down") this.demoSpindleOv = clampOverridePct(this.demoSpindleOv - 10);
        else if (act === "spindle_reset" || act === "speed_reset") this.demoSpindleOv = 100;
        else if (act === "jog" || act === "goto" || act === "quick_move") {
          if (this.demoState !== "Idle" && !this.demoPaused) {
            throw new Error("Jog / Goto / Quick Move is only allowed while CNC is Idle or Paused");
          }
          if (act === "jog") buildJogFrames(payload);
          else if (act === "goto") buildGotoFrames(payload);
          else {
            const info = normalizeQuickMoveTarget(payload?.target);
            buildQuickMoveFrame(info.target);
            this.onChange();
            return { ok: true, action: "quick_move", target: info.target, gcode: info.gcode };
          }
        } else {
          throw new Error(`Unsupported action: ${act}`);
        }
        this.onChange();
        return { ok: true, action: act };
      }

      if (!this.usb.connected) {
        throw new Error("Connect a Makera Z1 via USB (WebSerial), connect to a Local Server, or start the Offline Demo first.");
      }
      if (act === "hold" || act === "suspend" || act === "resume" || act === "abort" || act === "unlock") {
        await this.usb.sendRealtimeControl(act);
      } else if (act === "confirm_tool_change" || act === "tool_change_confirm") {
        if (String(this.usb.telem.state || "").toLowerCase() !== "tool") {
          throw new Error(`Machine is not waiting for a tool change (state: ${this.usb.telem.state})`);
        }
        await this.usb.confirmToolChange();
      } else if (act === "light_on" || act === "light_off" || act === "light_toggle") {
        const cur = typeof this.usb.lightOn === "boolean" ? this.usb.lightOn : true;
        const target = act === "light_on" ? true : act === "light_off" ? false : !cur;
        await this.usb.setLight(target);
        return { ok: true, action: act, light_on: target };
      } else if (act === "feed_up") {
        await this.usb.setFeedOverride(this.usb.telem.feed_override_pct + 10);
      } else if (act === "feed_down") {
        await this.usb.setFeedOverride(this.usb.telem.feed_override_pct - 10);
      } else if (act === "feed_reset") {
        await this.usb.setFeedOverride(100);
      } else if (act === "spindle_up" || act === "speed_up") {
        await this.usb.setSpindleOverride(this.usb.telem.spindle_override_pct + 10);
      } else if (act === "spindle_down" || act === "speed_down") {
        await this.usb.setSpindleOverride(this.usb.telem.spindle_override_pct - 10);
      } else if (act === "spindle_reset" || act === "speed_reset") {
        await this.usb.setSpindleOverride(100);
      } else if (act === "jog") {
        await this.usb.sendJog(payload);
      } else if (act === "goto") {
        await this.usb.sendGoto(payload);
      } else if (act === "quick_move") {
        const info = await this.usb.sendQuickMove(payload?.target);
        return { ok: true, action: "quick_move", target: info.target, gcode: info.gcode };
      } else {
        throw new Error(`Unsupported action: ${act}`);
      }
      return { ok: true, action: act };
    }

    async submitJobViaUsb(opts, onProgress = null) {
      if (!this.usb.connected) {
        throw new Error("Makera Z1 USB is not connected");
      }
      const curState = String(this.usb.telem.state || "Unknown");
      if (curState.toLowerCase() !== "idle") {
        throw new Error(`Makera Z1 must be Idle to upload/start a job (current state: ${curState})`);
      }
      const { cleanName, sdPath } = normalizeSdGcodePath(opts.filename || "job.nc");
      const rawBytes =
        opts.rawBytes instanceof Uint8Array
          ? opts.rawBytes
          : textEncoder.encode(String(opts.content || ""));
      if (!rawBytes.length) throw new Error("Selected .nc file is empty");

      const localMd5 = md5Hex(rawBytes);
      const remoteMd5 = await this.usb.getSdFileMd5(sdPath);
      let uploaded = false;
      if (remoteMd5 !== localMd5) {
        await this.usb.uploadSdFile(sdPath, rawBytes, onProgress);
        uploaded = true;
      }

      this.registerGcode(cleanName, rawBytes, "usb_upload", true);
      let started = false;
      if (opts.start !== false) {
        await this.usb.startSdJob(sdPath, opts);
        started = true;
      }
      return { ok: true, remote_path: sdPath, uploaded, started };
    }

    getStatus() {
      this._advanceDemo();
      const tl = this.getActiveJob();
      const regJobs = Array.from(this.jobs.values()).map((j) => ({
        filename: j.filename,
        title: j.title,
        source: j.source,
        total_lines: j.totalLines,
        base_total_sec: Number(j.baseTotalSec.toFixed(1)),
      }));

      let conn;
      let mach;
      let jogOk = false;

      if (this.demoActive) {
        const isRun = this.demoState === "Run" && !this.demoPaused;
        const ang = this.demoBaseSec * 0.9;
        const r = 12 * (0.3 + 0.7 * ((this.demoBaseSec % 30) / 30));
        const pct = tl && tl.baseTotalSec > 0 ? (this.demoBaseSec / tl.baseTotalSec) * 100 : 0;
        conn = {
          mode: "demo",
          host: "browser-demo",
          port: 0,
          connected: true,
          last_seen_ms: 0,
          error: null,
          sd_transfer_backoff: false,
          poll_interval_sec: 1.0,
          background_mode: false,
        };
        mach = {
          state: this.demoState,
          active_tool: this.demoActiveTool,
          target_tool: this.demoTargetTool,
          tlo_mm: -24.15,
          rpm: isRun ? Math.round(12000 * (this.demoSpindleOv / 100)) : 0,
          target_rpm: isRun ? 12000 : 0,
          feed_cur: isRun ? Math.round(380 * (this.demoFeedOv / 100)) : 0,
          feed_req: isRun ? 380 : 0,
          feed_override_pct: this.demoFeedOv,
          spindle_override_pct: this.demoSpindleOv,
          wpos: isRun ? [Number((r * Math.cos(ang)).toFixed(3)), Number((r * Math.sin(ang)).toFixed(3)), -0.35] : [0, 0, this.demoState === "Tool" ? 15 : 5],
          mpos: [100, -80, -30],
          played_lines: this.demoLine,
          file_pct: Number(pct.toFixed(2)),
          elapsed_sec: Number(this.demoElapsedSec.toFixed(1)),
          sd_filename: tl ? tl.filename : null,
          est_sec_reported: tl ? tl.baseTotalSec : null,
          model_id: 3,
          blowing_mode: isRun,
          light_on: Boolean(this.demoLightOn),
        };
        jogOk = this.demoState === "Idle" || this.demoState === "Hold" || this.demoState === "Pause" || this.demoPaused;
      } else if (this.usb.connected) {
        const lt = this.usb.telem;
        conn = {
          mode: "live",
          host: this.usb.portLabel || "USB WebSerial",
          port: 0,
          connected: true,
          last_seen_ms: this.usb.lastRxMono ? Math.round(performance.now() - this.usb.lastRxMono) : 0,
          error: this.usb.lastError,
          sd_transfer_backoff: false,
          poll_interval_sec: 1.5,
          background_mode: false,
        };
        mach = {
          state: lt.state,
          active_tool: lt.active_tool,
          target_tool: lt.target_tool,
          tlo_mm: lt.tlo_mm,
          rpm: lt.rpm,
          target_rpm: lt.target_rpm,
          feed_cur: lt.feed_cur,
          feed_req: lt.feed_req,
          feed_override_pct: lt.feed_override_pct,
          spindle_override_pct: lt.spindle_override_pct,
          wpos: [...lt.wpos],
          mpos: [...lt.mpos],
          played_lines: lt.played_lines,
          file_pct: lt.file_pct,
          elapsed_sec: lt.elapsed_sec,
          sd_filename: this.usb.sdFilename,
          est_sec_reported: null,
          model_id: lt.model_id,
          blowing_mode: lt.blowing_mode,
          light_on: typeof this.usb.lightOn === "boolean" ? this.usb.lightOn : null,
        };
        jogOk = this.usb.canManualJog();
      } else {
        conn = {
          mode: "disconnected",
          host: "",
          port: 0,
          connected: false,
          last_seen_ms: null,
          error: this.usb.lastError,
          sd_transfer_backoff: false,
          poll_interval_sec: 3.0,
          background_mode: false,
        };
        mach = {
          state: "Idle",
          active_tool: -1,
          target_tool: null,
          tlo_mm: 0,
          rpm: 0,
          target_rpm: 0,
          feed_cur: 0,
          feed_req: 0,
          feed_override_pct: 100,
          spindle_override_pct: 100,
          wpos: [0, 0, 0],
          mpos: [0, 0, 0],
          played_lines: 0,
          file_pct: 0,
          elapsed_sec: 0,
          sd_filename: null,
          est_sec_reported: null,
          model_id: null,
          blowing_mode: false,
          light_on: null,
        };
      }

      let evalRes = null;
      if (tl) {
        evalRes = evaluateTimeline(tl, {
          playedLine: mach.played_lines,
          pct: mach.file_pct,
          feedOverridePct: mach.feed_override_pct,
          state: mach.state,
          activeTool: mach.active_tool,
          targetTool: mach.target_tool,
        });
      }

      const job = tl
        ? {
            loaded: true,
            filename: tl.filename,
            title: tl.title,
            source: tl.source,
            total_lines: tl.totalLines,
            tool_count: tl.toolCount,
            active_tool_name: evalRes.active_tool_name,
            stock_diameter_mm: tl.stockDiameterMm,
            base_total_sec: Number(tl.baseTotalSec.toFixed(1)),
            scaled_total_sec: evalRes.scaled_total_sec,
            scaled_remaining_sec: evalRes.scaled_remaining_sec,
            overall_pct: evalRes.overall_pct,
            current_segment_index: evalRes.current_segment_index,
            current_op_name: evalRes.current_op_name,
            has_thumbnail: Boolean(tl.thumbnailDataUrl),
            thumbnail_data_url: tl.thumbnailDataUrl,
          }
        : {
            loaded: false,
            filename: null,
            title: "",
            source: null,
            total_lines: 0,
            tool_count: 0,
            active_tool_name: "",
            stock_diameter_mm: 40.0,
            base_total_sec: 0,
            scaled_total_sec: 0,
            scaled_remaining_sec: 0,
            overall_pct: 0,
            current_segment_index: 0,
            current_op_name: "",
            has_thumbnail: false,
            thumbnail_data_url: null,
          };

      return {
        connection: conn,
        discovered: [],
        machine: mach,
        job,
        registered_jobs: regJobs,
        available_jobs: regJobs,
        demo: {
          active: this.demoActive,
          paused: this.demoPaused,
          speed_mult: this.demoSpeedMult,
          feed_override_pct: this.demoFeedOv,
          spindle_override_pct: this.demoSpindleOv,
        },
        next_tool_change: evalRes
          ? evalRes.next_tool_change
          : {
              has_upcoming: false,
              waiting_now: String(mach.state || "").toLowerCase() === "tool",
              eta_sec: null,
              base_eta_sec: null,
              at_line: null,
              next_tool_number: mach.target_tool,
              next_tool_name: null,
              next_op_name: null,
              remaining_tool_changes: 0,
            },
        segments: evalRes ? evalRes.segments : [],
        tools: evalRes ? evalRes.tools : [],
        lan_urls: {},
        companion: {},
        sd_transfer: { active: false },
        jog_ok: jogOk,
      };
    }
  }

  rootScope.Z1Standalone = {
    PTYPE_STATUS_RES,
    PTYPE_CTRL_SINGLE,
    PTYPE_CTRL_MULTI,
    PTYPE_FILE_START,
    PTYPE_FILE_MD5,
    PTYPE_FILE_VIEW,
    PTYPE_FILE_DATA,
    PTYPE_FILE_END,
    PTYPE_FILE_CAN,
    PTYPE_FILE_RETRY,
    crc16Xmodem,
    md5Hex,
    buildFrame,
    buildCtrlMultiFrame,
    buildAutoBlowFrame,
    buildBufferZprobeFrame,
    buildPlayFrame,
    buildJogFrames,
    buildGotoFrames,
    normalizeSdGcodePath,
    encodeSdPathForConsole,
    parseStatusPayload,
    parseMd5sumOutput,
    parseSdLsOutput,
    parseNcTimeline,
    evaluateTimeline,
    FrameStreamDecoder,
    Z1WebSerialClient,
    StandaloneMonitorBackend,
  };
})(typeof globalThis !== "undefined" ? globalThis : window);
