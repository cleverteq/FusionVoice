"""fusionvoice.web - the web page's server. It holds the logins; every phone-system action is asked of the helper over its Unix socket.

    python3 -m fusionvoice.web --data /var/lib/fusionvoice-web --socket /run/fusionvoice/helper.sock --cert cert.pem --key key.pem --listen 0.0.0.0:8443
Plain HTTP (--insecure-http) is accepted on 127.0.0.1 only, for tests.
"""
import argparse
import base64
import http.client
import json
import os
import secrets
import shutil
import socket
import ssl
import sys
import threading
import time
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from . import backup as B
from . import watch as W
from .helper import Helper
from .webauth import Auth, AuthError, generate_password

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
FILES = {"/": ("index.html", "text/html; charset=utf-8"), "/app.js": ("app.js", "text/javascript; charset=utf-8"),
         "/app.css": ("app.css", "text/css; charset=utf-8"), "/qr.js": ("qr.js", "text/javascript; charset=utf-8"),
         "/pages.js": ("pages.js", "text/javascript; charset=utf-8"),
         "/calls.js": ("calls.js", "text/javascript; charset=utf-8"),
         "/favicon.svg": ("favicon.svg", "image/svg+xml")}
CSP = "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; media-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
MAX_BODY = 64 * 1024
MAX_FIRMWARE = 201 * 1024 * 1024
CODE_ALWAYS = ("factory.reset", "update.previous", "update.source", "update.install", "update.os", "update.reboot", "wizard.apply", "ext.create", "ext.password", "ext.pin", "ext.delete", "voicemail.delete", "recordings.delete", "trunk.save", "trunk.delete", "outbound.save", "restart")


def needs_code(req):
    """a fresh two-factor code for everything that creates access, spends money, records calls, cuts calls or destroys recordings"""
    op = req.get("op")
    if op in CODE_ALWAYS:
        return True
    if op == "ext.update":
        return (req.get("outbound") is True or req.get("enabled") is True or req.get("record") is True or bool(req.get("email"))     # messages leave the box
                or "encrypted" in req)                                  # off weakens, on can cut a phone off
    if op == "inbound.save":
        return isinstance(req.get("rule"), dict) and bool(req["rule"].get("record"))        # any "on" value, as the rules read it
    if op == "queue.save":
        return isinstance(req.get("queue"), dict) and bool(req["queue"].get("record"))
    if op == "conf.save":
        return isinstance(req.get("conf"), dict) and bool(req["conf"].get("record"))
    if op == "settings.save":
        s = req.get("settings")
        return isinstance(s, dict) and (s.get("outbound_enabled") is True or bool(s.get("provider_nets")) or "encrypt_all" in s)     # money, the firewall, or phones cut off
    return False


def describe(req):
    """the audit line of a change: the operation and what it touched, never a password or secret"""
    parts = [str(req.get("op"))]
    if req.get("op") == "wizard.apply":
        return f"wizard.apply phones={len(req.get('phones') or [])}"
    for key in ("ext", "id", "number", "box", "msg", "file"):
        if req.get(key):
            parts.append(f"{key}={req[key]}")
    for key, sub in (("trunk", "id"), ("rule", "id"), ("group", "number"), ("queue", "number"), ("conf", "number"), ("schedule", "id"), ("ivr", "id")):
        if isinstance(req.get(key), dict):
            parts.append(f"{key}={req[key].get(sub)}")
    if isinstance(req.get("settings"), dict):
        parts.append("settings=" + ",".join(sorted(req["settings"])))
    return " ".join(parts)[:200]


def lan_address():
    """the address of this box on its own network ('' when it has none). Connecting a UDP socket sends nothing."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 9))
            ip = s.getsockname()[0]
    except OSError:
        return ""
    return "" if ip.startswith("127.") or ip == "0.0.0.0" else ip


class HelperClient:
    def __init__(self, path):
        self.path = path

    def __call__(self, req):
        limit = 1800 if str(req.get("op", "")).startswith("backup.") else 120        # voice messages can be large
        conn = http.client.HTTPConnection("local", timeout=limit)
        try:
            conn.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            conn.sock.settimeout(limit)
            conn.sock.connect(self.path)
            conn.request("POST", "/api", json.dumps(req), {"Content-Type": "application/json"})
            return json.loads(conn.getresponse().read())
        except (OSError, ValueError, http.client.HTTPException) as e:
            return {"ok": False, "error": f"The control helper does not answer ({type(e).__name__})."}
        finally:
            conn.close()


class App:
    def __init__(self, data_dir, helper, secure=True, transfer="/var/lib/fusionvoice-transfer"):
        self.auth, self.helper, self.secure = Auth(data_dir), helper, secure
        self.data_dir, self.transfer = data_dir, transfer
        self.busy = threading.Lock()                    # one backup or restore at a time
        self.watch = W.Watch(self)                      # scheduled backups and alerts
        self.ca_file = ""


class Handler(BaseHTTPRequestHandler):
    server_version = "fusionvoice"
    sys_version = ""
    timeout = 30

    def log_message(self, *a):
        pass

    @property
    def app(self):
        return self.server.app

    def send(self, code, body, ctype="application/json", cookie=None, extra_headers=None):
        if not isinstance(body, bytes):
            body = json.dumps(body, separators=(",", ":")).encode()
        self.send_response(code)
        headers = [("Content-Type", ctype), ("Content-Length", str(len(body))), ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
                   ("Referrer-Policy", "no-referrer"), ("Content-Security-Policy", CSP), ("X-Frame-Options", "DENY")]
        if extra_headers:
            headers += list(extra_headers)
        if cookie is not None:
            age = "" if cookie else "; Max-Age=0"
            headers.append(("Set-Cookie", f"fv={cookie}; Path=/; HttpOnly; SameSite=Strict{'; Secure' if self.app.secure else ''}{age}"))
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def sid(self):
        try:
            morsel = SimpleCookie(self.headers.get("Cookie", "")).get("fv")
        except CookieError:
            return ""
        return morsel.value if morsel else ""

    def fail(self, code, text, **extra):
        self.send(code, {"ok": False, "error": text, **extra})

    def send_recording(self, fname, piece, download):
        """a long recording comes from the helper in pieces and goes out as one file"""
        size, sent = piece["size"], 0
        headers = [("Content-Type", "audio/wav"), ("Content-Length", str(size)), ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
                   ("Referrer-Policy", "no-referrer"), ("Content-Security-Policy", CSP), ("X-Frame-Options", "DENY")]
        if download:
            headers.append(("Content-Disposition", f'attachment; filename="{os.path.basename(fname)}"'))
        self.send_response(200)
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        while self.command != "HEAD" and sent < size:
            data = base64.b64decode(piece.get("data", ""))[:size - sent]
            if not data:
                break
            self.wfile.write(data)
            sent += len(data)
            if sent < size:
                piece = self.app.helper({"op": "recordings.audio", "file": fname, "offset": sent})
        if sent < size:
            self.close_connection = True

    # ---------------------------------------------------------------- reading
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path in FILES:
            name, ctype = FILES[url.path]
            with open(os.path.join(STATIC, name), "rb") as f:
                return self.send(200, f.read(), ctype)
        sess = self.app.auth.session(self.sid())
        if url.path == "/api/me":
            if not sess:
                return self.send(200, {"ok": True, "user": None, "first_run": not self.app.auth.users()})
            user = self.app.auth.users().get(sess["user"], {})
            return self.send(200, {"ok": True, "user": sess["user"], "role": user.get("role"), "csrf": sess["csrf"], "todo": self.app.auth.limited(sess["user"])})
        if not url.path.startswith("/api/"):
            return self.send(404, b"not found", "text/plain")
        if not sess:
            return self.fail(401, "Please log in.")
        if self.app.auth.limited(sess["user"]):
            return self.fail(403, "Finish setting up your account first.")
        admin = self.app.auth.users()[sess["user"]]["role"] == "admin"
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        ops = {"/api/config": "get", "/api/status": "status", "/api/calls": "calls", "/api/active": "active", "/api/log": "log"}
        if url.path in ("/api/log", "/api/audit", "/api/users", "/api/voicemail", "/api/voicemail/audio", "/api/recordings", "/api/recordings/audio", "/api/ivr/sound", "/api/update", "/api/watch") and not admin:
            return self.fail(403, "Only an administrator may see this.")
        if url.path == "/api/audit":
            return self.send(200, {"ok": True, "rows": self.app.auth.audit_rows(100)})
        if url.path == "/api/users":
            return self.send(200, {"ok": True, "users": self.app.auth.listing()})
        if url.path == "/api/update":
            return self.send(200, self.app.helper({"op": "update.status"}))
        if url.path == "/api/ca.crt":            # the box's certificate authority, for phone apps; it holds no secret
            try:
                with open(self.app.ca_file, "rb") as f:
                    return self.send(200, f.read(), "application/x-x509-ca-cert", extra_headers=[("Content-Disposition", 'attachment; filename="fusionvoice-ca.crt"')])
            except OSError:
                return self.fail(404, "This box has no certificate of its own.")
        if url.path == "/api/watch":
            return self.send(200, {"ok": True, **self.app.watch.view()})
        if url.path == "/api/voicemail":
            return self.send(200, self.app.helper({"op": "voicemail.list"}))
        if url.path == "/api/voicemail/audio":
            out = self.app.helper({"op": "voicemail.audio", **{k: query.get(k, "") for k in ("box", "folder", "msg", "time")}})
            if not out.get("ok"):
                return self.send(404, out)
            self.app.auth.audit(sess["user"], self.client_address[0], f"voicemail played box={query.get('box', '')[:8]}")
            return self.send(200, base64.b64decode(out["data"]), "audio/wav")
        if url.path == "/api/recordings":
            return self.send(200, self.app.helper({"op": "recordings.list"}))
        if url.path == "/api/recordings/audio":
            fname = query.get("file", "")
            out = self.app.helper({"op": "recordings.audio", "file": fname})
            if not out.get("ok"):
                return self.send(404, out)
            self.app.auth.audit(sess["user"], self.client_address[0], f"recording played file={fname[:60]}")
            return self.send_recording(fname, out, query.get("download") == "1")
        if url.path == "/api/ivr/sound":
            out = self.app.helper({"op": "ivr.sound.get", "id": query.get("id", "")})
            if not out.get("ok"):
                return self.send(404, out)
            return self.send(200, base64.b64decode(out["data"]), "audio/wav")
        if url.path in ops:
            req = {"op": ops[url.path]}
            for key in ("limit", "lines"):
                if query.get(key, "").isdigit():
                    req[key] = int(query[key])
            if req["op"] == "log":
                self.app.auth.audit(sess["user"], self.client_address[0], "log viewed")
            out = self.app.helper(req)
            if req["op"] == "status" and out.get("ok"):
                out["alerts"] = self.app.watch.active_texts()
            if req["op"] == "get" and out.get("ok"):
                out["box"] = lan_address()          # what phones use when the page was opened on the box itself
                if not admin:                       # "only look" users do not learn a room's PIN
                    for cf in out.get("conferences", []):
                        cf["pin"] = "set" if cf.get("pin") else ""
                    for e in out.get("extensions", []):
                        e.pop("email", None)
            return self.send(200, out)
        self.send(404, {"ok": False, "error": "not found"})

    # ---------------------------------------------------------------- changing
    def body(self):
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if not 0 < n <= MAX_BODY or self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                return None
            data = json.loads(self.rfile.read(n).decode("utf-8"))
            return data if isinstance(data, dict) else None
        except (ValueError, UnicodeDecodeError):
            return None

    def watch_change(self, path, data, sess, ip):
        """scheduled backups and alerts. Where backups and messages go, and the stored secrets, need a fresh code."""
        auth, watch, user = self.app.auth, self.app.watch, sess["user"]
        try:
            if path == "/api/watch/test":
                watch.test_send()
                return self.send(200, {"ok": True})
            if path == "/api/watch/run":
                error = watch.run_backup()
                auth.audit(user, ip, "backup made now" + (" failed: " + error if error else ""))
                return self.fail(400, error) if error else self.send(200, {"ok": True})
            if path not in ("/api/watch", "/api/watch/download"):
                return self.send(404, {"ok": False, "error": "not found"})
            code = data.get("code")
            if not code:
                return self.fail(403, "A two-factor code is needed.", need_code=True)
            auth.step_up(ip, user, code)
            if path == "/api/watch":
                watch.set(data.get("section"), data.get("values"))
                auth.audit(user, ip, f"{str(data.get('section'))[:10]} settings saved")
                return self.send(200, {"ok": True})
            name = str(data.get("name", ""))
            full = os.path.join(watch.folder, name)
            if not W.NAME_RE.fullmatch(name) or not os.path.isfile(full):
                return self.fail(404, "That backup is not there any more.")
            with open(full, "rb") as f:
                content = f.read()
            auth.audit(user, ip, f"stored backup downloaded {name}")
            return self.send(200, content, "application/octet-stream", extra_headers=[("Content-Disposition", f'attachment; filename="{name}"')])
        except W.WatchError as e:
            return self.fail(400, str(e))

    def work_folder(self):
        """a private folder for one backup or restore; whatever an interrupted one left behind is removed first"""
        work = os.path.join(self.app.data_dir, "backup-work")
        shutil.rmtree(work, ignore_errors=True)
        os.makedirs(work, mode=0o700)
        return work

    def send_backup(self, data, sess, ip):
        auth, user = self.app.auth, sess["user"]
        if not self.app.busy.acquire(blocking=False):
            return self.fail(409, "A backup or restore is already running.")
        work = None
        try:
            B.check_passphrase(data.get("passphrase"))
            if not data.get("code"):
                return self.fail(403, "A two-factor code is needed.", need_code=True)
            auth.step_up(ip, user, data.get("code"))
            work = self.work_folder()
            out = os.path.join(work, "backup.fvbk")
            only = data.get("settings_only") is True
            B.create(self.app.helper, auth.users_path, work, self.app.transfer, data["passphrase"], out, settings_only=only)
            auth.audit(user, ip, "backup downloaded (settings only)" if only else "backup downloaded")
            self.send_response(200)
            name = ("fusionvoice-settings-" if only else "fusionvoice-backup-") + time.strftime("%Y%m%d-%H%M") + ".fvbk"
            for k, v in (("Content-Type", "application/octet-stream"), ("Content-Length", str(os.path.getsize(out))), ("Cache-Control", "no-store"),
                         ("Content-Disposition", f'attachment; filename="{name}"'), ("X-Content-Type-Options", "nosniff")):
                self.send_header(k, v)
            self.end_headers()
            with open(out, "rb") as f:
                shutil.copyfileobj(f, self.wfile)
        except B.BackupError as e:
            return self.fail(400, str(e))
        finally:
            if work:
                shutil.rmtree(work, ignore_errors=True)
            self.app.busy.release()
        return None

    def receive_restore(self):
        """the body is the backup file itself; code and passphrase come in headers"""
        ip, auth = self.client_address[0], self.app.auth
        self.close_connection = True                      # a refused upload is not read: the connection ends with the answer
        sess = auth.session(self.sid())
        if not sess:
            return self.fail(401, "Please log in.")
        if self.headers.get("X-FV-CSRF") != sess["csrf"]:
            return self.fail(403, "This page is out of date. Reload it.")
        if auth.limited(sess["user"]) or auth.users()[sess["user"]]["role"] != "admin":
            return self.fail(403, "Only an administrator may restore a backup.")
        if not self.app.busy.acquire(blocking=False):
            return self.fail(409, "A backup or restore is already running.")
        work = None
        try:
            try:
                size = int(self.headers.get("Content-Length", "0"))
                passphrase = base64.b64decode(self.headers.get("X-FV-Passphrase", ""), validate=True).decode("utf-8")
            except (ValueError, UnicodeDecodeError):
                return self.fail(400, "bad request")
            if not 0 < size <= B.MAX_BACKUP:
                return self.fail(413, "The file is empty or too large.")
            code = self.headers.get("X-FV-Code", "")
            if not code:
                return self.fail(403, "A two-factor code is needed.", need_code=True)
            auth.step_up(ip, sess["user"], code)
            work = self.work_folder()
            if shutil.disk_usage(work).free < size * 4:
                return self.fail(400, "Not enough free space on the box to restore this file.")
            upload = os.path.join(work, "upload.fvbk")
            with open(upload, "wb") as f:
                left = size
                while left:
                    block = self.rfile.read(min(left, 1 << 16))
                    if not block:
                        return self.fail(400, "The upload was cut off.")
                    f.write(block)
                    left -= len(block)
            done = B.restore(self.app.helper, auth.replace_all, upload, work, self.app.transfer, passphrase)
            auth.audit(sess["user"], ip, "restored the backup of " + time.strftime("%Y-%m-%d %H:%M", time.localtime(done["created"])))
            return self.send(200, {"ok": True, **done})
        except (B.BackupError, AuthError) as e:
            return self.fail(400, str(e))
        finally:
            if work:
                shutil.rmtree(work, ignore_errors=True)
            self.app.busy.release()

    def receive_sound(self, mid):
        ip, auth = self.client_address[0], self.app.auth
        self.close_connection = True
        sess = auth.session(self.sid())
        if not sess:
            return self.fail(401, "Please log in.")
        if self.headers.get("X-FV-CSRF") != sess["csrf"]:
            return self.fail(403, "This page is out of date. Reload it.")
        if auth.limited(sess["user"]) or auth.users()[sess["user"]]["role"] != "admin":
            return self.fail(403, "Only an administrator may upload greetings.")
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return self.fail(400, "bad request")
        if not 44 < size <= B.MAX_SOUND:
            return self.fail(413, "Choose a .wav file under 5 MB.")
        name = secrets.token_hex(16)
        path = os.path.join(self.app.transfer, name + ".wav")
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
            with os.fdopen(fd, "wb") as f:
                left = size
                while left:
                    block = self.rfile.read(min(left, 1 << 16))
                    if not block:
                        return self.fail(400, "The upload was cut off.")
                    f.write(block)
                    left -= len(block)
            out = self.app.helper({"op": "ivr.sound", "id": mid, "name": name, "who": sess["user"]})
            auth.audit(sess["user"], ip, f"ivr sound {mid[:20]}" + (" done" if out.get("ok") else " refused: " + str(out.get("error"))))
            return self.send(200 if out.get("ok") else 400, out)
        finally:
            if os.path.exists(path):
                os.remove(path)

    def receive_firmware(self):
        ip, auth = self.client_address[0], self.app.auth
        self.close_connection = True
        sess = auth.session(self.sid())
        if not sess:
            return self.fail(401, "Please log in.")
        if self.headers.get("X-FV-CSRF") != sess["csrf"]:
            return self.fail(403, "This page is out of date. Reload it.")
        if auth.limited(sess["user"]) or auth.users()[sess["user"]]["role"] != "admin":
            return self.fail(403, "Only an administrator may install firmware.")
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return self.fail(400, "bad request")
        if not 0 < size <= MAX_FIRMWARE:
            return self.fail(413, "The firmware file is empty or too large.")
        code = self.headers.get("X-FV-Code", "")
        if not code:
            return self.fail(403, "A two-factor code is needed.", need_code=True)
        auth.step_up(ip, sess["user"], code)
        if shutil.disk_usage(self.app.transfer).free < size * 3:
            return self.fail(400, "Not enough free space on the box to install this firmware.")
        name = secrets.token_hex(16)
        path = os.path.join(self.app.transfer, name + ".fvfw")
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
            with os.fdopen(fd, "wb") as f:
                left = size
                while left:
                    block = self.rfile.read(min(left, 1 << 16))
                    if not block:
                        return self.fail(400, "The upload was cut off.")
                    f.write(block)
                    left -= len(block)
            older = self.headers.get("X-FV-Older") == "1"
            out = self.app.helper({"op": "update.upload", "name": name, "older": older, "who": sess["user"]})
            auth.audit(sess["user"], ip, "firmware uploaded" + (" done" if out.get("ok") else " refused: " + str(out.get("error"))))
            return self.send(200 if out.get("ok") else 400, out)
        except Exception:
            if os.path.exists(path):
                os.remove(path)
            raise

    def do_POST(self):
        parsed = urlsplit(self.path)
        if parsed.path == "/api/restore":
            return self.receive_restore()
        if parsed.path == "/api/update/upload":
            return self.receive_firmware()
        if parsed.path == "/api/ivr/sound":
            mid = parse_qs(parsed.query).get("id", [""])[0]
            return self.receive_sound(mid)
        data = self.body()
        if data is None:
            return self.fail(400, "bad request")
        path, ip, auth = urlsplit(self.path).path, self.client_address[0], self.app.auth
        try:
            if path == "/api/login":
                status, value = auth.login(ip, data.get("user"), data.get("password"), data.get("code"))
                if status == "ok":
                    return self.send(200, {"ok": True}, cookie=value)
                if status == "need_code":
                    return self.send(200, {"ok": True, "need_code": True})
                if status == "locked":
                    return self.fail(429, f"Too many wrong attempts. Wait {value} seconds.")
                return self.fail(403, "Wrong name, password or code.")
            if path == "/api/setup":
                return self.send(200, {"ok": True}, cookie=auth.setup(ip, data.get("token"), data.get("user"), data.get("password")))
            sess = auth.session(self.sid())
            if not sess:
                return self.fail(401, "Please log in.")
            if self.headers.get("X-FV-CSRF") != sess["csrf"]:
                return self.fail(403, "This page is out of date. Reload it.")
            return self.change(path, data, sess, ip)
        except AuthError as e:
            return self.fail(400, str(e))

    def change(self, path, data, sess, ip):
        auth, user = self.app.auth, sess["user"]
        if path == "/api/logout":
            auth.logout(self.sid())
            return self.send(200, {"ok": True}, cookie="")
        todo = auth.limited(user)
        if path == "/api/account/password":
            auth.change_password(user, data.get("old"), data.get("new"), keep_sid=self.sid())
            auth.audit(user, ip, "password changed")
            return self.send(200, {"ok": True})
        if path == "/api/account/totp-begin" and todo != "password":
            if todo != "two_factor":
                if not data.get("code"):
                    return self.fail(403, "A two-factor code is needed.", need_code=True)
                auth.step_up(ip, user, data.get("code"))        # replacing a working second factor needs the old one
            return self.send(200, {"ok": True, "secret": auth.totp_begin(sess)})
        if path == "/api/account/totp-confirm" and todo != "password":
            auth.totp_confirm(sess, data.get("code"))
            auth.audit(user, ip, "two-factor set up")
            return self.send(200, {"ok": True})
        if todo:
            return self.fail(403, "Finish setting up your account first.")
        if auth.users()[user]["role"] != "admin":
            return self.fail(403, "Only an administrator may change this.")
        if path == "/api/backup":
            return self.send_backup(data, sess, ip)
        if path.startswith("/api/watch"):
            return self.watch_change(path, data, sess, ip)
        if path == "/api/op":
            code = data.pop("code", "")
            if data.get("op") not in Helper.WRITE or str(data.get("op")).startswith("backup.") or data.get("op") == "update.upload":
                return self.fail(400, "unknown operation")
            if needs_code(data):
                if not code:
                    return self.fail(403, "A two-factor code is needed.", need_code=True)
                auth.step_up(ip, user, code)
            data["who"] = user
            out = self.app.helper(data)
            auth.audit(user, ip, describe(data) + (" done" if out.get("ok") else " refused: " + str(out.get("error"))))
            return self.send(200 if out.get("ok") else 400, out)
        if path == "/api/users":
            action, name = data.get("action"), data.get("name")
            if not data.get("code"):
                return self.fail(403, "A two-factor code is needed.", need_code=True)
            auth.step_up(ip, user, data.get("code"))
            out = {"ok": True}
            if action == "add":
                out["password"] = generate_password()
                auth.add_user(name, out["password"], data.get("role"))
            elif action == "delete":
                auth.delete_user(user, name)
            elif action == "reset" and name != user:
                out["password"] = auth.reset_user(name, generate_password(), two_factor=data.get("two_factor") is True)
            else:
                return self.fail(400, "unknown action")
            auth.audit(user, ip, f"user {action} {name}")
            return self.send(200, out)
        self.fail(404, "not found")


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64             # the default of 5 drops connections when a page asks for several things at once on a busy box

    def __init__(self, address, app, context=None):
        super().__init__(address, Handler)
        self.app, self.context = app, context

    def finish_request(self, request, client_address):
        if self.context:                      # the TLS handshake runs in the request's own thread, so a slow client blocks nobody
            request.settimeout(15)
            try:
                request = self.context.wrap_socket(request, server_side=True)
            except (OSError, ssl.SSLError):
                return
        try:
            super().finish_request(request, client_address)
        except (ConnectionError, TimeoutError, ssl.SSLError):
            pass


def main():
    ap = argparse.ArgumentParser(prog="fusionvoice.web")
    ap.add_argument("--data", default="/var/lib/fusionvoice-web")
    ap.add_argument("--socket", default="/run/fusionvoice/helper.sock")
    ap.add_argument("--listen", default="127.0.0.1:8443")
    ap.add_argument("--cert")
    ap.add_argument("--key")
    ap.add_argument("--insecure-http", action="store_true")
    ap.add_argument("--transfer-dir", default="/var/lib/fusionvoice-transfer")
    a = ap.parse_args()
    host, _, port = a.listen.rpartition(":")
    context = None
    if a.insecure_http:
        if host != "127.0.0.1":
            sys.exit("--insecure-http is only allowed on 127.0.0.1")
    else:
        if not (a.cert and a.key):
            sys.exit("--cert and --key are required")
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(a.cert, a.key)
    app = App(a.data, HelperClient(a.socket), secure=not a.insecure_http, transfer=a.transfer_dir)
    print(f"fusionvoice-web: listening on {host}:{port}", file=sys.stderr, flush=True)
    if a.cert:
        app.ca_file = os.path.join(os.path.dirname(a.cert), "ca.crt")
    server = Server((host, int(port)), app, context)
    app.watch.start()
    server.serve_forever()


if __name__ == "__main__":
    main()
