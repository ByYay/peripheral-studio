<div align="center">

<img src="desktop/assets/upm.png" width="96" alt="Unified Peripheral Manager icon" />

# Peripheral Studio

**One lightweight tray app with an interactive 3D desk for your keyboard, headset and mouse.**<br/>
Lighting, DPI, key assignments, automatic profiles and battery alerts for the Logitech MX Keys Mini,
Logitech G733 and SteelSeries Aerox 3 Wireless, without running three vendor suites.

![Windows 11](https://img.shields.io/badge/Windows-11-0078D4?logo=windows11&logoColor=white)
![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![React 19](https://img.shields.io/badge/React-19-61DAFB?logo=react&logoColor=black)
![Three.js](https://img.shields.io/badge/Three.js-r180-4B5563?logo=threedotjs&logoColor=white)
![TypeScript](https://img.shields.io/badge/TypeScript-5.9-3178C6?logo=typescript&logoColor=white)
![License: MIT](https://img.shields.io/badge/License-MIT-a0e8d0)

[Features](#-features) ·
[Supported devices](#-supported-devices) ·
[Lighting](#lighting-and-idle-behavior) · [Counter-Strike 2](#counter-strike-2) ·
[Screenshots](#-screenshots) ·
[Getting started](#-getting-started) ·
[Architecture](#-architecture) ·
[Privacy](#-privacy-and-security)

<img src="docs/images/desk.webp" alt="The 3D desk with the headset on its stand, the keyboard and the mouse" width="100%" />

<sub>Screenshots use the built-in simulation mode, so no devices are needed to try the interface.</sub>

</div>

---

## ✨ Features

| | |
|---|---|
| 🖥️ **Interactive 3D desk** | Procedurally modelled devices on a desk. Click a device and the camera flies to it; click a light zone, key or button to open its settings. The 3D lighting follows the device settings. |
| 🌈 **Lighting** | Per-zone colors (2 on the headset, 3 on the mouse), brightness, static / breathing / color-cycle effects with slow, normal or fast speed where the device supports it. Keyboard backlight off, automatic or manual (levels 0–7). |
| 🎯 **Mouse performance** | DPI from 100 to 18,000 in steps of 100 and polling rate of 125, 250, 500 or 1000 Hz. The pointer acceleration control changes the Windows pointer setting system-wide. |
| ⌨️ **Key and button assignments** | The Aerox DPI button, MX Keys F4–F12 and Ins, and the G733 microphone and power buttons can open a file or program, open a website in your default browser, control media, send a shortcut, do nothing, or keep their original function. |
| 🗂️ **Main and automatic profiles** | One main profile is always chosen. Automatic profiles apply during a time range (for example 22:00–07:00) or while a program runs (for example `game.exe`), and the chosen main profile returns when no rule holds. |
| 🔋 **Battery monitoring** | Optional taskbar icons for connected devices below 20%. A separate on-screen display reports charging changes and low battery at 20%, 10% and 5%. |
| ♻️ **Settings that stick** | Saved targets are reapplied after reconnection. The interface can report pending or failed delivery separately from saving the profile. |
| 🪶 **Tray first, light on resources** | Starts in the notification area without a window. The 3D window opens on a click and is fully released when closed. Optional start with Windows, single instance, local logs and crash recovery. |
| 🌍 **English and Turkish** | The whole interface, tray menu and notifications follow the language you pick. |

## 🎧 Supported devices

| Device | Connection | Battery | Lighting | Performance | Assignable controls |
|---|---|---|---|---|---|
| **Logitech MX Keys Mini** | Logi Bolt receiver (HID++ 2.0) | ✅ | Backlight off / auto / manual 0–7 | – | F4–F12, Ins |
| **Logitech G733** | Lightspeed receiver (HID++ 2.0) | ✅ estimated from voltage | 2 zones · static, breathing, color cycle · speed | – | Microphone button, short press of power |
| **SteelSeries Aerox 3 Wireless** | 2.4 GHz dongle or USB cable ([rivalcfg](https://github.com/flozz/rivalcfg)) | ✅ | 3 zones · static, breathing, rainbow | DPI, polling rate | DPI button actions while Peripheral Studio is running |

> [!NOTE]
> Bluetooth is outside the supported connection paths. The Logitech drivers can read back supported settings. Aerox settings are write-only. A complete wired write means the command was sent; a wireless receiver also needs to reply. Neither confirms the final LED color or DPI by readback.

## Taskbar battery indicators

Open **Settings → Show taskbar icons for batteries below 20%**. Turn it off to hide the icons immediately. At exactly 20% the device has no taskbar icon. The separate **Battery notifications (OSD)** switch controls the pop-up alerts. Simulation has sample batteries below the threshold and saves its preferences separately.

![Taskbar battery switch in simulation](docs/images/battery-settings.webp)

## Aerox DPI button

Apply your target DPI in the mouse settings, then open **DPI button** and select an action. The driver uses two identical sensitivity presets and listens for the button's preset-change report. Other mouse button assignments stay intact. A reported DPI reading is available when the mouse sends a CPI report.

## Lighting and idle behavior

Click a light on the 3D device and choose **This light** or **All lights**. Color and animation follow that selection. The brightness slider applies to the whole device, including animated regions. At 0% the device stays dark.

- **Breathing** fades between 5% and 100% of the selected brightness on software-driven effects. The G733's built-in breathing waveform is controlled by its firmware.
- **Color cycle** can use the full spectrum or a palette of at least two distinct colors. On the Aerox, the wave travels across the three physical regions of the U-shaped strip.
- **Light synchronization** is optional and off by default. Enable it in Settings to share lighting edits between the mouse and headset. Turning it off restores their individual settings. An offline device can receive its current settings after reconnecting.
- **Idle lighting** can turn off the mouse lights after a configurable number of minutes without mouse activity. The default interval is 30 minutes. Mouse activity restores the current lighting. The 3D preview keeps displaying the selected effect during idle blanking.

## Counter-Strike 2

Open **Profiles → Counter-Strike 2**. In hardware mode, enabling the integration locates CS2 through Steam and installs `gamestate_integration_peripheral_studio.cfg` in the game's `game/csgo/cfg` directory. Start or restart CS2 so it loads the file. The status in Profiles shows whether the app is waiting, connected, disconnected, or encountering a configuration or port error.

| Default RGB event | Appearance | Duration |
|---|---|---|
| CT / T | Blue / orange across all zones, breathing at 70–100% | 4-second repeating cycle |
| Kill | Magenta wave | 1.5 seconds |
| Death | Red fade in and out | 2 seconds |
| ACE | Seven-color rainbow wave | 5 seconds |
| Round won / lost | Green victory wave / red breathing | 3 seconds |
| Match won / lost | Green, yellow and white celebration / slow red fade | 5 / 4 seconds |

Team lighting continues underneath temporary events. When an event ends, the engine blends back to the current team. A protected ACE takes precedence over an ordinary kill or round result. Detection depends on the player and round data CS2 supplies. Halftime, overtime and draw are preview-only events.

Use the profile editor to adjust automatic switching, device participation, event priorities, timing, transitions and brightness. Preview an event on the 3D model without starting a match. The MX Keys Mini offers a white-backlight preview; physical game animations are disabled because the driver would have to write its manual backlight configuration. Game effects are temporary and the regular lighting profile is retained.

## 📸 Screenshots

<table>
  <tr>
    <td width="50%"><img src="docs/images/headset.webp" alt="Headset in focus with its parts listed" /><br/><sub><b>Focus a device</b> to see its parts: light zones, buttons and general settings.</sub></td>
    <td width="50%"><img src="docs/images/lighting.webp" alt="Rear light settings of the mouse" /><br/><sub><b>Light zones</b> with colors, brightness, effect and a live 3D preview.</sub></td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/images/keys.webp" alt="F7 key assignment on the keyboard" /><br/><sub><b>Assign keys and buttons</b> to programs, websites, media keys or shortcuts.</sub></td>
    <td width="50%"><img src="docs/images/profiles.webp" alt="Profiles menu with main and automatic profiles" /><br/><sub><b>Profiles</b>: main profiles, and automatic ones driven by time or a running program.</sub></td>
  </tr>
</table>

## 🗂️ How profiles work

```mermaid
flowchart LR
    check(["Every few seconds"]) --> app{"A program rule<br/>holds?"}
    app -- yes --> gaming["Apply that<br/>automatic profile"]
    app -- no --> time{"A time rule<br/>holds?"}
    time -- yes --> night["Apply that<br/>automatic profile"]
    time -- no --> main["Apply the chosen<br/>main profile"]
```

- **A program rule beats a time rule.** While a game runs at night the game profile applies; when the game closes the night profile applies again, and in the morning the main profile returns, never "the previous profile".
- **Edits belong to the profile where they started.** If another profile becomes active before you apply a draft, the app can ask you to reopen the editor.
- **Choosing a main profile by hand** sets the active automatic profile aside until its rule ends.
- **Offline devices** keep a saved target. On reconnect the app retries the current settings. Simulation has its own profiles, preferences and assignments.

## 🚀 Getting started

### Requirements

- Windows 11 with the WebView2 Runtime (included in Windows 11)
- Python 3.11 or newer
- Node.js 20.19+ or 22.12+ and [pnpm](https://pnpm.io/) to build the interface

### Run from source

Run these PowerShell commands from the repository root in a Python virtual environment. The hardware installation commands assume a fresh `hardware/vendor` directory. Keep the supplied transport patch with the pinned rivalcfg version.

```powershell
# 1. Desktop dependencies (pywebview, pystray, Pillow)
python -m pip install -e ".[desktop]"

# 2. Hardware libraries, installed beside the code (kept out of git)
python -m pip install --target hardware/vendor rivalcfg==4.17.0 hidapi==0.15.0
git apply --check --directory=hardware/vendor packaging/rivalcfg-4.17.0.patch
git apply --directory=hardware/vendor packaging/rivalcfg-4.17.0.patch

# 3. Build the interface
cd frontend
pnpm install --frozen-lockfile
pnpm build
cd ..

# 4. Start in the tray with your devices…
python -m desktop
# …or try it without any devices
python -m desktop --simulation
```

Click the tray icon to open the window. Closing the window keeps the app running in the tray; use **Quit** in the tray menu to exit.

<details>
<summary><b>Optional: HeadsetControl fallback for the G733</b></summary>

The G733 is controlled directly over HID++. If its HID++ interface is not found, the app can fall back to
[HeadsetControl](https://github.com/Sapd/HeadsetControl) 4.2.0 for the battery reading. Place `headsetcontrol.exe`
in `hardware/tools/`. It is not part of this repository.

</details>

### Build the Windows app

```powershell
python -m pip install pyinstaller
powershell -ExecutionPolicy Bypass -File packaging/build.ps1
```

Launch `dist/UnifiedPeripheralManager/UnifiedPeripheralManager.exe`. Copy the **whole folder**, including `_internal`, when moving the app. To update a separate installation, quit its tray process first and pass `-InstallDirectory <destination>` to the build script. The **Start with Windows** option is available in the packaged app.

### Run the tests

Build the frontend first. Browser integration tests use Microsoft Edge. Some Windows input tests are opt-in and require an interactive desktop with focus on their own test window. The packaged smoke test uses WebView2, temporary data and simulated devices.

```powershell
python -m pip install playwright psutil
python -m unittest discover
cd frontend
pnpm test
pnpm typecheck
cd ..
# After building the EXE, check the packaged app in simulation mode
python tests/release_smoke.py
```

## ⚠️ Known conflicts

| Software | Effect | What to do |
|---|---|---|
| SteelSeries GG | Overrides the Aerox lighting and DPI while it runs | Close it |
| Logi Options+ | Also receives presses of keys it manages, so both actions run | Close or uninstall it |
| Windows Dynamic Lighting | Animates the G733 LEDs and overwrites its colors within milliseconds | Turn it off for the headset in *Settings › Personalization › Dynamic Lighting* |

## 🧩 Architecture

```mermaid
flowchart TB
    subgraph Desktop["Desktop app (Python)"]
        tray["Tray icon<br/>pystray"]
        window["Window<br/>pywebview + WebView2"]
        api["Local REST API<br/>127.0.0.1 + session token"]
        service["Device service<br/>profiles · rules · restore"]
        automation["Windows actions<br/>programs · URLs · media · shortcuts"]
        hardware["Hardware manager<br/>presence · listeners"]
    end
    subgraph UI["Interface (React 19 + Three.js)"]
        scene["3D desk<br/>React Three Fiber"]
        panels["Settings panels<br/>profiles · assignments"]
    end
    tray --> window
    window --> UI
    UI <-->|JSON over loopback| api
    cs2["CS2 Game State Integration"] -->|Authenticated local JSON| game["Event priorities and animation engine"]
    game --> service
    api --> service
    service --> automation
    service --> hardware
    hardware -->|HID++ 2.0 via hidapi| mx["MX Keys Mini"]
    hardware -->|HID++ 2.0 via hidapi| g733["G733"]
    hardware -->|rivalcfg| aerox["Aerox 3 Wireless"]
```

<details>
<summary><b>Project structure</b></summary>

```text
automation/   Windows input actions (shortcuts, media keys) and the action engine
backend/      Local HTTP API, device service, profiles and automatic profile rules
contracts/    API contract (JSON Schema) shared by the backend and the interface
desktop/      Launcher, window lifecycle, tray, autostart, power and logging
frontend/     React + TypeScript interface and the procedural 3D scene
hardware/     HID++ and rivalcfg device access, presence watching, device notes
packaging/    PyInstaller entry point, icon generator and build script
tests/        Cross-module API and integration tests
```

</details>

## 🔒 Privacy and security

| Local endpoint | When it runs | Purpose |
|---|---|---|
| `127.0.0.1:<dynamic port>` | While the desktop app runs, including in the tray | Serves the bundled interface and local API. The OS assigns the port and the app generates a session token. |
| `127.0.0.1:38273/gsi` | When live CS2 integration is enabled | Accepts size-limited, rate-limited game updates authenticated with the installation's GSI token. |

- Settings and profiles are stored locally under `%LOCALAPPDATA%\UnifiedPeripheralManager`. Simulation and hardware keep separate user settings. **Delete saved data** acts on the active mode.
- Keep the generated CS2 configuration private because it contains the GSI token. The integration manages its own configuration file and checks ownership before removal.
- The app runs as a normal Windows user. The bundled interface and game integration use local resources. User-assigned website actions open the selected URL in the default browser.
- CS2 supplies game state through its GSI interface. The integration uses this feed to drive lights without reading game memory or injecting code.

## 🙏 Credits

- [Solaar](https://github.com/pwr-Solaar/Solaar) for its documentation of the Logitech HID++ protocol
- [rivalcfg](https://github.com/flozz/rivalcfg) (WTFPL) for SteelSeries mouse support
- [cython-hidapi](https://github.com/trezor/cython-hidapi) (BSD / GPL-3.0) for HID access
- [pywebview](https://pywebview.flowrl.com/), [pystray](https://github.com/moses-palmer/pystray) and [Pillow](https://python-pillow.org/) for the desktop shell
- [React](https://react.dev/), [Three.js](https://threejs.org/), [React Three Fiber](https://r3f.docs.pmnd.rs/) and [Vite](https://vite.dev/) for the interface

The third-party libraries are installed locally and are not part of this repository; they keep their own licenses.

## 📄 License

[MIT](LICENSE)

<sub>This project is not affiliated with or endorsed by Logitech or SteelSeries. Product names are trademarks of their respective owners. The 3D devices are generated in code and use no vendor assets.</sub>
