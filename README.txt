TABLETPAD — INSTALL GUIDE
=========================

Turn an old tablet or phone into a drawing pad, a Stream Deck and a PC vitals screen for your Windows PC. It runs in the tablet's web browser, so even very old Android tablets work.

What you need
-------------

- A Windows 10 or 11 PC
- A tablet or phone with a web browser, on the same Wi-Fi as the PC
- Python 3 (free, step 1)

Step 1 — Install Python (one time)
----------------------------------

1. Go to python.org → Downloads → download the latest Python 3 for Windows.
2. Run the installer. On the first screen, tick "Add python.exe to PATH", then click Install Now.

Step 2 — Unzip TabletPad
------------------------

1. Right-click TabletPad.zip → Extract All → choose a folder, for example Documents\TabletPad.
2. Don't run it from inside the zip.

Step 3 — Start it on the PC
---------------------------

1. Open the folder and double-click Start TabletPad.bat.
2. If Windows says *"Windows protected your PC"*, click More info → Run anyway (this appears for any downloaded file).
3. If Windows Firewall asks, click Allow (Private networks).
4. A black window opens and shows an address like http://YOUR-PC-ADDRESS:8765 (the exact numbers are shown in the black window). Keep this window open while you use TabletPad.

Step 4 — Open it on the tablet
------------------------------

1. Connect the tablet to the same Wi-Fi.
2. Open its browser and type the address from the black window into the address bar (not a search box), including http:// and :8765.
3. The home screen appears. Tap FULL for full screen.

The three modes
---------------

Drawing Tablet

- Screen mode: the tablet maps to your screen, best for sketching in Photoshop, Krita, SketchUp and similar apps.
- Trackpad mode: drag to move the cursor from where it is, tap to click.
- Corner 1 / Corner 2: put the PC cursor on a canvas corner and tap, to lock the tablet to just that area.
- Buttons for Undo, Redo, Esc, Enter, Pan and right-click. Strokes stay on the tablet; Clear wipes them.

Stream Deck

- Four layouts (tap LAYOUT): Classic Grid, Pages + Status, Keys + Dials, Architect Studio.
- Dials control volume, screen brightness, mic level and zoom.
- Change any key by editing deck.json (see below).

PC Vitals

- CPU, GPU, RAM and VRAM usage and temperatures as Speedo, Digital or Build (architectural) styles.
- Colour follows your power mode: Quiet = blue, Balanced = yellow, Performance/Turbo = red, and turns red when hot.
- GPU stats need an NVIDIA graphics card. CPU temperature needs LibreHardwareMonitor (optional, below).

Optional — CPU temperature
--------------------------

1. Download LibreHardwareMonitor.zip from github.com/LibreHardwareMonitor/LibreHardwareMonitor (Releases).
2. Unzip it into a folder named LibreHardwareMonitor inside your TabletPad folder.
3. Run LibreHardwareMonitor.exe once, click Yes for admin, then turn on Options → Remote Web Server → Run. Allow the PawnIO driver if asked.
4. From then on, Start TabletPad.bat opens it for you (click Yes when Windows asks).

Changing Stream Deck keys
-------------------------

Open deck.json with Notepad. Each key looks like this:

{ "label": "SketchUp", "icon": "cube", "color": "#3fd18a", "do": "app", "app": "SketchUp" }

- "do": "app" opens an app by the name it has in the Start menu
- "do": "keys", "keys": "ctrl+shift+esc" presses a shortcut
- "do": "open", "path": "~\\Documents" opens a folder
- "do": "text", "text": "Hello" types text
- "do": "multi", "steps": [ ... ] runs several actions in a row

Save the file and refresh the tablet. No restart needed. If the page says deck.json has a mistake, check for a missing comma or quote.

Troubleshooting
---------------

- The black window closes straight away: Python isn't installed properly. Repeat step 1, and open startup_log.txt in the folder to see the reason.
- The tablet can't open the address: make sure both are on the same Wi-Fi, use http:// (not https), and allow Python in Windows Firewall (Windows Security → Firewall → Allow an app).
- The cursor moves on the wrong screen: Screen mode uses your main monitor; use Corner 1 / Corner 2 to pick an area.
- "App not found": edit that key's "app" in deck.json to match the name in your Start menu.

Safety
------

Anyone on the same Wi-Fi who knows the address can control your mouse and keys while TabletPad runs. Use it on your home network, and close the black window on public Wi-Fi.

---
Includes psutil (BSD licence), pycaw and comtypes (MIT licence) in the lib folder.
