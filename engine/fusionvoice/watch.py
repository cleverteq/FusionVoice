"""fusionvoice.watch - what the web service does on its own: backups on a schedule, and telling somebody when something is wrong.

Everything it keeps is in the web service's private folder. A backup made while nobody is there needs its password to be stored: it protects the
copies that leave the box (the box itself holds the same data anyway). Stored passwords and tokens are never sent back to the page.
"""
import base64
import json
import os
import re
import shutil
import smtplib
import socket
import ssl
import sys
import threading
import time
import urllib.request
from email.message import EmailMessage

from . import backup as B

EVERY = ("off", "daily", "weekly")
SECURITY = ("starttls", "tls")                 # never a mail password without encryption
NAME_RE = re.compile(r"fusionvoice-auto-[0-9]{8}-[0-9]{4}\.fvbk")
HOST_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]{0,200}")
MAIL_RE = re.compile(r"[^@\s,<>]{1,64}@[^@\s,<>]{1,190}")
TOKEN_RE = re.compile(r"[0-9]{5,15}:[A-Za-z0-9_-]{20,80}")
CHAT_RE = re.compile(r"-?[0-9]{3,20}|@[A-Za-z0-9_]{4,40}")
CONFIRM = 300                                  # seconds a problem must last before anybody is told
RETRY = 3600                                   # after a failed backup
MAIL_TRIES = 30                                # a voice message that cannot be sent: about half an hour, one try a minute
KINDS = ("engine", "line", "disk", "backup", "update", "phones")

DEFAULTS = {
    "backup": {"every": "off", "hour": 2, "keep": 7, "passphrase": "", "settings_only": False},
    "alerts": {"engine": True, "line": True, "disk": True, "backup": True, "update": True, "phones": False,
               "email": {"on": False, "host": "", "port": 587, "security": "starttls", "user": "", "password": "", "sender": "", "to": ""},
               "telegram": {"on": False, "token": "", "chat": ""}},
}


class WatchError(Exception):
    pass


def _number(value, low, high, what):
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise WatchError(f"{what}: a number from {low} to {high}.")
    return value


def _text(value, what, limit=200):
    value = str(value or "").strip()
    if len(value) > limit or any(ord(c) < 32 for c in value):
        raise WatchError(f"{what} is too long or holds a line break.")
    return value


def clean_backup(old, new):
    """the schedule as asked on the page -> what is stored"""
    every = new.get("every", old["every"])
    if every not in EVERY:
        raise WatchError("Choose off, every day or every week.")
    secret = str(new.get("passphrase") or "") or old["passphrase"]
    if new.get("passphrase"):
        try:
            B.check_passphrase(secret)
        except B.BackupError as e:
            raise WatchError(str(e))
    if every != "off" and not secret:
        raise WatchError("Choose a password for the backup files.")
    return {"every": every, "hour": _number(new.get("hour", old["hour"]), 0, 23, "Hour"), "keep": _number(new.get("keep", old["keep"]), 1, 30, "Number to keep"),
            "passphrase": secret, "settings_only": new.get("settings_only", old["settings_only"]) is True}


def clean_alerts(old, new):
    out = {k: new.get(k, old[k]) is True for k in KINDS}
    mail, was = dict(old["email"]), old["email"]
    asked = new.get("email")
    if isinstance(asked, dict):
        mail = {"on": asked.get("on") is True, "host": _text(asked.get("host"), "Mail server"), "port": _number(asked.get("port", 587), 1, 65535, "Mail port"),
                "security": asked.get("security", "starttls"), "user": _text(asked.get("user"), "Mail user name"),
                "sender": _text(asked.get("sender"), "Sender address"), "to": _text(asked.get("to"), "Your address", 400)}
        if mail["security"] not in SECURITY:
            raise WatchError("Choose how the mail connection is protected.")
        password = str(asked.get("password") or "")
        if len(password) > 200:
            raise WatchError("The mail password is too long.")
        # the stored password is kept only for the same server: otherwise it would be sent to a different one
        mail["password"] = password or (was["password"] if was["host"] == mail["host"] and was["user"] == mail["user"] else "")
        if mail["on"]:
            if not HOST_RE.fullmatch(mail["host"]):
                raise WatchError("Mail server: a name like smtp.example.com.")
            if not MAIL_RE.fullmatch(mail["sender"]):
                raise WatchError("Sender address: an e-mail address.")
            to = [x.strip() for x in mail["to"].split(",") if x.strip()]
            if not 1 <= len(to) <= 5 or not all(MAIL_RE.fullmatch(x) for x in to):
                raise WatchError("Your address: one to five e-mail addresses, separated by commas.")
    out["email"] = mail
    telegram, asked = dict(old["telegram"]), new.get("telegram")
    if isinstance(asked, dict):
        token = str(asked.get("token") or "").strip() or old["telegram"]["token"]
        telegram = {"on": asked.get("on") is True, "token": token, "chat": _text(asked.get("chat"), "Chat number", 60)}
        if telegram["on"] and (not TOKEN_RE.fullmatch(token) or not CHAT_RE.fullmatch(telegram["chat"])):
            raise WatchError("Telegram needs the bot token from BotFather and your chat number.")
    out["telegram"] = telegram
    return out


def send_email(cfg, subject, body):
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = cfg["sender"], cfg["to"], subject
    msg.set_content(body)
    _deliver(cfg, msg)


def _deliver(cfg, msg):
    context = ssl.create_default_context()
    if cfg["security"] == "tls":
        server = smtplib.SMTP_SSL(cfg["host"], cfg["port"], timeout=20, context=context)
    else:
        server = smtplib.SMTP(cfg["host"], cfg["port"], timeout=20)
    with server:
        if cfg["security"] == "starttls":
            server.starttls(context=context)
        if cfg["user"]:
            server.login(cfg["user"], cfg["password"])
        server.send_message(msg)


def send_voicemail(cfg, to, subject, body, audio):
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = cfg["sender"], to, subject
    msg.set_content(body)
    msg.add_attachment(audio, maintype="audio", subtype="wav", filename="voicemail.wav")
    _deliver(cfg, msg)


def send_telegram(cfg, subject, body):
    request = urllib.request.Request(f"https://api.telegram.org/bot{cfg['token']}/sendMessage",
                                     data=json.dumps({"chat_id": cfg["chat"], "text": body}).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=20) as r:
        r.read(4096)


def due(cfg, state, now):
    """is a scheduled backup to be made now?"""
    if cfg["every"] == "off":
        return False
    if state.get("backup_ok") is False:
        return now - state.get("backup_try", 0) >= RETRY
    t = time.localtime(now)
    slot = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, cfg["hour"], 0, 0, 0, 0, -1))
    if slot > now:
        slot -= 86400
    last = state.get("backup_try", 0)
    if last >= slot:
        return False
    return cfg["every"] == "daily" or now - last >= 6.5 * 86400


class Watch:
    def __init__(self, app, clock=time.time, senders=None, disk=shutil.disk_usage):
        self.app, self.clock, self.disk = app, clock, disk
        self.senders = senders or {"email": send_email, "telegram": send_telegram, "voicemail": send_voicemail}
        self.config_path = os.path.join(app.data_dir, "watch.json")
        self.state_path = os.path.join(app.data_dir, "watch-state.json")
        self.folder = os.path.join(app.data_dir, "backups")
        self.lock = threading.RLock()

    # ---------------------------------------------------------------- what is stored
    def _read(self, path):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write(self, path, data):
        tmp = path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, path)

    def config(self):
        stored = self._read(self.config_path)
        backup = {**DEFAULTS["backup"], **stored.get("backup", {})}
        alerts = {**DEFAULTS["alerts"], **stored.get("alerts", {})}
        for channel in ("email", "telegram"):
            alerts[channel] = {**DEFAULTS["alerts"][channel], **alerts.get(channel, {})}
        return {"backup": backup, "alerts": alerts}

    def state(self):
        return self._read(self.state_path)

    def set(self, section, values):
        if section not in ("backup", "alerts") or not isinstance(values, dict):
            raise WatchError("Nothing to save.")
        with self.lock:
            cfg = self.config()
            cfg[section] = (clean_backup if section == "backup" else clean_alerts)(cfg[section], values)
            self._write(self.config_path, cfg)

    def files(self):
        try:
            names = sorted((n for n in os.listdir(self.folder) if NAME_RE.fullmatch(n)), reverse=True)
        except FileNotFoundError:
            return []
        return [{"name": n, "size": os.path.getsize(os.path.join(self.folder, n))} for n in names]

    def view(self):
        """for the page: everything except the stored secrets"""
        cfg, state = self.config(), self.state()
        backup = dict(cfg["backup"])
        backup["has_passphrase"] = bool(backup.pop("passphrase"))
        alerts = json.loads(json.dumps(cfg["alerts"]))
        alerts["email"]["has_password"] = bool(alerts["email"].pop("password"))
        alerts["telegram"]["has_token"] = bool(alerts["telegram"].pop("token"))
        return {"backup": backup, "alerts": alerts, "files": self.files(), "last": state.get("backup_done", 0), "error": state.get("backup_error", ""),
                "active": self.active_texts(), "history": state.get("history", [])[-50:][::-1], "box_time": time.strftime("%H:%M", time.localtime(self.clock()))}

    # ---------------------------------------------------------------- backups
    def run_backup(self):
        """-> "" when a backup was made, otherwise why not"""
        cfg = self.config()["backup"]
        if not cfg["passphrase"]:
            return "Choose a password for the backup files first."
        if not self.app.busy.acquire(blocking=False):
            return "A backup or restore is already running."
        error = ""
        try:
            now = self.clock()
            os.makedirs(self.folder, mode=0o700, exist_ok=True)
            work = os.path.join(self.app.data_dir, "watch-work")
            shutil.rmtree(work, ignore_errors=True)
            os.makedirs(work, mode=0o700)
            try:
                out = os.path.join(work, "backup.fvbk")
                B.create(self.app.helper, self.app.auth.users_path, work, self.app.transfer, cfg["passphrase"], out, settings_only=cfg["settings_only"])
                os.replace(out, os.path.join(self.folder, time.strftime("fusionvoice-auto-%Y%m%d-%H%M.fvbk", time.localtime(now))))
                for old in B.surplus([f["name"] for f in self.files()], cfg["keep"]):
                    os.remove(os.path.join(self.folder, old))
            except (B.BackupError, OSError) as e:
                error = str(e)[:200]
            finally:
                shutil.rmtree(work, ignore_errors=True)
            with self.lock:
                state = self.state()
                state.update({"backup_try": now, "backup_ok": not error, "backup_error": error})
                if not error:
                    state["backup_done"] = now
                self._write(self.state_path, state)
        finally:
            self.app.busy.release()
        return error

    # ---------------------------------------------------------------- alerts
    def problems(self, keep):
        """what is wrong now -> {key: (kind, text)}; `keep` are the problems known before (kept while the engine cannot be asked)"""
        out = {}
        status = self.app.helper({"op": "status"})
        if not status.get("ok") or not status.get("asterisk", {}).get("up"):
            out["engine"] = ("engine", "The phone system is not running.")
            out.update({k: (v["kind"], v["text"]) for k, v in keep.items() if v["kind"] in ("line", "phones")})
        else:
            for t in status.get("trunks", []):
                if t.get("enabled") and (not t.get("reachable") or t.get("registration") not in (None, "", "Registered")):
                    out["line:" + t["id"]] = ("line", f"The outside line \"{t.get('name', t['id'])}\" is not working.")
            phones = status.get("phones", {})
            if phones.get("registered", 0) < phones.get("total", 0):
                out["phones"] = ("phones", "Some phones are not connected.")
        usage = self.disk(self.app.data_dir)
        if usage.free < max(usage.total * 0.10, 300 * 1024 * 1024):
            out["disk"] = ("disk", "The disk of the box is almost full.")
        if self.config()["backup"]["every"] != "off" and self.state().get("backup_ok") is False:
            out["backup"] = ("backup", "The automatic backup failed: " + self.state().get("backup_error", "")[:150])
        update = self.app.helper({"op": "update.status"}).get("update", {})
        if update.get("state") == "failed":
            out["update"] = ("update", "An update did not install.")
        return out

    def notify(self, text):
        """tell everybody who asked to be told; -> list of channels that did not work"""
        cfg = self.config()["alerts"]
        failed = []
        for name in ("email", "telegram"):
            if not cfg[name]["on"]:
                continue
            try:
                self.senders[name](cfg[name], "FusionVoice: " + text[:120], f"{text}\n\nBox: {socket.gethostname()}")
            except Exception as e:                  # the kind of error only: an address may hold a token
                failed.append(f"{name} ({type(e).__name__})")
        return failed

    def check(self):
        with self.lock:
            now, state = self.clock(), self.state()
            active, history = state.get("active", {}), state.get("history", [])
        cfg = self.config()["alerts"]
        found = self.problems(active)
        send = []
        for key, (kind, text) in found.items():
            entry = active.setdefault(key, {"kind": kind, "text": text, "since": now, "told": False})
            entry["text"] = text
            if not entry["told"] and now - entry["since"] >= CONFIRM:
                entry["told"] = True
                if cfg[kind]:
                    send.append(text)
        for key in [k for k in active if k not in found]:
            entry = active.pop(key)
            if entry["told"] and cfg[entry["kind"]]:
                send.append("Fixed: " + entry["text"])
        for text in send:
            history.append({"ts": int(now), "text": text})
            failed = self.notify(text)
            if failed:
                history.append({"ts": int(now), "text": "Could not send it by " + ", ".join(failed) + "."})
        with self.lock:
            state = self.state()
            state.update({"active": active, "history": history[-100:]})
            self._write(self.state_path, state)
        return send

    def active_texts(self):
        now = self.clock()
        return [e["text"] for e in self.state().get("active", {}).values() if now - e["since"] >= CONFIRM]

    def test_send(self):
        cfg = self.config()["alerts"]
        if not (cfg["email"]["on"] or cfg["telegram"]["on"]):
            raise WatchError("Switch on e-mail or Telegram and save first.")
        failed = self.notify("This is a test message. Alerts will arrive like this.")
        if failed:
            raise WatchError("Could not send by " + ", ".join(failed) + ". Check the details.")

    # ---------------------------------------------------------------- voicemail by e-mail
    def forward_voicemail(self):
        """each new voice message of a phone with an address goes to that address, with the recording. It stays on the box too."""
        with self.lock:
            sent = self.state().get("vm_mail", {})
        phones = {e["ext"]: e for e in self.app.helper({"op": "get"}).get("extensions", [])
                  if e.get("enabled") and e.get("voicemail") and e.get("email")}
        mail = self.config()["alerts"]["email"]
        ready = bool(HOST_RE.fullmatch(mail["host"]) and MAIL_RE.fullmatch(mail["sender"]))
        if not phones or not ready:
            if sent and not phones:
                self._keep_voicemail_state({}, [])
            return 0
        reply = self.app.helper({"op": "voicemail.list"})
        if not reply.get("ok"):
            return 0
        now, notes, count, out = self.clock(), [], 0, {}
        for ext, phone in phones.items():
            box = sent.get(ext)
            if not box or box.get("to") != phone["email"]:        # a new address gets only what arrives from now on
                box = {"to": phone["email"], "since": int(now), "done": [], "failed": {}}
            here = {}
            for m in reply.get("messages", []):
                if m["box"] == ext:
                    here[f"{m['time']}-{m['from']}-{m['seconds']}"] = m
            for key, m in here.items():
                if m["time"] < box["since"] - 60 or key in box["done"]:
                    continue
                audio = self.app.helper({"op": "voicemail.audio", "box": ext, "folder": m["folder"], "msg": m["msg"], "time": str(m["time"])})
                if not audio.get("ok"):
                    continue                       # moved while we looked: next time
                who = m["from"] or "an unknown number"
                text = (f"A voice message for phone {ext} ({phone['name']}).\n\nFrom: {who}\n"
                        f"When: {time.strftime('%Y-%m-%d %H:%M', time.localtime(m['time']))}\nLength: {m['seconds']} seconds\n\n"
                        "The message also stays on the box.")
                try:
                    self.senders["voicemail"](mail, phone["email"], f"New voicemail for {phone['name']} from {who}", text, base64.b64decode(audio["data"]))
                    box["done"].append(key)
                    count += 1
                except Exception as e:             # tried again at the next look, for about half an hour
                    tries = box["failed"].get(key, 0) + 1
                    box["failed"][key] = tries
                    if tries == 1:
                        notes.append(f"Could not e-mail a voice message of phone {ext} ({type(e).__name__}).")
                    if tries >= MAIL_TRIES:
                        box["done"].append(key)
                        notes.append(f"Gave up e-mailing a voice message of phone {ext}. It is still on the box.")
            box["done"] = [k for k in box["done"] if k in here]
            box["failed"] = {k: v for k, v in box["failed"].items() if k in here and k not in box["done"]}
            out[ext] = box
        self._keep_voicemail_state(out, notes)
        return count

    def _keep_voicemail_state(self, boxes, notes):
        with self.lock:
            state = self.state()
            state["vm_mail"] = boxes
            if notes:
                state["history"] = (state.get("history", []) + [{"ts": int(self.clock()), "text": t} for t in notes])[-100:]
            self._write(self.state_path, state)

    # ---------------------------------------------------------------- running
    def tick(self):
        if due(self.config()["backup"], self.state(), self.clock()) and os.path.exists(self.app.auth.users_path):
            self.run_backup()
        self.check()
        self.forward_voicemail()

    def start(self):
        def loop():
            while True:
                time.sleep(60)
                try:
                    self.tick()
                except Exception as e:              # one bad reading must not stop the next ones
                    print(f"fusionvoice-web: watch: {type(e).__name__}: {e}", file=sys.stderr, flush=True)

        threading.Thread(target=loop, daemon=True, name="watch").start()
