"""fusionvoice.backup - encrypted backup and restore. Standard library and openssl only.

A backup holds: phone settings (extensions, lines, rules, groups, hours), voicemail messages, greetings and PINs, call history, and the web accounts.
It does NOT hold certificates or keys of the box: a replacement box makes its own.

File: "FVBACKUP1", one line of JSON (salt, date, version), the data encrypted with AES-256, and an HMAC-SHA256 over all of it.
The key comes from the passphrase with scrypt. Nothing is decrypted before the HMAC is right.

The helper makes and takes the phone part; the web service (or `admin`) adds the accounts and encrypts. They pass the phone part through a folder that
only those two accounts can use, and remove it at once.
"""
import base64
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import shutil
import subprocess
import tarfile
import time

from . import __version__

MAGIC = b"FVBACKUP1\n"
MIN_PASSPHRASE = 10
MAX_BACKUP = 2 * 1024 ** 3
MAX_SOUND = 5 * 1024 * 1024
FOLDERS = "INBOX|Urgent|Old|Work|Family|Friends"
# the only voicemail and sound files a backup may carry
VOICE_RE = re.compile(r"[0-9]{4}/(?:(?:%s)/msg[0-9]{4}\.(?:wav|WAV|gsm|txt)|(?:greet|unavail|busy|temp)\.(?:wav|WAV|gsm)|secret\.conf)" % FOLDERS)
MAX_RECORDINGS = 1024 ** 3                 # a backup carries the newest recordings up to this size, so that it stays restorable
REC_RE = re.compile(r"(?:rec_([0-9]{8}-[0-9]{6})_([a-z]+)_([0-9A-Za-z+]+)_([0-9A-Za-z+-]+)_([0-9.]+)|conf_([0-9]{4})-([0-9]+))\.wav")
SOUND_RE = re.compile(r"ivr-[a-z][a-z0-9-]{1,19}\.wav")
SECRET_LINE = re.compile(r"\s*(?:;.*|\[[A-Za-z0-9_-]+\]|password\s*=>?\s*[0-9]{1,20})?\s*")
USER_RE = re.compile(r"[A-Za-z0-9_.-]{2,32}")


class BackupError(Exception):
    """safe to show to the user"""


def check_passphrase(passphrase):
    if not isinstance(passphrase, str) or not MIN_PASSPHRASE <= len(passphrase) <= 200:
        raise BackupError(f"The password for the backup file needs at least {MIN_PASSPHRASE} characters.")


def version_tuple(v):
    try:
        return tuple(int(x) for x in str(v).split("."))
    except ValueError:
        return (0,)


# ---------------------------------------------------------------- encryption
def _keys(passphrase, salt):
    raw = hashlib.scrypt(passphrase.encode("utf-8"), salt=salt, n=2 ** 15, r=8, p=1, dklen=64, maxmem=128 * 1024 * 1024)
    return raw[:32].hex(), raw[32:]


def _openssl(args, key_hex, source, target):
    """the key goes through the environment of openssl only: never on a command line"""
    p = subprocess.run(["openssl", "enc", "-aes-256-ctr", "-pbkdf2", "-iter", "1000", "-md", "sha256", "-pass", "env:FVB_KEY", *args],
                       stdin=source, stdout=target, stderr=subprocess.PIPE, timeout=3600, env={**os.environ, "FVB_KEY": key_hex})
    if p.returncode:
        raise BackupError("openssl could not process the backup.")


def encrypt(plain_path, out_path, passphrase):
    check_passphrase(passphrase)
    salt = os.urandom(16)
    key, mac_key = _keys(passphrase, salt)
    header = MAGIC + json.dumps({"salt": base64.b64encode(salt).decode(), "created": int(time.time()), "version": __version__}).encode() + b"\n"
    body = out_path + ".enc"
    try:
        with open(plain_path, "rb") as src, open(body, "wb") as dst:
            _openssl([], key, src, dst)
        mac = hmac.new(mac_key, header, hashlib.sha256)
        fd = os.open(out_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as out, open(body, "rb") as src:
            out.write(header)
            for block in iter(lambda: src.read(1 << 20), b""):
                mac.update(block)
                out.write(block)
            out.write(mac.digest())
    finally:
        if os.path.exists(body):
            os.remove(body)


def read_header(path):
    """-> (meta, the raw header bytes)"""
    with open(path, "rb") as f:
        first = f.read(len(MAGIC))
        line = f.readline(2000)
    if first != MAGIC or not line.endswith(b"\n"):
        raise BackupError("This is not a FusionVoice backup.")
    try:
        meta = json.loads(line)
        salt = base64.b64decode(meta["salt"], validate=True)
    except (ValueError, KeyError, TypeError):
        raise BackupError("This is not a FusionVoice backup.")
    return {"salt": salt, "created": int(meta.get("created", 0)), "version": str(meta.get("version", ""))}, first + line


def decrypt(path, passphrase, plain_path):
    meta, header = read_header(path)
    size = os.path.getsize(path) - len(header) - 32
    if size <= 0:
        raise BackupError("The backup file is incomplete.")
    key, mac_key = _keys(str(passphrase), meta["salt"])
    mac = hmac.new(mac_key, header, hashlib.sha256)
    body = plain_path + ".enc"
    try:
        with open(path, "rb") as src, open(body, "wb") as dst:
            src.seek(len(header))
            left = size
            while left:
                block = src.read(min(left, 1 << 20))
                if not block:
                    raise BackupError("The backup file is incomplete.")
                left -= len(block)
                mac.update(block)
                dst.write(block)
            if not hmac.compare_digest(mac.digest(), src.read(32)):
                raise BackupError("Wrong password for the backup file, or the file is damaged.")
        with open(body, "rb") as src, open(plain_path, "wb") as dst:
            _openssl(["-d"], key, src, dst)
    finally:
        if os.path.exists(body):
            os.remove(body)
    return meta


# ---------------------------------------------------------------- the phone part
def _add_bytes(tf, name, data):
    info = tarfile.TarInfo(name)
    info.size, info.mode, info.mtime = len(data), 0o640, int(time.time())
    tf.addfile(info, io.BytesIO(data))


def pack_phone(state, boxes, cdr_path, tar_path, sounds_dir=None, rec_dir=None, settings_only=False):
    """state + the mailbox folder + custom menu greetings + call records -> an uncompressed tar"""
    with tarfile.open(tar_path, "w") as tf:
        _add_bytes(tf, "state.json", json.dumps(state).encode())
        if settings_only:                # no messages, recordings or history; a restore of it leaves those on the box alone
            _add_bytes(tf, "settings-only", b"")
            rec_dir = None
        for d, dirs, names in os.walk(boxes):
            dirs.sort()
            for n in sorted(names):
                path = os.path.join(d, n)
                rel = os.path.relpath(path, boxes).replace(os.sep, "/")
                if settings_only and rel.count("/") != 1:          # only the PIN and greeting of a mailbox, not its messages
                    continue
                if VOICE_RE.fullmatch(rel) and os.path.isfile(path) and not os.path.islink(path):
                    try:
                        with open(path, "rb") as f:
                            _add_bytes(tf, "voicemail/" + rel, f.read())
                    except FileNotFoundError:
                        pass                      # a message moved while we were reading
        if sounds_dir and os.path.isdir(sounds_dir):
            for n in sorted(os.listdir(sounds_dir)):
                path = os.path.join(sounds_dir, n)
                if SOUND_RE.fullmatch(n) and os.path.isfile(path) and not os.path.islink(path):
                    try:
                        with open(path, "rb") as f:
                            _add_bytes(tf, "sounds/" + n, f.read(MAX_SOUND + 1024))
                    except FileNotFoundError:
                        pass
        if rec_dir and os.path.isdir(rec_dir):
            total = 0
            for n in sorted(os.listdir(rec_dir), reverse=True):      # the name starts with the date: newest first
                path = os.path.join(rec_dir, n)
                if not REC_RE.fullmatch(n) or os.path.islink(path) or not os.path.isfile(path):
                    continue
                total += os.path.getsize(path)
                if total > MAX_RECORDINGS:
                    break
                tf.add(path, arcname="recordings/" + n, recursive=False)
        try:
            if settings_only:
                return
            with open(cdr_path, "rb") as f:
                _add_bytes(tf, "cdr.csv", f.read())
        except FileNotFoundError:
            pass


def _members(tar_path):
    with tarfile.open(tar_path, "r:") as tf:
        for m in tf:
            if not m.isfile():
                raise BackupError("The backup holds something that does not belong there.")
            yield m.name, tf.extractfile(m)


def unpack_phone(tar_path, folder):
    """-> the state (as stored); voicemail files go to folder/voicemail, greetings to folder/sounds, call records to folder/cdr.csv."""
    os.makedirs(os.path.join(folder, "voicemail"), mode=0o750)
    os.makedirs(os.path.join(folder, "sounds"), mode=0o750)
    os.makedirs(os.path.join(folder, "recordings"), mode=0o750)
    state = None
    for name, data in _members(tar_path):
        if name == "state.json":
            state = json.loads(data.read(20_000_000))
        elif name == "settings-only":
            open(os.path.join(folder, "settings-only"), "wb").close()
        elif name == "cdr.csv":
            with open(os.path.join(folder, "cdr.csv"), "wb") as f:
                shutil.copyfileobj(data, f)
        elif name.startswith("voicemail/") and VOICE_RE.fullmatch(name[10:]):
            target = os.path.join(folder, *name.split("/"))
            os.makedirs(os.path.dirname(target), mode=0o750, exist_ok=True)
            content = data.read(100_000_000)
            if name.endswith("/secret.conf") and not all(SECRET_LINE.fullmatch(x) for x in content.decode("utf-8", "replace").splitlines()):
                raise BackupError("A voicemail PIN file in the backup is not in the expected form.")
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
            with os.fdopen(fd, "wb") as f:
                f.write(content)
        elif name.startswith("recordings/") and REC_RE.fullmatch(name[11:]):
            fd = os.open(os.path.join(folder, "recordings", name[11:]), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
            with os.fdopen(fd, "wb") as f:
                shutil.copyfileobj(data, f)
        elif name.startswith("sounds/") and SOUND_RE.fullmatch(name[7:]):
            target = os.path.join(folder, *name.split("/"))
            content = data.read(MAX_SOUND + 1024)
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
            with os.fdopen(fd, "wb") as f:
                f.write(content)
        else:
            raise BackupError("The backup holds something that does not belong there.")
    if not isinstance(state, dict):
        raise BackupError("The backup has no phone settings.")
    return state


# ---------------------------------------------------------------- which stored backups to drop
def surplus(names, keep):
    """names like fusionvoice-auto-YYYYMMDD-HHMM.fvbk -> the ones to remove: only the newest of each day stays, for the newest `keep` days.
    Asking for many backups at once therefore replaces that day's file and nothing older."""
    days, drop = set(), []
    for name in sorted(names, reverse=True):
        day = name.split("-")[2]
        if day in days or len(days) >= keep:
            drop.append(name)
        else:
            days.add(day)
    return drop


# ---------------------------------------------------------------- the whole backup
def check_users(users):
    if not isinstance(users, dict) or not users:
        raise BackupError("The backup has no user accounts.")
    for name, u in users.items():
        if not (USER_RE.fullmatch(name) and isinstance(u, dict) and u.get("role") in ("admin", "viewer") and isinstance(u.get("must_change"), bool)
                and re.fullmatch(r"scrypt\$[A-Za-z0-9+/=]+\$[A-Za-z0-9+/=]+", str(u.get("hash")))
                and re.fullmatch(r"[A-Z2-7]{0,64}", str(u.get("totp")))):
            raise BackupError("The user accounts in the backup are not in the expected form.")
    if not any(u["role"] == "admin" for u in users.values()):
        raise BackupError("The backup has no administrator account.")
    return {n: {k: u[k] for k in ("hash", "role", "totp", "must_change")} for n, u in users.items()}


def create(helper, users_path, work, transfer, passphrase, out_path, settings_only=False):
    """-> writes the encrypted backup to out_path. `helper` answers helper requests; `work` is a private folder of the caller."""
    check_passphrase(passphrase)
    if not os.path.exists(users_path):
        raise BackupError("Create the administrator first: a backup includes the user accounts.")
    name = secrets.token_hex(16)
    phone = os.path.join(transfer, name + ".tar")
    plain = os.path.join(work, name + ".plain")
    try:
        r = helper({"op": "backup.export", "name": name, "settings_only": bool(settings_only)})
        if not r.get("ok"):
            raise BackupError(str(r.get("error") or "The phone settings could not be read."))
        with open(users_path, "rb") as f:
            users = f.read()
        fd = os.open(plain, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as raw, tarfile.open(fileobj=raw, mode="w:gz") as tf:
            tf.add(phone, arcname="phone.tar")
            _add_bytes(tf, "users.json", users)
        encrypt(plain, out_path, passphrase)
    finally:
        for path in (phone, plain):
            if os.path.exists(path):
                os.remove(path)


def restore(helper, replace_users, in_path, work, transfer, passphrase):
    """-> {"created", "version", "restored"}. Everything is checked before anything changes; the phone part goes first and can refuse."""
    meta, _ = read_header(in_path)
    if version_tuple(meta["version"]) > version_tuple(__version__):
        raise BackupError(f"The backup was made by a newer version ({meta['version']}). Update this box first.")
    name = secrets.token_hex(16)
    phone = os.path.join(transfer, name + ".tar")
    plain = os.path.join(work, name + ".plain")
    try:
        decrypt(in_path, passphrase, plain)
        parts = {}
        with tarfile.open(plain, "r:gz") as tf:
            for m in tf:
                if not m.isfile() or m.name not in ("phone.tar", "users.json"):
                    raise BackupError("The backup holds something that does not belong there.")
                if m.name == "users.json":
                    parts["users"] = check_users(json.loads(tf.extractfile(m).read(5_000_000)))
                else:
                    fd = os.open(phone, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
                    with os.fdopen(fd, "wb") as f:
                        shutil.copyfileobj(tf.extractfile(m), f)
                    parts["phone"] = True
        if set(parts) != {"users", "phone"}:
            raise BackupError("The backup is incomplete.")
        r = helper({"op": "backup.import", "name": name})
        if not r.get("ok"):
            raise BackupError(str(r.get("error") or "The phone settings could not be restored."))
        replace_users(parts["users"])
        return {"created": meta["created"], "version": meta["version"], "restored": r.get("restored", {})}
    except (tarfile.TarError, ValueError) as e:
        raise BackupError(f"The backup file is damaged ({type(e).__name__}).")
    finally:
        for path in (phone, plain):
            if os.path.exists(path):
                os.remove(path)
