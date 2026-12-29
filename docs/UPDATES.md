# Signed updates (built 2026-12-23/24)

A device installs a new FusionVoice version only when it is signed with your key and is newer than what it runs.

## Once: make your key (before the first device is installed)
On your own computer (Windows: in Git Bash, which has `openssl`), from the project folder:
```
python tools/release.py keygen --private-dir <a folder OUTSIDE the project>
```
It asks for a passphrase. The public half is written to `installer/update-keys/`; devices installed from then on trust it.
**Back up the private key and passphrase** (two places, offline). Lost: no device can be updated again. Stolen: the thief can put software on every device.

## Each release
1. Raise `__version__` in `engine/fusionvoice/__init__.py`.
2. `python tools/release.py build --key <key file> --out <folder> --notes "what is new"`
3. Upload `latest.json`, `latest.json.sig`, and `fusionvoice-X.Y.Z.tar.gz` to your `https://` address, or distribute `fusionvoice-X.Y.Z.fvfw` for offline browser/CLI firmware upload.

## On a device
```
sudo fusionvoice update set-url https://updates.example.com/fusionvoice/
sudo fusionvoice update check
sudo fusionvoice update install           # or the button under Settings (administrator, two-factor code)
sudo fusionvoice update install --file /path/to/fusionvoice-X.Y.Z.fvfw   # offline single-file firmware bundle (or upload under Settings)
sudo fusionvoice update os                # Debian security and device firmware updates (or button under Settings)
sudo fusionvoice update auto on           # nightly; off by default
sudo fusionvoice update install --from /media/stick      # without a network
```
An install is refused while a call is in progress. If the new version does not install, or a check that passed before fails, the previous version and settings are put back. An install cut off by a power failure is finished at the next start.

## How it is separated
The web page cannot install anything: the helper leaves one word (`check`, `install`, `network`), and a root service acts only on those. The signature is checked before the release description is read; the package must match the description's size and SHA-256 and may not write outside its folder.

## Tested (x86, Debian 13)
57 unit tests; `tests/e2e/update_test.py` 24/24 (newer release installs, changed SIP port, wrong key refused, broken release goes back, interrupted install finished); a release signed with Windows OpenSSL verifies on Debian.

## Not tested, or missing
- A real `https://` server (tests used this machine and a folder).
- A release that **changes the Asterisk version** (the device would build it again: long on a small board). Test this before shipping one.
- The device image must **ship with the update address set** and your public key; there is no image build yet.
- Updates cover FusionVoice and the Asterisk it builds. Debian's own packages are updated by Debian's automatic security updates.
- A signed release stays valid: someone controlling the server could offer an older one that is still newer than the device (no expiry date).
- Once, in a test run, the device reported "could not be restored" although the old version was running. It did not happen again in five runs and the cause is not known; checks and the restore are now tried twice, and `/var/lib/fusionvoice-update/private/last-restore.log` keeps the details.

**Sealed devices:** they have no login. Set the address on the web page (Settings, Updates, Automatic updates), give it to `tools/image/build-image.sh`, or upload the signed `.fvfw` file.

## Going back to an older version (2026-12-24)
- Settings, Updates: "Go back to version X" appears after an update and returns to the version that ran before it.
- Or upload an older signed `.fvfw` file and tick "Allow going back to an older version".
Both need the six-digit code. The older version must still be signed with your release key. Settings stay, but those only the newer version knows are lost, and a backup made by a newer version cannot be restored on an older one: download a backup first.
