# Raspberry Pi Installer Portal

Set up a Raspberry Pi 4, 400, 5 or 500 by ticking boxes. Pick your Pi, pick your games and apps, press **Install**.

On the Pi, open a Terminal and paste this line:

```
curl -fsSL https://raw.githubusercontent.com/hardwaremack-prog/RPi-Installer-Portal/main/get.sh | bash
```

Run it as your normal user, without `sudo`. It asks for your password if it needs it.

![Picking games](screenshots/games.png)

## What it does

1. **Your Pi.** It finds which Pi you have and offers the [RPi Task Manager](https://github.com/hardwaremack-prog/Pi-Task-Manager-HotSpot) first, with speed levels for the CPU and graphics.
2. **Server or workstation.** This ticks a good starting set. You can change any of it.
3. **Games.** 31 on a Pi 4 or 400, and 30 on a Pi 5 or 500.
4. **Apps.** Apps, office, Pi tools, server apps and web links for ESP32 projects.
5. **Settings.** Raspberry Pi OS update, SSH, VNC, security updates and more.

When it's done, the Desktop has folders with icons in them: **Games**, **Apps**, **Office**, **Pi Tools**, **Server** and **Maker**. Only the ones you used appear.

![Your Pi and speed levels](screenshots/your-pi.png)

## Update all

Press **Update all** in the portal, or double-click **Update All** on the Desktop. It updates Raspberry Pi OS, the Task Manager, every game and app you installed, and the portal itself. It also adds **Launch Fixer**, **Clock Settings**, **Tidy Files** and **Unreal Tournament** if a desktop Pi doesn't have them yet, unless you removed them. A desktop Pi 5 or 500 also gets **NVMe Rescue**, and every desktop Pi gets the **NVMe Real World Validator**. Work you saved and settings you changed are kept.

**Clock Settings** sets up the clock on the Pi's top bar: 12 or 24 hours, AM / PM, seconds, a zero in front and the date. Changes show straight away, and the bar's own **Configure Clock Widget** shows the same choice.

![Clock Settings](bundled/clock-settings/screenshot.png)

**Check boxes in the Pi's file manager.** Tidy Files puts a check box in front of every file in the Pi's own file manager. Open a folder, choose **View as detailed list**, and tick as many as you like. Then right-click to copy, cut or trash them all. You can also press on a file and drag down or up to select a run of them; from a box it ticks (or clears) every file you pass. To move files with the mouse, select them first, then drag them. They appear after the first restart. To turn them off: `~/.local/bin/tidy-checks off`, then restart. (Needs the 64-bit Raspberry Pi OS.)

![Check boxes in the file manager](bundled/tidy-files/checks.png)

**Tidy Files** is also an app of its own. It shows your files in a detailed list with a check box on every one. Tick some, then copy, move, rename or trash them. It never overwrites anything: a second copy gets " (2)" in its name.

![Tidy Files](bundled/tidy-files/screenshot.png)

**[NVMe Rescue](bundled/nvme-rescue)** (Pi 5 and 500) gets files back from an NVMe drive that won't start, is failing or had something deleted. Its **HAT test** finds why a drive isn't showing up: a setting, the ribbon cable, the HAT or the drive. It only reads the drive until you press a repair button.

![NVMe Rescue](bundled/nvme-rescue/screenshot.png)

**[NVMe Real World Validator](https://github.com/hardwaremack-prog/NVMe-Real-World-Validator)** tests an NVMe drive the way you really use it: every bit checked, fake drives caught, the SLC cache cliff, heat throttling, small-file speed and SMART health, saved to a drive catalog. It works on a Pi 5 or 500 with an NVMe HAT, or on any Pi with a USB enclosure.

Launch Fixer comes with the portal ([bundled/launch-fixer](bundled/launch-fixer)), so a new version reaches each Pi as soon as the portal updates itself.

New games and apps added to `catalog.json` show up the next time you open the portal from its icon.

![This Pi](screenshots/my-pi.png)

## Speed levels

These are the Task Manager's own stages.

| | Normal | Level 1 | Level 2 | Level 3 |
|---|---|---|---|---|
| **Pi 5 / 500 CPU** | 2.4 GHz | 2.6 GHz | 2.8 GHz | 3.0 GHz |
| **Pi 5 / 500 graphics** | 910 MHz | 1000 MHz | 1100 MHz | 1150 MHz |
| **Pi 4 / 400 CPU** | stock | 1.9 GHz | 2.0 GHz | 2.15 GHz |
| **Pi 4 / 400 graphics** | 500 MHz | 600 MHz | 700 MHz | 750 MHz |

Nothing is overclocked unless you pick a level. Levels 2 and 3 need good cooling and the proper power supply, and not every Pi can hold them. After the restart, run the Task Manager's **Stability test**.

**If the Pi won't start after an overclock:** turn it off, put the SD card (or SSD) in another computer and open `config.txt` on the small boot drive. Delete everything from `# >>> rpi500-taskmgr overclock >>>` to `# <<< rpi500-taskmgr overclock <<<`, and the same for `graphics boost`. On a Pi 4 or 400 the lines say `rpi400`. Save it, put the card back and start the Pi.

## Over SSH, or with no screen

The same line opens a text menu with checkboxes. These work too:

```
cd ~/.local/share/rpi-installer/portal
python3 portal.py --text                     # the text menu
python3 portal.py --list                     # every app and its id
python3 portal.py --install sim-fish,netpulse
python3 portal.py --update-all
python3 portal.py --demo                     # changes nothing
```

## Good to know

- Games and apps live in `~/.local/share/rpi-installer/apps`. Some Pi tools use their own installer and folder.
- **Remove** works for games, web apps and apps that run from their folder. Tools with their own installer are removed with their own uninstaller.
- Items marked **Needs internet** load part of themselves from the web each time.
- **Unreal Tournament** downloads the first time you open its icon (about 700 MB, and it needs 2.5 GB free), after you agree to Epic's Terms of Service. It needs the 64-bit Raspberry Pi OS, Bookworm or newer. If the picture is wrong, run `~/.local/bin/ut99 --renderer gles`. `~/.local/bin/ut99 --help` lists the rest. Update all doesn't update the game itself.
- **Luanti** needs Raspberry Pi OS Trixie. The first time you open it, it gets the game [Mineclonia](https://content.luanti.org/packages/ryvnf/mineclonia/). Press **New** to make a world, then **Play Game**.
- PodDeck and PiPortal ask for a password because other computers on your network can open them.
- NetPulse and the Tidy Suite can also be opened from your network when they're set to start with the Pi.
- The portal page only works on the Pi itself, and only in the window it opened.
- Windows-only apps and firmware aren't listed.

## Adding a game

Add an entry to `catalog.json`, a 400×250 picture in `thumbs/` and a 128×128 icon in `icons/`, all using the same id:

```json
{"id": "my-game", "name": "My Game", "cat": "games", "kind": "html", "repo": "my-game",
 "blurb": "What it is, in one line.", "fit": {"4": 2, "5": 2}, "pick": ["workstation"],
 "files": ["index.html"], "entry": "index.html"}
```

`fit` is 2 for runs well, 1 for heavy, 0 to hide it on that Pi. Check your work with `python3 -m unittest discover tests`.

---
Made by hardwaremack.
