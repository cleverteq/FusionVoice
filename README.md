# FusionVoice

A small, self-hosted office phone system (SIP server, built on Asterisk) that is run from a web page, without editing config files.

**Status: early.** It is tested on x86 virtual machines only: not yet on real hardware or a Raspberry Pi, not with a real phone company, and it has
**not had an independent security review**. Do not rely on it for a business or for emergency calls.

## What it does
- Phones, ring groups, call queues, conference rooms, voice menus, office hours, incoming and outgoing rules
- Voicemail (also by e-mail), forwarding, do not disturb, call recording, call history
- Outside lines through any ordinary SIP provider; optional TLS and SRTP encryption
- Web page with two-factor sign-in, setup wizard, scheduled encrypted backups, alerts by e-mail or Telegram
- Signed updates; a ready-made amd64 device image (Debian 13) that can be set up with or without a screen

## Install
On a fresh Debian 13 (the base for devices) or Ubuntu 24.04 / 26.04 machine, with this folder copied to it:
```
sudo sh installer/install.sh preview     # shows what it would do
sudo sh installer/install.sh apply       # ends with a one-time link to create the administrator
sudo fusionvoice doctor                  # checks everything
```
The web page and the phone ports are meant for a local network or a VPN. **Never expose them to the internet.**

Updates are accepted only when signed with the key in `installer/update-keys/`. If you build your own releases, replace it with your own
(`tools/release.py`).

## Jio lines
The code can talk to a helper program ("bridge") that connects a JioFiber landline. That program is **not included**. Using a Jio line this way may be
outside Jio's terms of service and may stop working at any time. Jio is a trademark of its owner; this project is not connected with it.

## Documents
| File | What |
|---|---|
| `docs/FEATURES.md` | what is built, partly built and missing |
| `docs/APPLIANCE.md` | the ready-made device: first start, USB stick, what protection is possible |
| `docs/ENCRYPTION.md` | TLS and encrypted calls |
| `docs/BACKUP.md`, `docs/ALERTS.md`, `docs/UPDATES.md` | backups, alerts, signed updates |

## Licence
Apache-2.0 (see `LICENSE` and `NOTICE`). Asterisk and the other parts it installs keep their own licences.
