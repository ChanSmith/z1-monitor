// ============================================================================
// Makera Z1 CNC Monitor — CrossPoint Reader Hybrid WebUI & Job Plugin
// Configures `config.json`, activates Custom Sleep Screen + disables Quick
// Resume on Timeout, and syncs/previews sleep snapshot .
// ============================================================================

(function () {
  if (typeof CrossPoint === "undefined" || typeof CrossPoint.registerPlugin !== "function") {
    return;
  }

  const SLEEP_SCREEN_NAMES = [
    "Dark",
    "Light",
    "Custom",
    "Cover",
    "Cover + Custom",
    "None",
    "Quick Resume",
    "Transparent",
    "Cover + Transparent",
  ];

  function toBase64Utf8(str) {
    const bytes = new TextEncoder().encode(str);
    let bin = "";
    for (let i = 0; i < bytes.length; i++) {
      bin += String.fromCharCode(bytes[i]);
    }
    return btoa(bin);
  }

  function sanitizeConfig(raw) {
    const src = raw && typeof raw === "object" ? raw : {};
    const host = String(src.host || "192.168.1.100").trim() || "192.168.1.100";
    const parsedPort = parseInt(String(src.port ?? 8421), 10);
    const port = Number.isFinite(parsedPort) && parsedPort > 0 && parsedPort <= 65535 ? parsedPort : 8421;
    const orientRaw = String(src.orient || "landscape").trim().toLowerCase();
    const orient = ["landscape", "landscape_ccw", "portrait"].includes(orientRaw) ? orientRaw : "landscape";
    const fmtRaw = String(src.fmt || "12h").trim().toLowerCase();
    const fmt = fmtRaw === "24h" ? "24h" : "12h";
    // Store strictly strings and integers (CrossPoint PluginHttp ignores booleans/floats)
    return { host, port, orient, fmt };
  }

  function normalizeBatteryPct(val) {
    if (val === null || val === undefined || val === "") {
      return null;
    }
    const parsed = Math.round(Number(val));
    if (!Number.isFinite(parsed) || parsed < 0 || parsed > 100) {
      return null;
    }
    return parsed;
  }

  async function probeDeviceBatteryPct(explicitBat) {
    const direct = normalizeBatteryPct(explicitBat);
    if (direct !== null) {
      return direct;
    }
    try {
      const res = await fetch("/api/status", { cache: "no-store" });
      if (res.ok) {
        const data = await res.json();
        if (data && typeof data === "object") {
          const candidate =
            data.batteryPercentage ?? data.battery ?? data.batteryPercent ?? data.battery_pct;
          return normalizeBatteryPct(candidate);
        }
      }
    } catch (_) {
      // Stock CrossPoint /api/status omits battery; ignore cleanly
    }
    return null;
  }

  function buildBmpUrl(cfg, batPct) {
    let url =
      "http://" +
      cfg.host +
      ":" +
      cfg.port +
      "/api/monitor/sleep.bmp?orient=" +
      encodeURIComponent(cfg.orient) +
      "&fmt=" +
      encodeURIComponent(cfg.fmt) +
      "&ts=" +
      Math.floor(Date.now() / 1000);
    const bat = normalizeBatteryPct(batPct);
    if (bat !== null) {
      url += "&bat=" + encodeURIComponent(String(bat));
    }
    return url;
  }

  function buildPngPreviewUrl(cfg, batPct) {
    const previewOrient = cfg.orient === "portrait" ? "portrait" : "preview_landscape";
    let url =
      "http://" +
      cfg.host +
      ":" +
      cfg.port +
      "/api/monitor/sleep.png?orient=" +
      encodeURIComponent(previewOrient) +
      "&fmt=" +
      encodeURIComponent(cfg.fmt) +
      "&_t=" +
      Date.now();
    const bat = normalizeBatteryPct(batPct);
    if (bat !== null) {
      url += "&bat=" + encodeURIComponent(String(bat));
    }
    return url;
  }

  async function loadPluginConfig(api) {
    try {
      const target = typeof api.pluginFile === "function" ? api.pluginFile("config.json") : api.dir + "/config.json";
      if (target && typeof target.then === "function") {
        const resolved = await target;
        if (typeof resolved === "string") {
          return sanitizeConfig(JSON.parse(resolved));
        }
        if (resolved && typeof resolved.json === "function") {
          return sanitizeConfig(await resolved.json());
        }
        return sanitizeConfig(resolved);
      }
      if (typeof target === "string") {
        const res = await fetch(target, { cache: "no-store" });
        if (res.ok) {
          return sanitizeConfig(await res.json());
        }
      }
    } catch (_) {
      // Fall back to default config if missing or unreadable
    }
    return sanitizeConfig({});
  }

  async function savePluginConfig(api, cfg) {
    const clean = sanitizeConfig(cfg);
    const jsonText = JSON.stringify(clean, null, 2) + "\n";
    const destPath = String(api.dir || "/.crosspoint/plugins/z1-monitor").replace(/\/+$/, "") + "/config.json";
    await api.writeFile(destPath, toBase64Utf8(jsonText));
    return clean;
  }

  CrossPoint.registerPlugin((container, api) => {
    let currentCfg = sanitizeConfig({});

    if (typeof api.registerAction === "function") {
      api.registerAction("sync-sleep", async (args) => {
        const baseCfg = await loadPluginConfig(api);
        const merged = sanitizeConfig(Object.assign({}, baseCfg, args || {}));
        const batPct = await probeDeviceBatteryPct(args && (args.bat ?? args.battery));
        const bmpUrl = buildBmpUrl(merged, batPct);
        await api.fetchToSd(bmpUrl, "/sleep.bmp");
        return { ok: true, dest: "/sleep.bmp", url: bmpUrl };
      });
    }

    container.innerHTML = `
      <div style="font-family: system-ui, sans-serif; max-width: 640px; padding: 12px; line-height: 1.45;">
        <h3 style="margin: 0 0 6px 0;">Makera Z1 CNC Sleep &amp; Catalog Monitor</h3>
        <p style="margin: 0 0 12px 0; font-size: 13px; opacity: 0.85;">
          Automatically downloads a crisp 1-bit <code>/sleep.bmp</code> snapshot on every
          <code>sleep.enter</code> transition showing Captured Time and Wall-Clock Tool-Change / Completion Time.
        </p>

        <div id="z1DeviceSleepStatus"
             style="display: none; font-size: 12px; padding: 8px 10px; margin-bottom: 10px; border-radius: 4px; border: 1px solid #cbd5e1; background: #f8fafc;">
        </div>

        <div style="display: grid; grid-template-columns: 1fr 120px; gap: 8px; margin-bottom: 8px;">
          <label style="font-size: 12px;">
            Z1 Monitor Server IPv4 (no <code>.local</code> mDNS)
            <input id="z1Host" type="text" placeholder="192.168.1.100"
                   style="width: 100%; box-sizing: border-box; padding: 6px; margin-top: 3px;" />
          </label>
          <label style="font-size: 12px;">
            Port
            <input id="z1Port" type="number" min="1" max="65535" value="8421"
                   style="width: 100%; box-sizing: border-box; padding: 6px; margin-top: 3px;" />
          </label>
        </div>

        <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin-bottom: 12px;">
          <label style="font-size: 12px;">
            Sleep Orientation
            <select id="z1Orient" style="width: 100%; padding: 6px; margin-top: 3px;">
              <option value="landscape">Landscape (90° CW — default)</option>
              <option value="landscape_ccw">Landscape Flipped (90° CCW)</option>
              <option value="portrait">Portrait Upright (480×800)</option>
            </select>
          </label>
          <label style="font-size: 12px;">
            Wall-Clock Format
            <select id="z1Fmt" style="width: 100%; padding: 6px; margin-top: 3px;">
              <option value="12h">12-Hour (11:14 PM)</option>
              <option value="24h">24-Hour (23:14)</option>
            </select>
          </label>
        </div>

        <div style="display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 10px;">
          <button id="z1BtnSave" type="button" style="padding: 7px 12px; cursor: pointer;">
            Save Config
          </button>
          <button id="z1BtnActivate" type="button" style="padding: 7px 12px; cursor: pointer;">
            Activate Custom Sleep Screen
          </button>
          <button id="z1BtnSync" type="button" style="padding: 7px 12px; cursor: pointer; font-weight: 600;">
            Sync Sleep Screen Now
          </button>
        </div>

        <div id="z1StatusMsg" style="font-size: 12px; min-height: 18px; margin-bottom: 10px;"></div>

        <div style="border: 1px solid #ccc; padding: 8px; background: #fafafa; text-align: center;">
          <div style="font-size: 11px; margin-bottom: 6px; opacity: 0.75;">Live Sleep Snapshot Preview</div>
          <img id="z1SleepPreview" alt="Makera Z1 Sleep Snapshot Preview"
               style="max-width: 100%; height: auto; border: 1px solid #222; display: none;" />
        </div>
      </div>
    `;

    const elDeviceSleepStatus = container.querySelector("#z1DeviceSleepStatus");
    const elHost = container.querySelector("#z1Host");
    const elPort = container.querySelector("#z1Port");
    const elOrient = container.querySelector("#z1Orient");
    const elFmt = container.querySelector("#z1Fmt");
    const elStatus = container.querySelector("#z1StatusMsg");
    const elPreview = container.querySelector("#z1SleepPreview");
    const btnSave = container.querySelector("#z1BtnSave");
    const btnActivate = container.querySelector("#z1BtnActivate");
    const btnSync = container.querySelector("#z1BtnSync");

    function setStatus(msg, isError) {
      elStatus.textContent = msg;
      elStatus.style.color = isError ? "#b91c1c" : "#15803d";
    }

    async function checkDeviceSleepSettings() {
      try {
        const res = await fetch("/api/settings?keys=sleepScreen,quickResumeSleepScreen", { cache: "no-store" });
        if (!res.ok) {
          return;
        }
        const items = await res.json();
        if (!Array.isArray(items)) {
          return;
        }
        let sleepScreenVal = null;
        let sleepScreenLabel = null;
        let quickResumeTimeoutVal = null;
        for (const item of items) {
          if (!item || typeof item !== "object") continue;
          if (item.key === "sleepScreen") {
            sleepScreenVal = Number(item.value);
            if (Array.isArray(item.options) && item.options[sleepScreenVal]) {
              sleepScreenLabel = String(item.options[sleepScreenVal]);
            } else {
              sleepScreenLabel = SLEEP_SCREEN_NAMES[sleepScreenVal] || String(sleepScreenVal);
            }
          } else if (item.key === "quickResumeSleepScreen") {
            quickResumeTimeoutVal = Number(item.value);
          }
        }
        if (sleepScreenVal === null && quickResumeTimeoutVal === null) {
          return;
        }

        elDeviceSleepStatus.style.display = "block";
        if (sleepScreenVal === 2 && quickResumeTimeoutVal === 0) {
          elDeviceSleepStatus.style.borderColor = "#86efac";
          elDeviceSleepStatus.style.background = "#f0fdf4";
          elDeviceSleepStatus.style.color = "#14532d";
          elDeviceSleepStatus.textContent =
            "Device Ready: Sleep Screen = Custom (/sleep.bmp) · Quick Resume on Timeout = Off (both Power button and auto-sleep timeout will render /sleep.bmp).";
        } else if (quickResumeTimeoutVal === 1) {
          elDeviceSleepStatus.style.borderColor = "#fca5a5";
          elDeviceSleepStatus.style.background = "#fef2f2";
          elDeviceSleepStatus.style.color = "#991b1b";
          elDeviceSleepStatus.textContent =
            'Action Needed: "Quick Resume on Timeout" is ON (Sleep Screen = ' +
            (sleepScreenLabel || "Custom") +
            '). Auto-sleep timeout will only draw a moon icon in the bottom corner instead of /sleep.bmp! Click "Activate Custom Sleep Screen" below (or set Settings -> Display -> Quick Resume on Timeout -> Off).';
        } else {
          elDeviceSleepStatus.style.borderColor = "#fcd34d";
          elDeviceSleepStatus.style.background = "#fffbeb";
          elDeviceSleepStatus.style.color = "#92400e";
          elDeviceSleepStatus.textContent =
            'Sleep Screen is currently "' +
            (sleepScreenLabel || String(sleepScreenVal)) +
            '". Click "Activate Custom Sleep Screen" below so CrossPoint always displays /sleep.bmp.';
        }
      } catch (_) {
        // Ignore if /api/settings is unavailable
      }
    }

    function readFormCfg() {
      return sanitizeConfig({
        host: elHost.value,
        port: elPort.value,
        orient: elOrient.value,
        fmt: elFmt.value,
      });
    }

    function populateForm(cfg) {
      elHost.value = cfg.host;
      elPort.value = String(cfg.port);
      elOrient.value = cfg.orient;
      elFmt.value = cfg.fmt;
    }

    async function refreshPreviewImage(cfg, batPct) {
      const pngUrl = buildPngPreviewUrl(cfg, batPct);
      elPreview.style.display = "inline-block";
      elPreview.onerror = async () => {
        elPreview.onerror = null;
        if (typeof api.relay === "function") {
          try {
            const relayed = await api.relay("GET", pngUrl, {}, null);
            if (relayed && relayed.bodyBase64) {
              elPreview.src = "data:image/png;base64," + relayed.bodyBase64;
            }
          } catch (_) {
            // Keep direct URL if relay is unavailable
          }
        }
      };
      elPreview.src = pngUrl;
    }

    btnSave.addEventListener("click", async () => {
      const cfg = readFormCfg();
      if (cfg.host.toLowerCase().endsWith(".local")) {
        setStatus("Warning: Use an IPv4 address (e.g. 192.168.1.42) instead of .local for sleep Wi-Fi sync.", true);
      }
      try {
        currentCfg = await savePluginConfig(api, cfg);
        populateForm(currentCfg);
        if (!cfg.host.toLowerCase().endsWith(".local")) {
          setStatus("Saved config.json (" + currentCfg.host + ":" + currentCfg.port + ").", false);
        }
        const batPct = await probeDeviceBatteryPct();
        await refreshPreviewImage(currentCfg, batPct);
      } catch (err) {
        setStatus("Failed to save config.json: " + (err && err.message ? err.message : String(err)), true);
      }
    });

    btnActivate.addEventListener("click", async () => {
      try {
        const res = await fetch("/api/settings", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            pluginsEnabled: 1,
            sleepScreen: 2,
            quickResumeSleepScreen: 0,
          }),
        });
        if (!res.ok) {
          throw new Error("HTTP " + res.status);
        }
        await checkDeviceSleepSettings();
        setStatus(
          "Activated Sleep Screen = Custom (/sleep.bmp) and Quick Resume on Timeout = Off!",
          false
        );
      } catch (err) {
        setStatus("Could not update /api/settings: " + (err && err.message ? err.message : String(err)), true);
      }
    });

    btnSync.addEventListener("click", async () => {
      try {
        currentCfg = await savePluginConfig(api, readFormCfg());
        populateForm(currentCfg);
        setStatus("Syncing /sleep.bmp from z1-monitor server...", false);
        const batPct = await probeDeviceBatteryPct();
        const bmpUrl = buildBmpUrl(currentCfg, batPct);
        await api.fetchToSd(bmpUrl, "/sleep.bmp");
        await refreshPreviewImage(currentCfg, batPct);
        setStatus("Synced /sleep.bmp! Press Power (or let auto-sleep trigger) to view your CNC snapshot.", false);
      } catch (err) {
        setStatus("Sync failed: " + (err && err.message ? err.message : String(err)), true);
      }
    });

    checkDeviceSleepSettings();
    loadPluginConfig(api).then(async (loaded) => {
      currentCfg = loaded;
      populateForm(currentCfg);
      const batPct = await probeDeviceBatteryPct();
      refreshPreviewImage(currentCfg, batPct);
    });
  });
})();
