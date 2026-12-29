"""fusionvoice.admin - account rescue on the box itself (run as the web service's user).

    python3 -m fusionvoice.admin --data /var/lib/fusionvoice-web setup-link --url https://box.local:8443
    python3 -m fusionvoice.admin list | reset-password NAME | reset-2fa NAME
"""
import argparse
import os
import shutil
import sys
import tempfile

from . import backup as B
from .web import HelperClient
from .webauth import SETUP_MINUTES, Auth, AuthError, generate_password


def main(argv=None):
    ap = argparse.ArgumentParser(prog="fusionvoice.admin")
    ap.add_argument("--data", default="/var/lib/fusionvoice-web")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("setup-link").add_argument("--url", default="https://localhost:8443")
    sub.add_parser("list")
    for name in ("backup", "restore"):                  # the file goes to stdout / comes from stdin; passphrase in FV_PASSPHRASE
        s = sub.add_parser(name)
        s.add_argument("--socket", default="/run/fusionvoice/helper.sock")
        s.add_argument("--transfer-dir", default="/var/lib/fusionvoice-transfer")
    for name in ("reset-password", "reset-2fa"):
        sub.add_parser(name).add_argument("name")
    a = ap.parse_args(argv)
    auth = Auth(a.data)
    try:
        if a.cmd in ("backup", "restore"):
            work = tempfile.mkdtemp(prefix="backup-", dir=a.data)
            try:
                path, passphrase = os.path.join(work, "backup.fvbk"), os.environ.get("FV_PASSPHRASE", "")
                if a.cmd == "backup":
                    B.create(HelperClient(a.socket), auth.users_path, work, a.transfer_dir, passphrase, path)
                    auth.audit("console", "local", "backup made")
                    with open(path, "rb") as f:
                        shutil.copyfileobj(f, sys.stdout.buffer)
                else:
                    with open(path, "wb") as f:
                        shutil.copyfileobj(sys.stdin.buffer, f)
                    done = B.restore(HelperClient(a.socket), auth.replace_all, path, work, a.transfer_dir, passphrase)
                    auth.audit("console", "local", "backup restored")
                    print("restored:", ", ".join(f"{v} {k}" for k, v in done["restored"].items() if v) or "accounts and settings")
            finally:
                shutil.rmtree(work, ignore_errors=True)
        elif a.cmd == "setup-link":
            # the token goes after '#', so it is never sent to the server in a request line or written to a log
            print(f"Open this link within {SETUP_MINUTES} minutes to create the administrator:\n{a.url.rstrip('/')}/#setup={auth.make_setup_token()}")
        elif a.cmd == "list":
            for u in auth.listing():
                print(f"{u['name']:20} {u['role']:7} two-factor: {'on' if u['two_factor'] else 'not set up'}")
        elif a.cmd == "reset-password":
            print("New password (shown once, must be changed at login):", auth.reset_user(a.name, generate_password()))
        elif a.cmd == "reset-2fa":
            auth.reset_user(a.name, two_factor=True)
            print("Two-factor removed. It must be set up again at the next login.")
    except (AuthError, B.BackupError) as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
