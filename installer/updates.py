"""Signed updates for FusionVoice. Standard library and openssl only.

A release is a folder (on a web server, or on a stick) with three files:
  latest.json        what the release is: version, package name, size, SHA-256, notes
  latest.json.sig    an Ed25519 signature over exactly those bytes
  fusionvoice-X.Y.Z.tar.gz
A device trusts every *.pub.pem in /etc/fusionvoice/update-keys. No key there: nothing is ever installed. Only a NEWER version is installed.
The whole installer of the new version runs (`apply`, which checks itself); if it fails, the previous version is put back.

    fusionvoice update status | check | install | set-url URL | auto on|off
    (also used by the systemd units:  updates.py service | auto)
"""
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.parse
import urllib.request

KEYS = "/etc/fusionvoice/update-keys"
CONFIG = "/etc/fusionvoice/update.json"
WORK = "/var/lib/fusionvoice-update"              # status.json is readable by everybody, private/ by root only
REQUEST = "/var/lib/fusionvoice/update-request"   # written by the helper: a single known command word
TRANSFER = "/var/lib/fusionvoice-transfer"
CODE = "/opt/fusionvoice"
MANIFEST = "/var/lib/fusionvoice-installer/manifest.json"
DATA_FILES = ("/var/lib/fusionvoice/state.json", "/var/lib/fusionvoice-web/users.json", MANIFEST)
NAME_RE = re.compile(r"fusionvoice-[0-9]+\.[0-9]+\.[0-9]+\.tar\.gz")
MAX_PACKAGE = 200 * 1024 * 1024
MAX_BUNDLE = MAX_PACKAGE + 1024 * 1024
PACKAGE_TOP = ("engine", "installer", "NOTICE", "LICENSE")


class UpdateError(Exception):
    pass


def version_tuple(v):
    if not re.fullmatch(r"[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}", str(v)):
        raise UpdateError(f"'{str(v)[:20]}' is not a version number.")
    return tuple(int(x) for x in v.split("."))


def installed_version(code=None):
    try:
        with open(os.path.join(code or CODE, "fusionvoice", "__init__.py"), encoding="utf-8") as f:
            return re.search(r'__version__ = "([0-9.]+)"', f.read()).group(1)
    except (OSError, AttributeError):
        return "0.0.0"


def read_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else default
    except (OSError, ValueError):
        return default


def write_json(path, data, mode=0o644):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def config():
    c = read_json(CONFIG, {})
    return {"url": str(c.get("url", "")), "auto": c.get("auto") is True}


def keys():
    try:
        return sorted(os.path.join(KEYS, n) for n in os.listdir(KEYS) if n.endswith(".pub.pem"))
    except FileNotFoundError:
        return []


def system_info():
    os_name = ""
    try:
        with open("/etc/os-release", encoding="utf-8") as f:
            d = dict(x.split("=", 1) for x in f if "=" in x)
        os_name = d.get("PRETTY_NAME", "").strip().strip('"')
    except OSError:
        pass
    ast_ver = ""
    try:
        with open("/usr/share/fusionvoice/built-asterisk", encoding="ascii") as f:
            ast_ver = f.read().strip()
    except OSError:
        pass
    return {"os": os_name, "kernel": os.uname().release if hasattr(os, "uname") else "", "asterisk": ast_ver,
            "reboot_required": os.path.exists("/var/run/reboot-required")}


def previous_version():
    """the version that ran before the last update, while its copy is kept ("" when there is none)"""
    v = installed_version(os.path.join(WORK, "private", "previous", "code"))
    return "" if v == "0.0.0" else v


def set_status(state, message="", **extra):
    os.makedirs(WORK, mode=0o755, exist_ok=True)
    path = os.path.join(WORK, "status.json")
    old = read_json(path, {})
    data = {k: old[k] for k in ("available", "notes") if k in old}
    data.update({"state": state, "message": message[:600], "when": int(time.time()), "current": installed_version(),
                 "previous": previous_version(), "configured": bool(config()["url"] and keys()), "auto": config()["auto"], "url": config()["url"], **system_info(), **extra})
    write_json(path, data)
    return data


# ---------------------------------------------------------------- getting and checking a release
def check_source(source):
    """a folder on this machine, or an https address (plain http only for this machine itself, for tests)"""
    if os.path.isdir(source):
        return source
    u = urllib.parse.urlsplit(source)
    if u.scheme == "https" or (u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost")):
        return source.rstrip("/") + "/"
    raise UpdateError("The update address must start with https://.")


def fetch(source, name, target, limit):
    """copy one file of the release into `target`, never more than `limit` bytes"""
    try:
        if os.path.isdir(source):
            stream = open(os.path.join(source, name), "rb")
        else:
            stream = urllib.request.urlopen(urllib.parse.urljoin(source, name), timeout=60)
        with stream as r, open(target, "wb") as f:
            total = 0
            for block in iter(lambda: r.read(1 << 16), b""):
                total += len(block)
                if total > limit:
                    raise UpdateError(f"{name} is larger than expected.")
                f.write(block)
    except OSError as e:
        raise UpdateError(f"Could not get {name} ({type(e).__name__}). Is the update address right and the network up?")


def signature_ok(manifest_path, signature_path, key_files):
    for key in key_files:
        p = subprocess.run(["openssl", "pkeyutl", "-verify", "-pubin", "-inkey", key, "-rawin", "-in", manifest_path, "-sigfile", signature_path],
                           capture_output=True, timeout=60, stdin=subprocess.DEVNULL)
        if p.returncode == 0:
            return True
    return False


def manifest_of(source, folder):
    """-> the release description; the signature is checked BEFORE anything in it is read"""
    trusted = keys()
    if not trusted:
        raise UpdateError("This device has no update key, so it installs nothing.")
    path, sig = os.path.join(folder, "latest.json"), os.path.join(folder, "latest.json.sig")
    fetch(source, "latest.json", path, 64 * 1024)
    fetch(source, "latest.json.sig", sig, 1024)
    if not signature_ok(path, sig, trusted):
        raise UpdateError("The release is NOT signed with a key this device trusts. Nothing was installed.")
    m = read_json(path, {})
    if m.get("product") != "fusionvoice":
        raise UpdateError("This is not a FusionVoice release.")
    version_tuple(m.get("version"))
    if not NAME_RE.fullmatch(str(m.get("file", ""))) or not re.fullmatch(r"[0-9a-f]{64}", str(m.get("sha256", ""))):
        raise UpdateError("The release description is incomplete.")
    if not isinstance(m.get("size"), int) or not 0 < m["size"] <= MAX_PACKAGE:
        raise UpdateError("The release description has an impossible size.")
    return m


def unpack(package, target):
    with tarfile.open(package, "r:gz") as tf:
        for member in tf.getmembers():
            parts = member.name.split("/")
            if parts[0] not in PACKAGE_TOP or ".." in parts or member.name.startswith("/") or not (member.isfile() or member.isdir()):
                raise UpdateError(f"The package holds something that does not belong there: {member.name[:80]}")
        tf.extractall(target, filter="data")


def stage(source, m, folder):
    """download the package, check it against the signed description, unpack it -> the folder with the new version"""
    package = os.path.join(folder, m["file"])
    fetch(source, m["file"], package, m["size"])
    h = hashlib.sha256()
    with open(package, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    if h.hexdigest() != m["sha256"]:
        raise UpdateError("The package does not match the signed description. Nothing was installed.")
    new = os.path.join(folder, "new")
    shutil.rmtree(new, ignore_errors=True)
    os.makedirs(new)
    unpack(package, new)
    if installed_version(os.path.join(new, "engine")) != m["version"]:
        raise UpdateError("The package is not the version the description says. Nothing was installed.")
    return new


# ---------------------------------------------------------------- what an update does on the device
def private():
    path = os.path.join(WORK, "private")
    os.makedirs(path, mode=0o700, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def active_calls():
    p = subprocess.run(["asterisk", "-rx", "core show channels count"], capture_output=True, timeout=60, stdin=subprocess.DEVNULL)
    m = re.search(r"(\d+) active call", p.stdout.decode("utf-8", "replace"))
    return int(m.group(1)) if m else 0


def failures(installer_py):
    """the names of the checks that fail right now, asked with one version's own `doctor`"""
    p = subprocess.run([sys.executable, "-B", "-I", installer_py, "doctor"], capture_output=True, timeout=900, stdin=subprocess.DEVNULL)
    return {line.strip()[4:].split("  -> ")[0].strip() for line in p.stdout.decode("utf-8", "replace").splitlines() if line.startswith("  FAIL  ")}


def newly_failing(installer_py, before, pause=30):
    """checks that fail now and did not before. A check can fail for a few seconds right after the restarts, so it must fail twice."""
    newly = failures(installer_py) - before
    if newly:
        time.sleep(pause)
        newly = failures(installer_py) - before
    return newly


def apply_from(installer_py, log="last-apply.log"):
    """run the installer of one version with the choices made at installation -> (ok, the end of its output)"""
    options = [] if read_json(MANIFEST, {}).get("firewall", True) else ["--no-firewall"]
    p = subprocess.run([sys.executable, "-B", "-I", installer_py, "apply", *options], capture_output=True, timeout=4 * 3600, stdin=subprocess.DEVNULL,
                       env={**os.environ, "FUSIONVOICE_UPDATE": "1"})
    out = (p.stdout + p.stderr).decode("utf-8", "replace")
    with open(os.path.join(private(), log), "w", encoding="utf-8") as f:
        f.write(out)
    return p.returncode == 0, out[-500:]


# The data files live in folders that belong to less trusted accounts. As root: never read or write through a link put there.
def read_plain(path):
    """-> (content, uid, gid) of an ordinary file, or None for anything else (a link, a pipe, nothing)"""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return None
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        return (f.read(), st.st_uid, st.st_gid) if stat.S_ISREG(st.st_mode) else None


def put_file(path, content, uid, gid):
    """write a new file and move it into place: whatever stood at `path` is replaced, never followed"""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path))        # a new name, readable by its owner only
    with os.fdopen(fd, "wb") as f:
        f.write(content)
        if hasattr(os, "fchown"):
            os.fchown(f.fileno(), uid, gid)
    os.replace(tmp, path)


def back_up():
    previous = os.path.join(private(), "previous")
    shutil.rmtree(previous, ignore_errors=True)
    shutil.copytree(CODE, os.path.join(previous, "code"), ignore=shutil.ignore_patterns("__pycache__"))
    for i, path in enumerate(DATA_FILES):
        found = read_plain(path)
        if found:
            with open(os.path.join(previous, f"data{i}"), "wb") as f:
                f.write(found[0])
            write_json(os.path.join(previous, f"data{i}.owner"), {"uid": found[1], "gid": found[2]}, 0o600)
    return previous


def go_back(previous, before):
    for i, path in enumerate(DATA_FILES):
        saved = os.path.join(previous, f"data{i}")
        if os.path.exists(saved):
            owner = read_json(saved + ".owner", {})
            with open(saved, "rb") as f:
                put_file(path, f.read(), owner.get("uid", 0), owner.get("gid", 0))
    old = os.path.join(previous, "code", "installer", "installer.py")
    ok, tail = apply_from(old, "last-restore.log")           # its own log: the failed version's log stays readable
    if not ok:
        time.sleep(30)
        ok, tail = apply_from(old, "last-restore.log")       # going back is too important to give up after one try
    newly = newly_failing(old, before) if ok else set()
    return ok and not newly, ("failed after restoring: " + ", ".join(sorted(newly))) if newly else tail


def finish(new, version, previous, before):
    """run the new version's installer; put the previous one back when it fails or when a check that passed before fails now"""
    marker = os.path.join(private(), "in-progress")
    write_json(marker, {"version": version, "failing_before": sorted(before)}, 0o600)
    set_status("installing", f"Installing {version}. The page and the phones are away for a short time.")
    installer_py = os.path.join(new, "installer", "installer.py")
    ok, tail = apply_from(installer_py)
    newly = newly_failing(installer_py, before) if ok else set()
    if newly:
        ok, tail = False, "Failed after installing: " + ", ".join(sorted(newly))
    if ok:
        os.remove(marker)
        return set_status("done", f"Version {version} is installed.", available="")
    set_status("installing", f"{version} did not install. Putting the previous version back.")
    restored, why = go_back(previous, before)
    os.remove(marker)
    return set_status("failed", (f"{version} did not install; the previous version is running again. " if restored else
                                 f"{version} did not install AND the previous version could not be restored ({why.strip()[-200:]}). ")
                      + tail.strip().splitlines()[-1])


def lock():
    import fcntl
    os.makedirs(WORK, mode=0o755, exist_ok=True)
    handle = open(os.path.join(private(), "lock"), "w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        raise UpdateError("An update is already running.")
    return handle


def extract_bundle(bundle, folder):
    """unpack a single-file signed firmware bundle (.fvfw) into a subfolder -> folder path"""
    if not os.path.isfile(bundle) or not 0 < os.path.getsize(bundle) <= MAX_BUNDLE:
        raise UpdateError("The firmware file is missing or too large.")
    dest = os.path.join(folder, "bundle")
    os.makedirs(dest, exist_ok=True)
    try:
        with tarfile.open(bundle, "r:") as tf:
            names = []
            for m in tf.getmembers():
                if not m.isfile() or "/" in m.name or ".." in m.name:
                    raise UpdateError("The firmware file holds something that does not belong there.")
                if m.name not in ("latest.json", "latest.json.sig") and not NAME_RE.fullmatch(m.name):
                    raise UpdateError(f"Unexpected file in firmware bundle: {m.name[:60]}")
                names.append(m.name)
            if sorted(n for n in names if n in ("latest.json", "latest.json.sig")) != ["latest.json", "latest.json.sig"] or len(names) != 3:
                raise UpdateError("This is not a complete FusionVoice firmware file.")
            for m in tf.getmembers():
                data = tf.extractfile(m).read(MAX_PACKAGE + 1024)
                with open(os.path.join(dest, m.name), "wb") as f:
                    f.write(data)
    except (tarfile.TarError, OSError) as e:
        raise UpdateError(f"Could not open the firmware file ({type(e).__name__}).")
    return dest


def run(action, source=None, force=False, bundle=None, older=False):
    """action: check | install. -> the new status"""
    if bundle:
        if not keys():
            return set_status("failed", "This device has no update key, so it installs nothing.")
        handle = lock()
        try:
            with tempfile.TemporaryDirectory(dir=private()) as folder:
                src = extract_bundle(bundle, folder)
                m = manifest_of(src, folder)
                if version_tuple(m["version"]) <= version_tuple(installed_version()) and not (force or older):
                    return set_status("uptodate", f"Already on version {installed_version()} (the file is {m['version']}). "
                                      "To go back, tick \"Allow going back to an older version\".", available="", notes="")
                found = {"available": m["version"], "notes": str(m.get("notes", ""))[:600]}
                if action == "check":
                    return set_status("available", f"Version {m['version']} is ready to install.", **found)
                if not force and active_calls():
                    return set_status("available", "Not installed: a call is in progress. Try again when nobody is on the phone.", **found)
                staged = stage(src, m, folder)
                before = failures(os.path.join(CODE, "installer", "installer.py"))
                keep = os.path.join(private(), "new")
                shutil.rmtree(keep, ignore_errors=True)
                shutil.copytree(staged, keep)
            return finish(keep, m["version"], back_up(), before)
        except UpdateError as e:
            return set_status("failed", str(e))
        finally:
            handle.close()
    source = source or config()["url"]
    if not source:
        return set_status("idle", "No update address is set (fusionvoice update set-url https://...).")
    handle = lock()
    try:
        source = check_source(source)
        with tempfile.TemporaryDirectory(dir=private()) as folder:
            m = manifest_of(source, folder)
            if version_tuple(m["version"]) <= version_tuple(installed_version()):
                return set_status("uptodate", "This is the newest version.", available="", notes="")
            found = {"available": m["version"], "notes": str(m.get("notes", ""))[:600]}
            if action == "check":
                return set_status("available", f"Version {m['version']} is ready to install.", **found)
            if not force and active_calls():
                return set_status("available", "Not installed: a call is in progress. Try again when nobody is on the phone.", **found)
            staged = stage(source, m, folder)
            before = failures(os.path.join(CODE, "installer", "installer.py"))
            keep = os.path.join(private(), "new")                  # kept until done, so an interrupted update can be finished
            shutil.rmtree(keep, ignore_errors=True)
            shutil.copytree(staged, keep)
        return finish(keep, m["version"], back_up(), before)
    except UpdateError as e:
        return set_status("failed", str(e))
    finally:
        handle.close()


def go_previous():
    """put back the version that ran before the last update; today's settings and data stay"""
    handle = lock()
    try:
        kept = os.path.join(private(), "previous", "code")
        version = installed_version(kept)
        if version == "0.0.0":
            return set_status("failed", "No earlier version is kept on this box.")
        if active_calls():
            return set_status("failed", "Not done: a call is in progress.")
        before = failures(os.path.join(CODE, "installer", "installer.py"))
        keep = os.path.join(private(), "new")
        shutil.rmtree(keep, ignore_errors=True)
        shutil.copytree(kept, keep)
        return finish(keep, version, back_up(), before)
    finally:
        handle.close()


def os_upgrade():
    """install Debian security and firmware updates"""
    handle = lock()
    try:
        set_status("installing", "Checking and installing system security and firmware updates.")
        env = {**os.environ, "DEBIAN_FRONTEND": "noninteractive"}
        wait_lock = ["-o", "DPkg::Lock::Timeout=600"]
        p1 = subprocess.run(["apt-get", *wait_lock, "update", "-q"], capture_output=True, timeout=600, stdin=subprocess.DEVNULL, env=env)
        if p1.returncode != 0:
            return set_status("failed", "Could not check system updates: " + (p1.stderr or p1.stdout).decode("utf-8", "replace")[-200:])
        p2 = subprocess.run(["apt-get", *wait_lock, "upgrade", "-y", "-q", "-o", "Dpkg::Options::=--force-confdef",
                             "-o", "Dpkg::Options::=--force-confold"], capture_output=True, timeout=1800, stdin=subprocess.DEVNULL, env=env)
        if p2.returncode != 0:
            return set_status("failed", "System updates failed: " + (p2.stderr or p2.stdout).decode("utf-8", "replace")[-200:])
        msg = "System updates installed. Restart the box to finish." if os.path.exists("/var/run/reboot-required") else "System packages are up to date."
        return set_status("done", msg)
    finally:
        handle.close()


def reboot_box(force=False):
    if not force and active_calls():
        return set_status("failed", "Cannot restart: a call is in progress.")
    set_status("installing", "Restarting the box now.")
    subprocess.run(["systemctl", "reboot"], timeout=30, stdin=subprocess.DEVNULL)
    return {"state": "installing", "message": "Restarting."}


def resume():
    """an update that was cut off (power loss) is run again from the package that was already checked"""
    marker = os.path.join(private(), "in-progress")
    if not os.path.exists(marker):
        return False
    handle = lock()
    try:
        info = read_json(marker, {})
        finish(os.path.join(private(), "new"), info.get("version", "?"), os.path.join(private(), "previous"), set(info.get("failing_before", [])))
    finally:
        handle.close()
    return True


def take_request():
    """the command the helper left; it is removed first, and only known words are acted on"""
    try:
        fd = os.open(REQUEST, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        word = ""
    else:
        with os.fdopen(fd, "rb") as f:
            word = f.read(400).decode("ascii", "replace").strip()
    try:
        os.remove(REQUEST)
    except OSError:
        pass
    if (word in ("check", "install", "network", "os", "reboot", "previous", "factory-reset") or re.fullmatch(r"upload [a-f0-9]{32}( older)?", word)
            or re.fullmatch(r"source (on|off) (-|https://[!-~]{1,300})", word)):
        return word
    return ""


def save_source(auto, url):
    """the update address and the night-time switch, as asked on the web page"""
    url = "" if url == "-" else check_source(url)
    os.makedirs(os.path.dirname(CONFIG), exist_ok=True)
    write_json(CONFIG, {"url": url, "auto": auto == "on"})
    try:
        os.remove(os.path.join(WORK, "status.json"))     # what was found at the old address says nothing about the new one
    except OSError:
        pass
    set_status("idle", "Update settings saved.")


def main(argv):
    action = argv[0] if argv else "status"
    if action == "status":
        set_status(read_json(os.path.join(WORK, "status.json"), {}).get("state", "idle"),
                   read_json(os.path.join(WORK, "status.json"), {}).get("message", ""))
        print(json.dumps(read_json(os.path.join(WORK, "status.json"), {}), indent=1))
    elif action in ("check", "install"):
        source = argv[argv.index("--from") + 1] if "--from" in argv and argv.index("--from") + 1 < len(argv) else None
        bundle = argv[argv.index("--file") + 1] if "--file" in argv and argv.index("--file") + 1 < len(argv) else None
        result = run(action, source, force="--force" in argv, bundle=bundle)
        print(result["message"])
        return 0 if result["state"] != "failed" else 1
    elif action == "os":
        result = os_upgrade()
        print(result["message"])
        return 0 if result["state"] != "failed" else 1
    elif action == "set-url" and len(argv) == 2:
        url = check_source(argv[1]) if argv[1] else ""
        os.makedirs(os.path.dirname(CONFIG), exist_ok=True)
        write_json(CONFIG, {**config(), "url": url})
        set_status("idle", "")
        print("Update address set." if url else "Update address removed.")
    elif action == "auto" and argv[1:] in (["on"], ["off"]):
        write_json(CONFIG, {**config(), "auto": argv[1] == "on"})
        set_status("idle", "")
        print("Automatic updates are " + argv[1] + ".")
    elif action == "service":
        word = take_request()
        if word == "network":
            subprocess.run([sys.executable, "-B", "-I", os.path.join(CODE, "installer", "installer.py"), "sync-network"], timeout=600, stdin=subprocess.DEVNULL)
        elif word.startswith("source "):
            save_source(*word.split(" ", 2)[1:])
        elif word == "os":
            os_upgrade()
        elif word == "reboot":
            reboot_box()
        elif word == "previous":
            go_previous()
        elif word == "factory-reset":          # in its own unit: the reset stops the update services, this one too
            subprocess.run(["systemd-run", "--collect", "--no-block", sys.executable, "-B", "-I", os.path.join(CODE, "installer", "installer.py"), "factory-reset"],
                           timeout=60, stdin=subprocess.DEVNULL)
        elif word.startswith("upload "):
            parts = word.split(" ")
            path = os.path.join(TRANSFER, parts[1] + ".fvfw")
            try:
                run("install", bundle=path, older=parts[-1] == "older")
            finally:
                if os.path.exists(path):
                    os.remove(path)
        elif word:
            run(word)
    elif action == "auto":
        try:
            if not resume() and config()["auto"] and config()["url"]:
                run("install")
        except UpdateError as e:            # another update holds the lock
            print(e)
    else:
        print("Use:  update status | check | install [--from FOLDER | --file BUNDLE.fvfw] [--force] | os | set-url URL | auto on|off")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
