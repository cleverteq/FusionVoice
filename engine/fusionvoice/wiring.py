"""fusionvoice.wiring - put the generated files into an Asterisk configuration folder.

Asterisk's own files are touched as little as possible: one marked include line each in pjsip.conf and extensions.conf, a few `noload` lines in modules.conf
(unused modules that open network ports or fill the log), and rtp.conf is replaced by an include. Everything that changes later lives in the
fusionvoice/ folder, so the helper needs write access to that folder only. Each of those files is copied to <name>.fusionvoice-orig before its first change.
Running it twice changes nothing the second time.

    python3 -m fusionvoice.wiring STATE.json [--root /etc/asterisk] [--owner asterisk]
"""
import argparse
import json
import os
import shutil

from . import rules as R

SUB = "fusionvoice"
MARK = "; added by fusionvoice"
INCLUDES = {"pjsip.conf": [f'#include "{SUB}/transport.conf"', f'#include "{SUB}/pjsip.conf"'],
            "extensions.conf": [f'#include "{SUB}/extensions.conf"']}
# not used here: the old SIP and IAX2 drivers open network ports (5060, 4569); the two extra voicemail builds only fill the log with errors
NOLOAD = ("chan_sip.so", "chan_iax2.so", "app_voicemail_odbc.so", "app_voicemail_imap.so")
BACKUP = ".fusionvoice-orig"


def read(path):
    try:
        with open(path, encoding="utf-8", errors="surrogateescape", newline="") as f:
            return f.read()
    except FileNotFoundError:
        return ""


def write(path, text, owner=None):
    """atomic write, only when the content differs; -> True when something changed"""
    if read(path) == text and os.path.exists(path):
        return False
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
    with os.fdopen(fd, "w", encoding="utf-8", errors="surrogateescape", newline="") as f:
        f.write(text)
    if owner:
        shutil.chown(tmp, owner, owner)
    os.replace(tmp, path)
    return True


def _backup(path):
    if os.path.exists(path) and not os.path.exists(path + BACKUP):
        shutil.copy2(path, path + BACKUP)


def add_includes(text, lines):
    have = {x.strip() for x in text.splitlines()}
    missing = [x for x in lines if x not in have]
    if not missing:
        return text
    if text and not text.endswith("\n"):
        text += "\n"
    return text + "\n" + MARK + "\n" + "\n".join(missing) + "\n"


def add_noload(text):
    have = {x.split(";")[0].replace(" ", "") for x in text.splitlines()}
    missing = [f"noload => {m}" for m in NOLOAD if f"noload=>{m}" not in have]
    if not missing:
        return text
    out, done = [], False
    for line in text.split("\n"):
        out.append(line)
        if not done and line.strip().startswith("[modules]"):
            out += [MARK, *missing]
            done = True
    if not done:
        out += ["[modules]", MARK, *missing, ""]
    return "\n".join(out)


def stub(name):
    """one of Asterisk's own files, replaced by an include of ours"""
    return f'{MARK}\n#include "{SUB}/{name}"\n'


def generated(state, sounds_dir="/var/lib/fusionvoice/sounds", rec_dir="/var/lib/fusionvoice/recordings"):
    """-> {file name in the fusionvoice folder: content}"""
    tls = os.path.isfile(R.TLS_CERT) and os.path.isfile(R.TLS_KEY)
    return {"transport.conf": R.gen_base_hint(state, tls), "pjsip.conf": R.gen_pjsip(state, tls),
            "extensions.conf": R.gen_dialplan(state, sounds_dir=sounds_dir, rec_dir=rec_dir),
            "rtp.conf": R.gen_rtp(state), "voicemail.conf": R.gen_voicemail(state),
            "queues.conf": R.gen_queues(state), "confbridge.conf": R.gen_confbridge(state, rec_dir=rec_dir)}


def apply(state, root="/etc/asterisk", owner=None):
    """-> list of the files that changed (paths relative to root)"""
    state = R.clean_state(state)
    sub = os.path.join(root, SUB)
    os.makedirs(sub, mode=0o750, exist_ok=True)
    if owner:
        shutil.chown(sub, owner, owner)
    changed = []
    for name, text in generated(state).items():
        if write(os.path.join(sub, name), text, owner):
            changed.append(f"{SUB}/{name}")
    for name, lines in INCLUDES.items():
        path = os.path.join(root, name)
        old = read(path)
        new = add_includes(old, lines)
        if new != old:
            _backup(path)
            write(path, new, owner)
            changed.append(name)
    for name, new in (("modules.conf", add_noload(read(os.path.join(root, "modules.conf")))), ("rtp.conf", stub("rtp.conf")),
                      ("voicemail.conf", stub("voicemail.conf")), ("queues.conf", stub("queues.conf")), ("confbridge.conf", stub("confbridge.conf"))):
        path = os.path.join(root, name)
        if new != read(path):
            _backup(path)
            write(path, new, owner)
            changed.append(name)
    return changed


def main():
    ap = argparse.ArgumentParser(prog="fusionvoice.wiring")
    ap.add_argument("state")
    ap.add_argument("--root", default="/etc/asterisk")
    ap.add_argument("--owner")
    a = ap.parse_args()
    try:
        with open(a.state, encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError:
        raw = {}                      # nothing is set up yet
    print("changed:", ", ".join(apply(raw, a.root, a.owner)) or "nothing")


if __name__ == "__main__":
    main()
