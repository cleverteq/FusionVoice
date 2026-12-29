# Backup and restore (built 2026-12-24)

## On the web page
Settings, **Backup and restore** (administrators, with a two-factor code).
- **Download a backup:** choose a passphrase (at least 10 characters); the file `fusionvoice-backup-DATE.fvbk` is saved by the browser.
- **Restore:** choose the file, type its passphrase, confirm. Everything on the box is replaced, and everybody has to log in again with the accounts from the backup.

## On the box
```
sudo fusionvoice backup create --to /media/stick
sudo fusionvoice backup restore /media/stick/fusionvoice-backup-DATE.fvbk
```

## A replacement or wiped box
1. Install FusionVoice (or take a new device).
2. Create any administrator with the set-up link.
3. Restore the file. The accounts from the backup replace that administrator.
4. Give the box the **same address** as the old one: phones keep their passwords and reconnect by themselves.

## What is in a backup, and what is not
| In | Not in |
|---|---|
| Extensions, lines (with provider passwords), rules, groups, queues, conference rooms, menus, office hours, settings | Certificates of the box (a new box makes its own: trust the new one again) |
| Voicemail messages, greetings, PINs; custom IVR greetings; newest call recordings (up to 1 GB) | The update address, the automatic-update switch, release keys |
| Call history | The firewall's allowed networks, the boot screen |
| Web users with password hashes and two-factor keys | The activity log, system logs |

## Protection
AES-256 encrypted, with an integrity check (HMAC-SHA256); the key comes from the passphrase with scrypt. The passphrase is not stored anywhere: **lose it and the backup is useless**. A weak passphrase can be guessed by someone who has the file, so use several words.
A restore is refused when the passphrase is wrong, the file was changed, the backup is from a newer FusionVoice, a call is in progress, or the phone engine does not accept the settings (then nothing changes).

## Limits
- Backups are made by hand; there is no schedule yet.
- At most 2 GB over the web page, and the box needs free space of about four times the file size.

## Tested (x86, 2026-12-24)
64 unit tests; on Debian 13 `tests/e2e/backup_test.py` 22/22 (back up, wipe the box, install again, restore: identical settings, the phone reconnects with its old password, message, PIN, account and two-factor back) and the browser test 36/36 including download and restore through the page. Not tested: a very large backup, restoring across two different boxes or Ubuntu to Debian, arm64.

## Settings only (2026-12-24)
Tick "Settings only" before downloading: phones, lines, rules, menu greetings, mailbox PINs and greetings, and users, without voice messages, recordings or call history.
Restoring it replaces the settings and users and leaves the messages, recordings and history on the box as they are.

## Factory reset from the web page
Settings, Maintenance, Factory reset: an administrator types ERASE and then the six-digit code. Refused while a call is running.
A ready-made box erases itself and restarts; on a machine installed by hand only FusionVoice's own data is erased (then `sudo fusionvoice setup-link`).
The reset at the box's screen or by USB stick asks for no code, on purpose: it is for a lost password or a lost phone.

## Automatic backups (2026-12-24)
Backups page: every day or every week at a chosen hour (box time), keeping the newest backup of each day for 1 to 30 days (so pressing "Back up now" often cannot push older days out). Saving the schedule needs the six-digit code, as does downloading a stored backup.
- The backup password is stored on the box, readable only by the web service: a backup made while nobody is there needs it. It protects the copies that leave the box.
- Stored in `/var/lib/fusionvoice-web/backups/` on the same disk. **A copy outside the box matters:** on a ready-made box, leave a USB stick with an empty file `fusionvoice-backups.txt` in it; copies go into `fusionvoice-backups-files` on the stick.
- A factory reset erases the stored backups and the schedule. The schedule and the alert settings are not part of a backup file: set them again after a restore.

Deleting a voice message or a call recording on the web page asks for the six-digit code.
