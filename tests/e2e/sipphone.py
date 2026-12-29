"""A very small SIP phone for tests (UDP, digest login, PCMU audio). Standard library only. Not a product: it speaks just enough to check a server."""
import hashlib
import queue
import random
import re
import socket
import struct
import threading
import time


def _md5(s):
    return hashlib.md5(s.encode()).hexdigest()


def _rnd(n=8):
    return "".join(random.choice("abcdef0123456789") for _ in range(n))


class Msg:
    def __init__(self, data, addr):
        self.addr = addr
        head, _, self.body = data.decode("utf-8", "replace").partition("\r\n\r\n")
        lines = head.split("\r\n")
        self.start = lines[0]
        self.headers = []
        for line in lines[1:]:
            k, _, v = line.partition(":")
            self.headers.append((k.strip().lower(), v.strip()))
        if self.start.startswith("SIP/2.0"):
            self.method, self.code = None, int(self.start.split()[1])
        else:
            self.method, self.code = self.start.split()[0], None

    def get(self, name, default=""):
        return next((v for k, v in self.headers if k == name), default)

    def all(self, name):
        return [v for k, v in self.headers if k == name]

    @property
    def cseq(self):
        n, m = self.get("cseq").split()
        return int(n), m


class Phone:
    def __init__(self, ip, server, user="", password="", port=0):
        self.ip, self.server, self.user, self.password = ip, server, user, password
        self.sip = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sip.bind((ip, port))
        self.port = self.sip.getsockname()[1]
        self.rtp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.rtp.bind((ip, 0))
        self.rtp.settimeout(0.02)
        self.inbox = queue.Queue()
        self.calls = {}                    # Call-ID -> Call
        self.invites = queue.Queue()
        self.alive = True
        self.notes = []                    # bodies of NOTIFY messages (message waiting)
        self.accounts = {}                 # user -> password: when set, this phone also plays a SIP provider that registrations are sent to
        self.registered = {}               # user -> contact, filled by a successful REGISTER
        threading.Thread(target=self._reader, daemon=True).start()

    def close(self):
        self.alive = False
        self.sip.close()
        self.rtp.close()

    # ---------------------------------------------------------------- plumbing
    def send(self, lines, body="", addr=None):
        if body:
            lines = lines + ["Content-Type: application/sdp"]
        data = "\r\n".join(lines + [f"Content-Length: {len(body)}", "", body]).encode()
        try:
            self.sip.sendto(data, addr or self.server)
        except OSError:
            if self.alive:            # a message arriving while the phone is being closed is not an error
                raise

    def reply(self, req, code, reason, to_tag="", extra=(), body=""):
        to = req.get("to")
        if to_tag and "tag=" not in to:
            to += ";tag=" + to_tag
        lines = [f"SIP/2.0 {code} {reason}"] + [f"Via: {v}" for v in req.all("via")]
        lines += [f"From: {req.get('from')}", f"To: {to}", f"Call-ID: {req.get('call-id')}", f"CSeq: {req.get('cseq')}", *extra]
        self.send(lines, body, req.addr)

    def _reader(self):
        while self.alive:
            try:
                data, addr = self.sip.recvfrom(65535)
            except OSError:
                return
            if not data.strip():
                continue
            m = Msg(data, addr)
            if m.method is None:
                self.inbox.put(m)
                continue
            call = self.calls.get(m.get("call-id"))
            if m.method == "REGISTER" and self.accounts:
                self._registrar(m)
            elif m.method == "NOTIFY":
                self.notes.append(m.body)
                self.reply(m, 200, "OK", _rnd())
            elif m.method == "OPTIONS":
                self.reply(m, 200, "OK", _rnd())
            elif m.method == "INVITE" and not call:
                call = Call(self, m.get("call-id"), m)
                self.calls[call.id] = call
                self.reply(m, 100, "Trying")       # a real phone answers at once; the server may only CANCEL after a provisional reply
                self.invites.put(call)
            elif m.method == "ACK" and call:
                call.acked.set()
            elif m.method == "BYE" and call:
                self.reply(m, 200, "OK")
                call.ended.set()
            elif m.method == "CANCEL" and call:
                self.reply(m, 200, "OK", call.local_tag)
                self.reply(call.invite, 487, "Request Terminated", call.local_tag)
                call.cancelled.set()

    def _registrar(self, m):
        head = m.get("authorization")
        p = {k.lower(): v.strip('"') for k, v in re.findall(r'(\w+)=("[^"]*"|[^,\s]+)', head)}
        user = p.get("username", "")
        if user in self.accounts:
            ha1, ha2 = _md5(f"{user}:{p.get('realm')}:{self.accounts[user]}"), _md5(f"REGISTER:{p.get('uri')}")
            parts = (ha1, p.get("nonce", ""), p.get("nc", ""), p.get("cnonce", ""), "auth", ha2) if p.get("qop") else (ha1, p.get("nonce", ""), ha2)
            if p.get("response") == _md5(":".join(parts)):
                self.registered[user] = m.get("contact")
                return self.reply(m, 200, "OK", _rnd(), [f"Contact: {m.get('contact')}", "Expires: 600"])
        self.reply(m, 401, "Unauthorized", _rnd(), [f'WWW-Authenticate: Digest realm="provider", nonce="{_rnd(16)}", qop="auth", algorithm=MD5'])

    def response(self, call_id, cseq, timeout):
        """the next response that belongs to this request, or None"""
        end, other = time.time() + timeout, []
        try:
            while time.time() < end:
                try:
                    m = self.inbox.get(timeout=0.1)
                except queue.Empty:
                    continue
                if m.get("call-id") == call_id and m.cseq == cseq:
                    return m
                other.append(m)
            return None
        finally:
            for m in other:
                self.inbox.put(m)

    def _auth(self, resp, method, uri):
        name = "Authorization" if resp.code == 401 else "Proxy-Authorization"
        ch = resp.get("www-authenticate" if resp.code == 401 else "proxy-authenticate")
        p = {k.lower(): v.strip('"') for k, v in re.findall(r'(\w+)=("[^"]*"|[^,\s]+)', ch)}
        ha1, ha2 = _md5(f"{self.user}:{p['realm']}:{self.password}"), _md5(f"{method}:{uri}")
        head = f'{name}: Digest username="{self.user}", realm="{p["realm"]}", nonce="{p["nonce"]}", uri="{uri}", algorithm=MD5'
        if "auth" in p.get("qop", ""):
            cn, nc = _rnd(), "00000001"
            head += f', qop=auth, nc={nc}, cnonce="{cn}", response="{_md5(":".join((ha1, p["nonce"], nc, cn, "auth", ha2)))}"'
        else:
            head += f', response="{_md5(":".join((ha1, p["nonce"], ha2)))}"'
        if "opaque" in p:
            head += f', opaque="{p["opaque"]}"'
        return head

    def sdp(self):
        port = self.rtp.getsockname()[1]
        return (f"v=0\r\no=- 1 1 IN IP4 {self.ip}\r\ns=test\r\nc=IN IP4 {self.ip}\r\nt=0 0\r\n"
                f"m=audio {port} RTP/AVP 0 101\r\na=rtpmap:0 PCMU/8000\r\na=rtpmap:101 telephone-event/8000\r\na=fmtp:101 0-16\r\na=sendrecv\r\n")

    # ---------------------------------------------------------------- actions
    def register(self, expires=120):
        """-> the final status code"""
        cid, tag, uri = _rnd(16), _rnd(), f"sip:{self.server[0]}:{self.server[1]}"
        auth, code = [], 0
        for cseq in (1, 2):
            self.send([f"REGISTER {uri} SIP/2.0", f"Via: SIP/2.0/UDP {self.ip}:{self.port};branch=z9hG4bK{_rnd()};rport", "Max-Forwards: 70",
                       f"From: <sip:{self.user}@{self.server[0]}>;tag={tag}", f"To: <sip:{self.user}@{self.server[0]}>", f"Call-ID: {cid}", f"CSeq: {cseq} REGISTER",
                       f"Contact: <sip:{self.user}@{self.ip}:{self.port}>", f"Expires: {expires}", *auth])
            r = self.response(cid, (cseq, "REGISTER"), 8)
            if not r:
                return 0
            code = r.code
            if code not in (401, 407):
                break
            auth = [self._auth(r, "REGISTER", uri)]
        return code

    def call(self, number, timeout=20, headers=()):
        """dial -> Call (call.code is the final status; 200 = answered)"""
        cid, tag, uri = _rnd(16), _rnd(), f"sip:{number}@{self.server[0]}:{self.server[1]}"
        call = Call(self, cid, None)
        call.local_tag = tag
        self.calls[cid] = call
        frm = f"<sip:{self.user or 'trunk'}@{self.server[0]}>;tag={tag}"
        to, auth, r = f"<{uri}>", [], None
        for cseq in (1, 2):
            branch = "z9hG4bK" + _rnd()
            via = f"Via: SIP/2.0/UDP {self.ip}:{self.port};branch={branch};rport"
            self.send([f"INVITE {uri} SIP/2.0", via, "Max-Forwards: 70", f"From: {frm}", f"To: {to}", f"Call-ID: {cid}", f"CSeq: {cseq} INVITE",
                       f"Contact: <sip:{self.user or 'trunk'}@{self.ip}:{self.port}>", *headers, *auth], self.sdp())
            end = time.time() + timeout
            while True:
                r = self.response(cid, (cseq, "INVITE"), max(0.1, end - time.time()))
                if not r or r.code >= 200:
                    break
            if not r:
                call.code = 0
                return call
            if r.code >= 300:
                self.send([f"ACK {uri} SIP/2.0", via, "Max-Forwards: 70", f"From: {frm}", f"To: {r.get('to')}", f"Call-ID: {cid}", f"CSeq: {cseq} ACK"])
            if r.code in (401, 407) and self.password:
                auth = [self._auth(r, "INVITE", uri)]
                continue
            break
        call.code = r.code
        if r.code == 200:
            m = re.search(r"<([^>]+)>", r.get("contact"))
            call.target, call.local, call.remote, call.cseq = (m.group(1) if m else uri), frm, r.get("to"), r.cseq[0]
            call.media_from_sdp(r.body)
            self.send([f"ACK {call.target} SIP/2.0", f"Via: SIP/2.0/UDP {self.ip}:{self.port};branch=z9hG4bK{_rnd()};rport", "Max-Forwards: 70",
                       f"From: {frm}", f"To: {call.remote}", f"Call-ID: {cid}", f"CSeq: {call.cseq} ACK"])
        return call

    def incoming(self, timeout=10):
        try:
            return self.invites.get(timeout=timeout)
        except queue.Empty:
            return None


class Call:
    def __init__(self, phone, call_id, invite):
        self.phone, self.id, self.invite = phone, call_id, invite
        self.local_tag, self.code, self.peer = _rnd(), None, None
        self.target = self.local = self.remote = ""
        self.cseq = 1
        self.acked, self.ended, self.cancelled = threading.Event(), threading.Event(), threading.Event()
        self.seq, self.ts = 0, 0

    def media_from_sdp(self, sdp):
        ip = re.search(r"(?m)^c=IN IP4 ([0-9.]+)", sdp)
        port = re.search(r"(?m)^m=audio (\d+)", sdp)
        if ip and port:
            self.peer = (ip.group(1), int(port.group(1)))

    def _rtp(self, kind, payload, marker=False):
        self.seq += 1
        self.phone.rtp.sendto(struct.pack("!BBHII", 0x80, kind | (0x80 if marker else 0), self.seq & 0xFFFF, self.ts, 0x5150) + payload, self.peer)

    def play(self, seconds, sample=0xFF):
        """send audio (0xFF is silence) and throw away what arrives"""
        end, due = time.time() + seconds, time.time()
        while time.time() < end and not self.ended.is_set():
            if time.time() >= due:
                self.ts += 160
                self._rtp(0, bytes([sample]) * 160)
                due += 0.02
            try:
                self.phone.rtp.recv(2048)
            except OSError:
                pass

    def dtmf(self, digits):
        """press keys (RFC 4733 telephone events)"""
        for d in digits:
            code = "0123456789*#".index(d)
            self.ts += 160
            for i in range(1, 9):
                self._rtp(101, struct.pack("!BBH", code, 0x0A, 160 * i), marker=i == 1)
                time.sleep(0.02)
            for _ in range(3):
                self._rtp(101, struct.pack("!BBH", code, 0x8A, 1280))
                time.sleep(0.02)
            self.ts += 1280
            self.play(0.25)

    def ring(self):
        self.phone.reply(self.invite, 180, "Ringing", self.local_tag)

    def answer(self):
        p, i = self.phone, self.invite
        self.media_from_sdp(i.body)
        p.reply(i, 200, "OK", self.local_tag, [f"Contact: <sip:{p.user or 'trunk'}@{p.ip}:{p.port}>"], p.sdp())
        m = re.search(r"<([^>]+)>", i.get("contact"))
        self.target, self.remote, self.local, self.cseq = (m.group(1) if m else ""), i.get("from"), f"{i.get('to')};tag={self.local_tag}", 1
        return self.acked.wait(5)

    def hangup(self):
        p = self.phone
        self.cseq += 1
        p.send([f"BYE {self.target} SIP/2.0", f"Via: SIP/2.0/UDP {p.ip}:{p.port};branch=z9hG4bK{_rnd()};rport", "Max-Forwards: 70",
                f"From: {self.local}", f"To: {self.remote}", f"Call-ID: {self.id}", f"CSeq: {self.cseq} BYE"])
        r = p.response(self.id, (self.cseq, "BYE"), 5)
        return bool(r and r.code == 200)


def talk(calls, seconds=2.0, mark=True):
    """every side sends a tone for `seconds`; -> the number of audio packets each side received that carry sound from another party"""
    got = [0] * len(calls)
    stop = time.time() + seconds

    def run(i, c):
        seq, ts, next_send = 0, 0, time.time()
        payload = bytes([0x10 + 16 * i]) * 160          # a loud square-ish "tone"; silence would be 0xFF or 0x7F
        while time.time() < stop:
            if time.time() >= next_send and c.peer:
                c.phone.rtp.sendto(struct.pack("!BBHII", 0x80, 0, seq & 0xFFFF, ts, 0x1000 + i) + payload, c.peer)
                seq, ts, next_send = seq + 1, ts + 160, next_send + 0.02
            try:
                data = c.phone.rtp.recv(2048)
            except OSError:
                continue
            if len(data) > 12 and sum(1 for b in data[12:] if b not in (0xFF, 0x7F)) > 80:
                got[i] += 1

    threads = [threading.Thread(target=run, args=(i, c)) for i, c in enumerate(calls)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return got
