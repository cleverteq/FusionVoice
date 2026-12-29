# FusionVoice on small hardware

Goal: FusionVoice comes preinstalled on small hardware such as a Raspberry Pi, ready to use.

## The system underneath (checked 2026-12-23)
| Choice | Asterisk package | Note |
|---|---|---|
| Ubuntu Server 26.04 for Raspberry Pi (arm64) | 22.5.2, arm64, in "universe" | simplest |
| Raspberry Pi OS / Debian 13 (or 12) | **none** in Debian 12 and 13 | we would have to build Asterisk 22 ourselves |
Decided: Debian (see below); Asterisk is built from source. **Nothing has been run on ARM or on a Pi yet.**

## First start (no screen needed)
- No default password anywhere. Keys, certificate and the set-up code are made on **each device** at its first start, never inside the image.
- The set-up link is shown on an attached screen or written to a USB stick (below).

## Protection: what is possible
**No product can promise it cannot be cracked or hacked.** What we can do:

Against attacks from the network
- only the needed ports open, firewall on, remote login (SSH) off until the device's owner turns it on
- blocking after repeated wrong logins (web page and SIP)
- automatic security updates; FusionVoice updates signed, with a way back
- the web service cannot touch the phone configuration directly (built)
- an independent security test before units are sold

Against someone holding the device
- Raspberry Pi 4/5 can be set to start only signed software, and storage can be encrypted. Setting the key is one-way and needs testing on spare boards.
- The passwords of outside lines must be readable by the phone engine, so a fully compromised device exposes them.

Against copying
- The code is meant to be public and builds on GPL software, so copying cannot be prevented technically. Protect the business with the name, support and updates.
- Selling devices with these programs means offering their source and keeping the licence notices. Locking a device against the owner's own changes can conflict with GPLv3 parts of the system. **Get legal advice before selling.**

## Still needed for a ready-to-use unit
Built 2026-12-23: installer, firewall, SIP attack blocking, automatic system updates (x86 tested only).
Built 2026-12-24: signed updates (`UPDATES.md`), backup and restore (`BACKUP.md`), ready-made amd64 device image (`tools/image/build-image.sh`, `installer/device.py`, tested BIOS + UEFI in QEMU 21/21).
Missing: Raspberry Pi / arm64 image and real board tests (audio, power loss, SD card wear), real HTTPS update server test, security review.

## Boot screen showing only FusionVoice
Technically possible: a FusionVoice boot splash, quiet boot, own login banner and host name; on a Raspberry Pi also switching off the firmware's first screen. Not built.

**Operating system and rights (read 2026-12-23; not legal advice):**
- Ubuntu (Canonical IPRights Policy): "Any redistribution of modified versions of Ubuntu must be approved, certified or provided by Canonical if you are going to associate it with the Trademarks. Otherwise you must remove and replace the Trademarks and will need to recompile the source code to create your own binaries." For devices that are **sold or handed out**, that means an agreement with Canonical (may cost) or a different base. For your own devices it is not redistribution.
- Debian (trademark page): Debian marks may not be used as a product name or logo; a rebuild requirement is not mentioned there. Debian 12 and 13 have no Asterisk package, so FusionVoice would build Asterisk 22 LTS from source.
- Either way the licence notices and the offer of source code stay (an "About" page); showing only FusionVoice is branding, not removing credit.

**Decided:** Debian base, because devices are meant to be sold.

## Boot screen: built and tried (2026-12-23, `installer/bootscreen.py`)
`sudo fusionvoice boot-screen on|off|status`. Tried in a QEMU/KVM virtual machine running Debian 13 (BIOS mode): FusionVoice logo during start and shutdown; login screen shows the name and the setup address; `off` restored every file; a forced failure rolled back completely.
Still visible / not covered:
- the machine's own firmware screen and "GRUB loading. Welcome to GRUB!" for about half a second (BIOS mode), then several seconds of black before the logo;
- UEFI machines, real hardware and Raspberry Pi are not tried (the command refuses a Raspberry Pi);
- the kernel's own messages can still appear when something fails.

## Before a device image
- **SSH:** the installer keeps SSH open to every address when an SSH server is installed. A device image should ship without it (or off).
- The clock warning right after the first boot goes away when time has synchronised.

## What a sealed device cannot do yet (found 2026-12-24)
A device has no login, so anything that exists only as a command is out of reach. Still to build into the web page or the attached screen:
- ~~Set the update address~~ Done 2026-12-24: Settings, Updates, Automatic updates (needs a two-factor code).
- ~~Open the firewall for a provider~~ Done 2026-12-24: Settings, More options, "Phone company addresses to let in" (IPv4, nothing wider than /16).
- ~~Recover a forgotten password~~ Done 2026-12-24 by factory reset: at the box's own screen and keyboard type RESET, then ERASE. It erases everything except the software; restore a backup afterwards.

## First start
No default address, user name or password: the box takes its address from the router, the attached screen shows it with a one-time set-up link, and the owner creates the administrator there (own password, two-factor required). The setup wizard then opens, with "Configure later". Users added by an administrator must change their password at first login. A box without a screen is set up with a USB stick (below).

## Without a screen: a USB stick
Format a USB stick as FAT32 and plug it in; holding the box is the proof, as with its screen.
- **Set up:** put an empty file `fusionvoice-setup.txt` on the stick. Plug it into the box, wait a minute, move it to your computer: the file now holds the address and a one-time link (30 minutes).
- **Factory reset:** put a file `fusionvoice-reset.txt` containing the word `ERASE` on the stick and plug it in. The box renames it to `fusionvoice-reset.done.txt`, erases itself and restarts.
Anyone who can reach the box's USB port can reset it; keep it somewhere closed.
