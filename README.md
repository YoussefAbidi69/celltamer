# Celltamer

**Your 4G/5G home internet, explained and fixed.**
Celltamer watches your connection all day, shows *why* it gets slow (your Wi-Fi, the router, the cell tower, or the operator), and — if you let it — fixes it by itself.

![Celltamer dashboard](docs/dashboard.png)

Made for 4G/5G boxes like the **Ooredoo Tunisia** X16 + W51 and the **Orange Tunisie MAXBOX 5G**, but the monitoring part works with any internet connection.

> Celltamer was called **NetPulse** before version 1.1. Updating keeps all your history and settings.

---

## Contents

- [What it does](#what-it-does)
- [Supported routers](#supported-routers)
- [Install](#install)
  - [Linux desktop app (recommended)](#1-linux-desktop-app-recommended)
  - [Docker](#2-docker)
  - [Android phone (Termux)](#3-android-phone-termux)
- [First start: connect your router](#first-start-connect-your-router)
- [Passive and Active mode](#passive-and-active-mode)
- [Fixing slow evenings](#fixing-slow-evenings)
- [Update and uninstall](#update-and-uninstall)
- [Troubleshooting](#troubleshooting)
- [Privacy and security](#privacy-and-security)
- [For developers](#for-developers)
- [License](#license)

---

## What it does

**Watches**
- Pings the router and the internet every 5 seconds, and checks DNS and websites.
- Tells you where the problem is: *your Wi-Fi*, *the router*, *the operator*, *DNS*, or *a quota page*.
- Reads the router's 4G/5G signal: RSRP, RSRQ, SINR, the **anchor band** (B20 / B3 / B1), the cell tower and live traffic.
- Runs scheduled speed tests, including how much the ping rises under load.

**Explains**
- **Evening analysis** compares the slow hours (19:00–22:00 by default) with the rest of the day, per band and per cell, and gives a plain-language verdict.
- **ISP report**: a printable page with uptime, outages, ping and speed history, ready to send to your operator.
- **Tower map** of nearby cell sites, and which one to try next.

**Fixes** *(Active mode only)*
- **Auto-recovery**: when the internet drops, it reconnects mobile data, then restarts the router if needed. It never acts on a Wi-Fi problem.
- **Slow-line recovery**: when the line is up but unusable (ping over 500 ms for 3 minutes), it reconnects and checks whether that helped.
- **Prefer B3**: in the evening it moves you off the crowded B20 band when it can.

**Helps you aim the outdoor unit**
- **Aiming mode** on your phone: a live 0–100 score with beeps, plus *Reconnect & compare* and *Find B3*.

**Desktop app**
- Its own window, a tray icon that turns green, amber or red, desktop notifications, and it starts when you log in.

| Evening analysis | Aiming mode | Session review |
|---|---|---|
| ![](docs/evening-analysis.png) | ![](docs/aiming.png) | ![](docs/session-review.png) |

---

## Supported routers

| Router | Operator | Router address | What works |
|---|---|---|---|
| TOZED ZLT X16 + W51 | Ooredoo Tunisia | `192.168.0.1` | Everything |
| ZLT W304VA PRO (MAXBOX 5G) | Orange Tunisie | `192.168.1.1` | Everything |
| Huawei HiLink boxes | various | usually `192.168.8.1` | Signal, reconnect, restart |
| Any other router | any | — | Monitoring, analysis, reports (no router control) |

Have another TOZED/ZLT model? It probably works. Please open an issue and say how it went.

---

## Install

Pick **one** of these three. If you're on Linux, the desktop app is the easiest.

### 1. Linux desktop app (recommended)

Works on **Linux Mint 21/22, Ubuntu 22.04+, Debian 12+** and similar.

**Option A: download the ready package**

1. Download `celltamer_<version>_all.deb` from the [**Releases**](https://github.com/YoussefAbidi69/celltamer/releases) page.
2. Install it:
   ```bash
   sudo apt install ./celltamer_*_all.deb
   ```
3. Open **Celltamer** from your applications menu.

**Option B: build the package yourself**

```bash
git clone https://github.com/YoussefAbidi69/celltamer.git
cd celltamer
./desktop/build-deb.sh
sudo apt install ./dist/celltamer_*_all.deb
```

**Good to know**
- Closing the window keeps Celltamer running in the **tray**. To stop it, click the tray icon → **Quit Celltamer**.
- It starts automatically when you log in. You can turn that off in the tray menu (**Start when I log in**).
- Your data is in `~/.local/share/celltamer`. Exported files go to `~/Downloads`.
- On GNOME (Ubuntu's default desktop), the tray icon needs the *AppIndicator* extension. Ubuntu and Linux Mint already include it.

### 2. Docker

For a server, a Raspberry Pi, or any Linux machine that's always on.

```bash
git clone https://github.com/YoussefAbidi69/celltamer.git
cd celltamer
docker compose up -d --build
```

Then open **http://127.0.0.1:8765** in your browser. To open it from your phone too, use `http://<computer-ip>:8765`.

> Run **either** Docker **or** the desktop app, not both. If both are installed, the desktop app detects Docker and simply shows it.

### 3. Android phone (Termux)

The phone runs the same Celltamer, with all features.

1. Install **Termux** from **[F-Droid](https://f-droid.org/packages/com.termux/)**. The Play Store version is outdated and won't work.
2. Open Termux and paste:
   ```bash
   pkg install -y git
   git clone https://github.com/YoussefAbidi69/celltamer.git
   cd celltamer && bash termux/install.sh
   ```
3. Start it by typing `celltamer`, then open **http://127.0.0.1:8765** in Chrome.

So Android doesn't stop it in the background:
- Go to **Settings → Apps → Termux → Battery → Unrestricted**.
- In the Termux notification, tap **Acquire wakelock**.

---

## First start: connect your router

1. Open **Settings** (top right).
2. Under **Router**:
   - **Driver:** `TOZED / ZLT` for Ooredoo and Orange boxes, `Huawei HiLink` for Huawei.
   - **Address:** leave it on **auto**.
   - **Username / password:** the router's *admin* login. It's usually printed on the label under the box, and it's the same login you use for its web page.
3. Click **Save**. After a few seconds the signal values and the band (for example **B20** or **B3**) appear on the dashboard.

Your password stays on your device, in `config.json`. It is never shown in the browser and never sent anywhere else.

---

## Passive and Active mode

Celltamer starts in **Passive** mode. You choose when it's allowed to touch the router.

| | 👁 Passive (default) | ⚡ Active |
|---|---|---|
| Measures, analyses, reports | ✅ | ✅ |
| Reconnects / restarts the router by itself | ❌ | ✅ |
| Slow-line recovery and Prefer B3 | ❌ | ✅ |
| Reconnect / Restart / Compare buttons | disabled | ✅ |

To switch, use **Settings → Mode**, the **Switch to Active** button on the dashboard, or the tray menu. Every switch is written to the activity log.

---

## Fixing slow evenings

If your ping goes over 1000 ms in the evening:

1. **Collect:** leave Celltamer running for 1–3 evenings, then open **Evening analysis**. It tells you whether the cause is your Wi-Fi, your home traffic, or the cell tower being crowded.
2. **Switch to Active:** reconnecting often clears a stuck connection, and Celltamer does it the moment the line becomes unusable.
3. **Re-aim the outdoor unit** (in daylight): open **Aiming mode** on your phone, turn the unit in small steps, and press **Reconnect & compare** at each position. The goal is to be on **B3** rather than **B20**.
4. **Still bad?** Print the **ISP report** and send it to your operator. It's proof with dates, times and numbers.

<details>
<summary>Why B3 is better than B20</summary>

In 5G NSA, the 4G **anchor band** handles your upload and every ping reply. 5G gives you speed, but the anchor sets your latency.
B20 (800 MHz) is narrow and used by everyone indoors, so it gets congested in the evening. B3 (1800 MHz) is wider and less crowded.
The network picks the anchor each time the box connects, so a few reconnects usually land on B3. *Prefer B3* does that for you.
</details>

> ⚠️ The cable between an indoor box and the outdoor unit carries **48 V power**. Switch the indoor box off before unplugging it.

---

## Update and uninstall

| You use | Update | Uninstall |
|---|---|---|
| Desktop app | Install the new `.deb` from Releases (or `git pull` + `./desktop/build-deb.sh`) | `sudo apt remove celltamer` |
| Docker | `git pull && docker compose up -d --build` | `docker compose down` |
| Android | `celltamer-update`, then start `celltamer` again | delete the `celltamer` folder |

Updates never touch your measurements or settings.

---

## Troubleshooting

| Problem | What to do |
|---|---|
| **"This PC can't reach the router"** but the internet works | Check that the router address is correct in Settings. A VPN, or apps like "net-merge", can also hide the router. Celltamer detects most of them. |
| **No signal values** | Wrong driver, username or password in **Settings → Router**. Try logging in to the router's web page with the same password. |
| **"Port 8765 is already used"** | Another copy is running, maybe in Docker: `docker compose down`. Or start on another port: `celltamer --port 8770`. |
| **No tray icon** | GNOME: install the *AppIndicator and KStatusNotifierItem Support* extension. Meanwhile, closing the window quits the app. |
| **Android: `pip` errors** | Run `bash termux/install.sh` again. It repairs pip. |
| **Buttons are greyed out** | You're in **Passive** mode. Switch to Active in Settings. |

Still stuck? [Open an issue](https://github.com/YoussefAbidi69/celltamer/issues) with a screenshot and your router model.

---

## Privacy and security

- Everything runs **on your own device**. There is no account, no cloud and no tracking.
- Only the device running Celltamer can **control** the router or change settings. Phones on your Wi-Fi can view the dashboard and use Aiming mode.
- Passwords and tokens live only in `config.json` and are never sent to the browser.
- Celltamer never changes locked operator settings, such as band locking.

---

## For developers

<details>
<summary>Project layout</summary>

```
app.py                 laptop/Docker server (FastAPI)        ─┐
server.py              built-in web server (no dependencies)  ├─ all serve api.py
celltamer_phone.py     Android/Termux entry point             ─┘
desktop/               Linux desktop app (GTK + WebKit), icons, build-deb.sh
api.py                 HTTP routes, permissions, export/import
monitor.py             checks, outages, recovery, aiming, jobs
probes.py              ping / DNS / HTTP probes
tozed.py router.py     router drivers (TOZED/ZLT, Huawei HiLink)
decide.py              recovery and anchor-guard decisions
analysis.py            evening analysis
report.py              ISP report
towers.py              tower map (OpenCelliD + manual towers)
static/                dashboard pages, theme.css, bundled fonts and Leaflet
tests/                 full test suite with a fake TOZED router
```
</details>

Run it from source without Docker:
```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python app.py
```

Run the tests. They use a fake router, so no real hardware is needed:
```bash
bash tests/run_all.sh
```

Contributions are welcome, especially drivers for other 4G/5G routers.

---

## License

[MIT](LICENSE): free to use, change and share. Please keep the copyright notice.

**Credits:** tower data © [OpenCelliD](https://opencellid.org) contributors (CC BY-SA 4.0) · map © OpenStreetMap contributors · [Leaflet](https://leafletjs.com) (BSD-2) · [IBM Plex](https://github.com/IBM/plex) fonts (SIL OFL 1.1).

---

<p align="center">
  Made with ❤️ in Tunisia by <b>Youssef Abidi</b><br>
  <a href="https://github.com/YoussefAbidi69">GitHub @YoussefAbidi69</a> · <b>@You66ef</b>
</p>
