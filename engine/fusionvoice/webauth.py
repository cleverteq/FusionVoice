"""fusionvoice.webauth - accounts, two-factor, sessions, lock-out and the audit log of the web page. Standard library only.

Rules: no default account; passwords are stored as scrypt hashes; two-factor (TOTP) is required for every account; a code works once; wrong
attempts lock the address out for a growing time; the first administrator is created through a one-time set-up link made on the box itself.
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import struct
import threading
import time

ROLES = ("admin", "viewer")
NAME_RE = re.compile(r"[A-Za-z0-9_.-]{2,32}")
MIN_PASSWORD = 12
ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"
SETUP_MINUTES = 30
IDLE_SECONDS = 3600
SESSION_SECONDS = 12 * 3600
ADDRESS_TRIES = 5                 # wrong attempts from one address within ten minutes before it has to wait
ACCOUNT_TRIES = 20                # and for one account, from anywhere
HASHES_AT_ONCE = 3                # a password check takes 16 MB of memory: a small box cannot run many side by side


class AuthError(Exception):
    """safe to show to the user"""


def generate_password():
    return "-".join("".join(secrets.choice(ALPHABET) for _ in range(4)) for _ in range(4))


def hash_password(password, salt=None):
    salt = salt or os.urandom(16)
    h = hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32, maxmem=64 * 1024 * 1024)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(h).decode()


def verify_password(password, stored):
    try:
        alg, salt, _ = stored.split("$")
        return alg == "scrypt" and hmac.compare_digest(hash_password(password, base64.b64decode(salt)), stored)
    except (ValueError, TypeError):
        return False


_DUMMY = hash_password("timing-equaliser-not-a-password")


def totp_code(secret, step):
    key = base64.b32decode(secret + "=" * (-len(secret) % 8))
    mac = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    off = mac[-1] & 0x0F
    return str((struct.unpack(">I", mac[off:off + 4])[0] & 0x7FFFFFFF) % 1_000_000).zfill(6)


def totp_step(secret, code, now=None):
    """the 30-second step the code belongs to (one step of clock difference allowed), or None"""
    code = str(code or "").replace(" ", "")
    if not re.fullmatch(r"[0-9]{6}", code):
        return None
    step = int((time.time() if now is None else now) // 30)
    return next((s for s in (step, step - 1, step + 1) if hmac.compare_digest(totp_code(secret, s), code)), None)


def new_secret():
    return base64.b32encode(os.urandom(20)).decode().rstrip("=")


def _write_private(path, text):
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


class Auth:
    def __init__(self, directory):
        self.users_path = os.path.join(directory, "users.json")
        self.setup_path = os.path.join(directory, "setup.json")
        self.audit_path = os.path.join(directory, "audit.jsonl")
        self.lock = threading.RLock()
        self.sessions, self.failures, self.locked, self.used_step = {}, {}, {}, {}
        self.pending = {}                 # attempts being checked right now
        self.hashing = threading.BoundedSemaphore(HASHES_AT_ONCE)

    # ---------------------------------------------------------------- files
    def users(self):
        try:
            with open(self.users_path, encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            return {}          # a damaged file raises: it must never look like "no users yet" (that would open the set-up page)

    def _save(self, users):
        _write_private(self.users_path, json.dumps(users, indent=1))

    def audit(self, user, ip, what):
        line = json.dumps({"ts": int(time.time()), "user": str(user or "")[:40], "ip": ip, "what": str(what)[:300]})
        with self.lock:
            fd = os.open(self.audit_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as f:
                f.write(line + "\n")

    def audit_rows(self, limit=100):
        try:
            with open(self.audit_path, encoding="utf-8") as f:
                lines = f.readlines()[-limit:]
        except FileNotFoundError:
            return []
        return [json.loads(x) for x in reversed(lines) if x.strip().endswith("}")]

    # ---------------------------------------------------------------- lock-out
    @staticmethod
    def _keys(ip, name):
        """what an attempt counts against: the address, and the account when there is one. A name that does not exist is not kept."""
        return [(("address", ip), ADDRESS_TRIES)] + ([(("account", name), ACCOUNT_TRIES)] if name else [])

    def wait(self, ip, name=None):
        until = max(self.locked.get(key, 0) for key, _ in self._keys(ip, name))
        return max(0, int(until - time.time() + 0.999))

    def _recent(self, key, now):
        return [t for t in self.failures.get(key, []) if now - t < 600]

    def fail(self, ip, name=None):
        with self.lock:
            now = time.time()
            for key, limit in self._keys(ip, name):
                recent = self._recent(key, now) + [now]
                self.failures[key] = recent
                if len(recent) >= limit:
                    self.locked[key] = now + min(3600, 60 * 2 ** (len(recent) - limit))

    def _reserve(self, ip, name):
        """count an attempt BEFORE it is checked, so that many sent together cannot all slip past the limit -> seconds to wait, 0 = go"""
        with self.lock:
            wait = self.wait(ip, name)
            if wait:
                return wait
            now = time.time()
            for key, limit in self._keys(ip, name):
                running = self.pending.get(key, 0)
                if running and len(self._recent(key, now)) + running >= limit:
                    return 1
            for key, _ in self._keys(ip, name):
                self.pending[key] = self.pending.get(key, 0) + 1
            return 0

    def _release(self, ip, name):
        with self.lock:
            for key, _ in self._keys(ip, name):
                left = self.pending.get(key, 0) - 1
                if left > 0:
                    self.pending[key] = left
                else:
                    self.pending.pop(key, None)

    def _use_code(self, name, secret, code):
        with self.lock:
            step = totp_step(secret, code)
            if step is None or step <= self.used_step.get(name, 0):
                return False
            self.used_step[name] = step
            return True

    # ---------------------------------------------------------------- accounts
    def _check_new(self, users, name, password, role):
        if not isinstance(name, str) or not NAME_RE.fullmatch(name):
            raise AuthError("A user name is 2 to 32 letters, digits, dot, dash or underscore.")
        if name in users:
            raise AuthError("That user already exists.")
        if role not in ROLES:
            raise AuthError("The role is admin or viewer.")
        self.check_password_rule(password)

    @staticmethod
    def check_password_rule(password):
        if not isinstance(password, str) or not MIN_PASSWORD <= len(password) <= 200:
            raise AuthError(f"A password has at least {MIN_PASSWORD} characters.")

    def add_user(self, name, password, role, must_change=True):
        with self.lock:
            users = self.users()
            self._check_new(users, name, password, role)
            users[name] = {"hash": hash_password(password), "role": role, "totp": "", "must_change": must_change}
            self._save(users)

    def delete_user(self, actor, name):
        with self.lock:
            users = self.users()
            if name == actor:
                raise AuthError("You cannot delete your own account.")
            if name not in users:
                raise AuthError("That user does not exist.")
            del users[name]
            self._save(users)
            self.drop_sessions(name)

    def reset_user(self, name, password=None, two_factor=False):
        """new password (must be changed at the next login) and/or forget two-factor; -> the new password or None"""
        with self.lock:
            users = self.users()
            if name not in users:
                raise AuthError("That user does not exist.")
            new = None
            if password is None and not two_factor:
                raise AuthError("Nothing to reset.")
            if password:
                new = password
                users[name].update(hash=hash_password(password), must_change=True)
            if two_factor:
                users[name]["totp"] = ""
            self._save(users)
            self.drop_sessions(name)
            return new

    def change_password(self, name, old, new, keep_sid=None):
        with self.lock:
            users = self.users()
            if name not in users or not verify_password(str(old or ""), users[name]["hash"]):
                raise AuthError("The current password is wrong.")
            self.check_password_rule(new)
            if old == new:
                raise AuthError("Choose a password that differs from the current one.")
            users[name].update(hash=hash_password(new), must_change=False)
            self._save(users)
            self.drop_sessions(name, keep=keep_sid)

    def replace_all(self, users):
        """accounts from a backup: everybody is logged out"""
        with self.lock:
            self._save(users)
            self.sessions, self.used_step, self.failures, self.locked, self.pending = {}, {}, {}, {}, {}
            if os.path.exists(self.setup_path):
                os.remove(self.setup_path)

    def listing(self):
        return [{"name": n, "role": u["role"], "two_factor": bool(u["totp"]), "must_change": u["must_change"]} for n, u in sorted(self.users().items())]

    # ---------------------------------------------------------------- two-factor set-up
    def totp_begin(self, sess):
        sess["pending_totp"] = new_secret()
        return sess["pending_totp"]

    def totp_confirm(self, sess, code):
        secret = sess.get("pending_totp")
        if not secret or not self._use_code(sess["user"], secret, code):
            raise AuthError("That code is not right. Check the clock of the phone and try the next code.")
        with self.lock:
            users = self.users()
            users[sess["user"]]["totp"] = secret
            self._save(users)
        sess.pop("pending_totp")

    def limited(self, name):
        """what the account still has to do before it may use anything else: '' | 'password' | 'two_factor' | 'gone'"""
        u = self.users().get(name)
        if not u:
            return "gone"
        return "password" if u["must_change"] else ("" if u["totp"] else "two_factor")

    # ---------------------------------------------------------------- sessions
    def _new_session(self, name, ip):
        sid = secrets.token_urlsafe(32)
        now = time.time()
        with self.lock:
            self.sessions = {k: v for k, v in self.sessions.items() if now - v["seen"] < IDLE_SECONDS and now - v["created"] < SESSION_SECONDS}
            self.sessions[sid] = {"user": name, "csrf": secrets.token_urlsafe(24), "ip": ip, "created": now, "seen": now}
        return sid

    def login(self, ip, name, password, code=None):
        """-> ('ok', sid) | ('need_code', None) | ('bad', None) | ('locked', seconds)"""
        u = self.users().get(name) if isinstance(name, str) else None
        account = name if u else None
        wait = self._reserve(ip, account)
        if wait:
            return "locked", wait
        try:
            return self._check_login(ip, name, account, u, password, code)
        finally:
            self._release(ip, account)

    def _check_login(self, ip, name, account, u, password, code):
        with self.hashing:
            right = verify_password(str(password or ""), u["hash"] if u else _DUMMY)
        if not (right and u):
            self.fail(ip, account)
            self.audit(name, ip, "login failed")
            return "bad", None
        if u["totp"]:
            if not code:
                return "need_code", None
            if not self._use_code(name, u["totp"], code):
                self.fail(ip, account)
                self.audit(name, ip, "login failed (two-factor code)")
                return "bad", None
        # only this account is forgiven: signing in to one account must not give an address new guesses at another
        self.failures.pop(("account", name), None)
        self.audit(name, ip, "login")
        return "ok", self._new_session(name, ip)

    def step_up(self, ip, name, code):
        """a fresh code for a sensitive change"""
        with self.lock:                       # one code at a time, so that guesses cannot run side by side past the limit
            if self.wait(ip, name):
                raise AuthError("Too many wrong attempts. Wait a little.")
            u = self.users().get(name) or {}
            if not u.get("totp") or not self._use_code(name, u["totp"], code):
                self.fail(ip, name)
                self.audit(name, ip, "wrong or reused two-factor code")
                raise AuthError("Wrong or already used two-factor code. Wait for the next one.")

    def session(self, sid):
        with self.lock:
            s = self.sessions.get(sid or "")
            now = time.time()
            if not s or now - s["seen"] >= IDLE_SECONDS or now - s["created"] >= SESSION_SECONDS:
                self.sessions.pop(sid or "", None)
                return None
            s["seen"] = now
            return s

    def logout(self, sid):
        with self.lock:
            self.sessions.pop(sid or "", None)

    def drop_sessions(self, name, keep=None):
        with self.lock:
            for k in [k for k, v in self.sessions.items() if v["user"] == name and k != keep]:
                del self.sessions[k]

    # ---------------------------------------------------------------- first administrator
    def make_setup_token(self):
        if self.users():
            raise AuthError("An account already exists. Use the reset commands instead.")
        token = secrets.token_urlsafe(32)
        _write_private(self.setup_path, json.dumps({"sha256": hashlib.sha256(token.encode()).hexdigest(), "until": time.time() + SETUP_MINUTES * 60}))
        return token

    def setup_valid(self, token):
        try:
            with open(self.setup_path, encoding="utf-8") as f:
                d = json.load(f)
        except (FileNotFoundError, ValueError):
            return False
        return (not self.users() and time.time() < d.get("until", 0)
                and hmac.compare_digest(hashlib.sha256(str(token or "").encode()).hexdigest(), d.get("sha256", "")))

    def setup(self, ip, token, name, password):
        """create the first administrator; -> session id (two-factor set-up comes next, inside that session)"""
        with self.lock:
            if self.wait(ip) or not self.setup_valid(token):
                self.fail(ip)
                raise AuthError("The set-up link is not valid any more. Make a new one on the box.")
            self.add_user(name, password, "admin", must_change=False)
            os.remove(self.setup_path)
        self.audit(name, ip, "first administrator created")
        return self._new_session(name, ip)
