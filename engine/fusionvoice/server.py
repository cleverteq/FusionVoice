"""fusionvoice.server - the helper as a small service on a Unix socket (Linux only).

There is no network port. Who may talk to it is decided by the socket file's owner, group and mode (0660): the web page runs in that group.
One request is one HTTP POST /api with a JSON object {"op": ...}; the answer is a JSON object.

    python3 -m fusionvoice.server --socket /run/fusionvoice/helper.sock --state /var/lib/fusionvoice/state.json --gen-dir /etc/asterisk/fusionvoice
"""
import argparse
import json
import os
import shutil
import socketserver
import sys
from http.server import BaseHTTPRequestHandler

from .helper import Helper

MAX_REQUEST = 64 * 1024


class Handler(BaseHTTPRequestHandler):
    server_version = "fusionvoice-helper"
    sys_version = ""
    timeout = 20

    def log_message(self, *a):
        pass

    def address_string(self):
        return "local"

    def answer(self, code, obj):
        body = json.dumps(obj, separators=(",", ":")).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if self.path != "/api" or not 0 < n <= MAX_REQUEST:
                raise ValueError
            req = json.loads(self.rfile.read(n).decode("utf-8"))
            if not isinstance(req, dict):
                raise ValueError
        except (ValueError, UnicodeDecodeError):
            return self.answer(400, {"ok": False, "error": "bad request"})
        try:
            out = self.server.helper.handle(req)
        except Exception as e:      # a real fault: a short text to the caller, the detail to the journal
            print("fusionvoice-helper: ERROR", req.get("op"), type(e).__name__, e, file=sys.stderr, flush=True)
            return self.answer(500, {"ok": False, "error": f"helper error ({type(e).__name__})"})
        if req.get("op") in Helper.WRITE:
            print("fusionvoice-helper:", req.get("op"), "by", str(req.get("who", "?"))[:40], "ok" if out.get("ok") else "REFUSED",
                  file=sys.stderr, flush=True)
        self.answer(200, out)


def serve(helper, path, group=None):
    class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
        daemon_threads = True

    if os.path.exists(path):
        os.remove(path)
    old = os.umask(0o117)                       # the socket is born 0660
    try:
        srv = Server(path, Handler)
    finally:
        os.umask(old)
    if group:
        shutil.chown(path, group=group)
    srv.helper = helper
    print("fusionvoice-helper: listening on", path, file=sys.stderr, flush=True)
    srv.serve_forever()


def main():
    ap = argparse.ArgumentParser(prog="fusionvoice.server")
    ap.add_argument("--socket", default="/run/fusionvoice/helper.sock")
    ap.add_argument("--state", default="/var/lib/fusionvoice/state.json")
    ap.add_argument("--gen-dir", default="/etc/asterisk/fusionvoice")
    ap.add_argument("--group")
    ap.add_argument("--transfer-dir", default="/var/lib/fusionvoice-transfer")
    ap.add_argument("--voicemail-dir", default="/var/spool/asterisk/voicemail")
    a = ap.parse_args()
    serve(Helper(a.state, a.gen_dir, vm_dir=a.voicemail_dir, transfer_dir=a.transfer_dir), a.socket, a.group)


if __name__ == "__main__":
    main()
