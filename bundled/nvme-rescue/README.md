# NVMe Rescue

A point-and-click NVMe drive recovery app for the Raspberry Pi 5 (also fine on a Pi 500, and for USB drives on a Pi 4/400).

| Page | What it does |
|---|---|
| Check the drive | Reads health numbers; spots cable, power, Gen 3 and sleep-mode trouble |
| HAT test | Drive not showing up? Finds whether it's a setting, the ribbon cable, the HAT or the drive, with swap tests |
| Won't start up | Checks the start-up files, fixes ones pointing at the wrong drive, sets SD/NVMe order |
| Copy files off | Opens the drive read-only, with checkboxes for folders and files |
| Find deleted files | Searches for deleted photos, videos, music, documents and zips (PhotoRec) |
| Make a rescue copy | Copies a failing drive to one file, healthy parts first; stop and resume any time (ddrescue) |
| Repair | Checks and fixes ext4, FAT and exFAT. ext4 repairs can be undone |

## Install

On a Pi 5 or 500 with the [Pi Installer Portal](../../README.md), press **Update All**. It puts NVMe Rescue in **Pi Tools** on the Desktop.

By hand: copy this folder to the Pi, open a terminal in it and run `bash install.sh`. It needs the internet once, to fetch the
recovery tools. To take it off again: `bash /opt/nvme-rescue/install.sh --remove`

![NVMe Rescue](screenshot.png)

## Best way to use it

**Install it on a spare SD card with Raspberry Pi OS and keep that as the rescue card.** When the NVMe drive has trouble, shut
down, put the card in and start the Pi. A Pi 5 looks at the SD card first unless someone changed the order. If yours was set to
NVMe first, set it back now while everything works: *Won't start up* > *SD card first, then NVMe*.

You also need somewhere to put rescued files, such as a USB drive (exFAT or ext4, not FAT32).

## Good to know

- **Deleted files on NVMe don't last.** The system tells the drive to clear deleted space, often weekly. Stop using the drive right away.
- **Found files lose their names and folders.** They come back sorted by type.
- It can't open encrypted drives by itself, and a drive that the Pi can't see at all needs a hardware fix first.
- RAID members: start the array in RAID Forge first, then press Refresh.

## Tests

`sudo apt install python3-pil && sudo python3 tests/test_engine.py` runs the engine on throwaway disk images. It never touches real drives.
