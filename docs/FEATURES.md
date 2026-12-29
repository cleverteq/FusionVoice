# Office and company feature list (draft, 2026-12-23)

The goal: deep configuration like other SIP servers, covering what offices and companies use.
**Have** = built and tested on the test machine. **Partly** = a simple form exists. Everything else is not built.

## Stage A: every small office
| Feature | State |
|---|---|
| Extensions: add, password, enable, may call outside | Have |
| Per-extension options: codecs, transport, several devices, call limit, caller ID sent out | |
| Voicemail: PIN, greeting, to e-mail, listen by phone and web | Partly (PIN, *97, message-waiting notice, web play and delete: built and tested 2026-12-23; e-mail with the recording built 2026-12-28; own greeting from the *97 menu not tested) |
| Ring groups: ring all, one after another, random, longest idle | Partly (ring all and one after another, built and tested 2026-12-23) |
| Time conditions: office hours, holidays, night switch | Partly (hours and holidays built and tested 2026-12-23; no manual night switch) |
| Auto attendant (IVR menus): "press 1 for sales" | Have (built-in chime or uploaded `.wav` greeting, keys 0-9, *, #, retries, direct-dial option, loop checks; built and tested 2026-12-24) |
| Sound files: upload, record from a phone | Partly (`.wav` upload for IVR greetings built and tested 2026-12-24; no phone recording yet) |
| Call forwarding: always, busy, no answer; do not disturb; follow me | Partly (always, busy/DND, no answer and do not disturb built and tested 2026-12-24, including incoming rules and ring groups; no follow-me yet) |
| Transfer, pickup of another phone, call parking, music on hold | untested (transfer), rest not built |
| Direct numbers (DID) to an extension, group or menu | |
| Outgoing: patterns, prefix, trunk | Partly (no failover, no PIN, no per-user permission class) |
| Emergency numbers that always work | |
| Backup and restore | Have (encrypted, from the web page or the command line; daily or weekly schedule with USB copy, built 2026-12-24) |
| Alerts: line down, phone offline, disk full | Have (e-mail and Telegram; built 2026-12-24, sending tested only with stand-ins) |

## Stage B: larger offices
- **Call queues:** Have (app_queue, member selection, ring strategies, agent timeout, max wait, position announcements, recording toggle, no-answer fallback; built and tested 2026-12-24; no live wallboard yet).
- **Conference rooms:** Have (app_confbridge, optional PIN 4-8 digits, wait music, join/leave announcements, recording toggle; built and tested 2026-12-24).
- **Call recording:** Have (per extension, incoming rule, outgoing rule, queue, and conference room; `Recordings` page with play/download/delete and audit log; no automatic retention expiry yet).
- Other: call reports and export · departments and roles (user portal for own voicemail and forwarding) · busy lamps and presence · paging and intercom · black and allow lists · number directory · dial-by-name · speed dials · PIN codes for calls · LDAP or company directory.

## Stage C: security, network, scale
TLS and encrypted audio · automatic blocking of attacks · call fraud limits (countries, spend, night-time) · NAT and several networks · IPv6 · several transports and ports · desk phone auto-provisioning · softphone QR set-up · video · fax · API and webhooks (CRM) · a second standby server · several companies on one server · updates and rollback.

## Expert settings
An "advanced" area for options the pages do not cover. Custom dialplan text can run programs on the server, so it needs: administrators only, a two-factor code, validation, automatic rollback, and a clear warning.

## Build or adopt
FreePBX (on Asterisk) and FusionPBX (on FreeSWITCH) already offer most of Stages A and B after many years of development; some add-ons for FreePBX are paid. Building our own reaches that only in stages, and each feature has to be tested before an office can rely on it. Our own gives: a simple page, safe apply with rollback, the Jio module, our licence choice.

## Legal points to check before companies use it
Call recording consent, emergency calling rules, and the terms of any line (including Jio).

Encrypted calls (TLS + SRTP) per phone, for the whole box and per outside line: built 2026-12-28, see `ENCRYPTION.md`.
