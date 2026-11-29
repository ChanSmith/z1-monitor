# Z1 Monitor Android App & Home Screen Widget (`devices/android_widget`)

Standalone, zero-dependency Android companion app + **single-row (`4×1` resizable) home screen widget** for **Makera Z1 Monitor** — with automatic local LAN + Remote Pinned-TLS failover, sticky endpoint persistence, and shared offline telemetry caching.

## What It Shows
Polls `GET <server>/api/monitor/summary` (over Local LAN or Remote Pinned-TLS with ECDSA Keystore auth) and renders:
- **Left:** Machine state + overall progress (`RUN · 42%`, `TOOL SWAP!`, `IDLE`, `DISCONNECTED`, or `OFFLINE · RUN 42%`) and active job title.
- **Right:**
  - **Next Tool Swap:** Wall-clock time & countdown (`Swap T2 @ 4:12 PM (02:05)`), `INSERT T2 NOW` in red when paused at a tool swap, or estimated cached time when offline.
  - **Completion Time:** Wall-clock finish time & remaining duration (`Done @ 4:19 PM (07:20)`), or `Idle · Ready`.
- **Smart Connectivity & Offline Cache:**
  - **Transport-Aware + Sticky Endpoint:** Off Wi-Fi (cellular), connects directly to your paired Remote Pinned-TLS URL without waiting on a local IP timeout. Once switched to Remote (including on external Wi-Fi), both the App and Widget stay sticky on Remote and gently probe LAN again when Wi-Fi reconnects or every 5 minutes.
  - **Persistent Last-Known Telemetry:** Preserves your last grabbed job, progress, countdowns, tool sheet, and operations across app restarts and offline periods, surfacing cache age and the active endpoint.
  - **Instant App → Widget Sync:** Every App fetch and `onStop` (going Home) immediately updates all placed home screen widgets without a redundant network round-trip.

## Build, Test & Install

```powershell
$env:JAVA_HOME = 'C:\Program Files\Java\jdk-17'
& "C:\Gradle\gradle-8.1.1\bin\gradle.bat" -p devices\android_widget --no-daemon testDebugUnitTest assembleDebug '-Dorg.gradle.java.home=C:/Program Files/Java/jdk-17'
```

The debug APK is written to:
`devices/android_widget/app/build/outputs/apk/debug/app-debug.apk`

Install over USB (`adb install -r` preserves existing pairings and settings):
```powershell
adb install -r devices\android_widget\app\build\outputs\apk\debug\app-debug.apk
```
