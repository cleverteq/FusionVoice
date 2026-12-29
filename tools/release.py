"""Make signed FusionVoice releases. Run this on the owner's own computer, never on a device. Needs openssl.

  python tools/release.py keygen --private-dir DIR     make the signing key once (openssl asks for a passphrase); the public half goes into the project
  python tools/release.py build --key KEYFILE --out DIR [--notes TEXT]
                                                       make latest.json, latest.json.sig and the package; upload all three to your update address

KEEP THE PRIVATE KEY OFF THE PROJECT FOLDER AND BACK IT UP. Whoever has it can put software on every device; without it no device can be updated.
"""
import argparse
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import time

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.join(ROOT, "installer"))
import updates     # noqa: E402

KEY_DIR = os.path.join(ROOT, "installer", "update-keys")
INCLUDE = (("engine/fusionvoice", "engine/fusionvoice"), ("installer", "installer"), ("NOTICE", "NOTICE"), ("LICENSE", "LICENSE"))
BINARY = (".png",)


def _openssl_bin():
    exe = shutil.which("openssl")
    if exe:
        return exe
    for candidate in (r"C:\Program Files\Git\usr\bin\openssl.exe", r"C:\Program Files\Git\mingw64\bin\openssl.exe",
                      r"C:\Program Files\OpenSSL-Win64\bin\openssl.exe"):
        if os.path.isfile(candidate):
            return candidate
    sys.exit("openssl was not found. Run from Git Bash, or install Git for Windows / OpenSSL.")


def openssl(*args):
    if subprocess.run([_openssl_bin(), *args], timeout=600).returncode:
        sys.exit("openssl failed")


def inside(path, folder):
    path, folder = os.path.realpath(path), os.path.realpath(folder)
    return path == folder or path.startswith(folder + os.sep)


def keygen(private_dir, name="fusionvoice-release", passphrase=True, public_dir=KEY_DIR):
    if inside(private_dir, ROOT):
        sys.exit("The private key must not be inside the project folder: choose a folder outside it.")
    os.makedirs(private_dir, exist_ok=True)
    os.makedirs(public_dir, exist_ok=True)
    key, public = os.path.join(private_dir, name + ".key"), os.path.join(public_dir, name + ".pub.pem")
    if os.path.exists(key) or os.path.exists(public):
        sys.exit(f"A key called {name} already exists. Nothing was changed.")
    openssl("genpkey", "-algorithm", "ed25519", *(["-aes-256-cbc"] if passphrase else []), "-out", key)
    os.chmod(key, 0o600)
    openssl("pkey", "-in", key, "-pubout", "-out", public)
    print(f"private key: {key}\n  keep it secret and back it up\npublic key:  {public}\n  devices installed from this project trust it")
    return key, public


def files():
    for source, target in INCLUDE:
        path = os.path.join(ROOT, *source.split("/"))
        if os.path.isfile(path):
            yield path, target
            continue
        for d, dirs, names in os.walk(path):
            dirs[:] = sorted(x for x in dirs if x != "__pycache__")
            for n in sorted(names):
                if not n.endswith((".pyc", ".key")):
                    full = os.path.join(d, n)
                    yield full, target + "/" + os.path.relpath(full, path).replace(os.sep, "/")


def build(key, out, notes="", trusted=KEY_DIR, replace=None):
    """replace: {name in package: bytes} to override a file (used by the tests to make other versions)"""
    contents = {}
    for path, name in files():
        with open(path, "rb") as f:
            data = f.read()
        contents[name] = data if name.endswith(BINARY) else data.replace(b"\r\n", b"\n")
    contents.update(replace or {})
    version = updates.re.search(rb'__version__ = "([0-9.]+)"', contents["engine/fusionvoice/__init__.py"]).group(1).decode()
    updates.version_tuple(version)
    os.makedirs(out, exist_ok=True)
    name = f"fusionvoice-{version}.tar.gz"
    package = os.path.join(out, name)
    with tarfile.open(package, "w:gz") as tf:
        for arc, data in sorted(contents.items()):
            info = tarfile.TarInfo(arc)
            info.size, info.mode, info.mtime = len(data), 0o755 if arc.endswith(".sh") else 0o644, int(time.time())
            tf.addfile(info, io.BytesIO(data))
    with open(package, "rb") as f:
        blob = f.read()
    manifest = os.path.join(out, "latest.json")
    with open(manifest, "w", encoding="utf-8", newline="\n") as f:
        json.dump({"product": "fusionvoice", "version": version, "file": name, "size": len(blob), "sha256": hashlib.sha256(blob).hexdigest(),
                   "notes": notes, "created": int(time.time())}, f, indent=1)
    openssl("pkeyutl", "-sign", "-inkey", key, "-rawin", "-in", manifest, "-out", manifest + ".sig")
    shipped = [os.path.join(trusted, n) for n in os.listdir(trusted) if n.endswith(".pub.pem")] if os.path.isdir(trusted) else []
    if not updates.signature_ok(manifest, manifest + ".sig", shipped):
        sys.exit("This key does not belong to any public key in the project: devices would refuse the release. Nothing to upload.")
    bundle = os.path.join(out, f"fusionvoice-{version}.fvfw")
    with tarfile.open(bundle, "w") as tf:
        for arc, src in (("latest.json", manifest), ("latest.json.sig", manifest + ".sig"), (name, package)):
            tf.add(src, arcname=arc)
    print(f"release {version} in {out}: upload latest.json, latest.json.sig and {name} to your update address (or {os.path.basename(bundle)} for offline upload)")
    return version


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    k = sub.add_parser("keygen")
    k.add_argument("--private-dir", required=True)
    k.add_argument("--name", default="fusionvoice-release")
    b = sub.add_parser("build")
    b.add_argument("--key", required=True)
    b.add_argument("--out", required=True)
    b.add_argument("--notes", default="")
    a = ap.parse_args()
    if a.command == "keygen":
        keygen(a.private_dir, a.name)
    else:
        build(a.key, a.out, a.notes)


if __name__ == "__main__":
    main()
