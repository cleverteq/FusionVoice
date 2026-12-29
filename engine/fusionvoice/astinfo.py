"""fusionvoice.astinfo - read what Asterisk prints and writes. Pure text in, plain data out (no I/O)."""
import csv
import io
import re

CONTACT_RE = re.compile(r"^\s*Contact:\s+(\S+?)/(\S+)\s+(\S+)\s+(Avail|Unavail|Unknown|NonQual|Created|Removed)\b\s*([0-9.]+)?")
URI_HOST_RE = re.compile(r"^sip:(?:[^@;]+@)?(\[[0-9a-fA-F:]+\]|[^:;>]+)(?::(\d+))?")
ENDPOINT_RE = re.compile(r"(?m)^\s*Endpoint:\s+([A-Za-z0-9-]+)(?:/\S+)?\s")
REGISTRATION_RE = re.compile(r"(?m)^\s*([a-z][a-z0-9-]*)-reg/\S+\s+\S+\s+(Registered|Unregistered|Rejected|Stopped)\b")
PRIORITIES_RE = re.compile(r"\((\d+) priorit(?:y|ies)\) in \d+ context")
UP_STATES = ("Avail", "NonQual", "Unknown")


def contacts(text):
    """`pjsip show contacts` -> {aor: {"host", "port", "status", "rtt_ms"}}"""
    out = {}
    for line in text.splitlines():
        m = CONTACT_RE.match(line)
        if not m:
            continue
        aor, uri, _hash, status, rtt = m.groups()
        u = URI_HOST_RE.match(uri)
        out.setdefault(aor, {"host": u.group(1) if u else "", "port": int(u.group(2)) if u and u.group(2) else 5060, "status": status,
                             "rtt_ms": round(float(rtt), 1) if rtt else None})
    return out


def endpoints(text):
    """`pjsip show endpoints` -> the set of endpoint names"""
    return {m for m in ENDPOINT_RE.findall(text) if m != "Endpoint"}


def registrations(text):
    """`pjsip show registrations` -> {trunk id: status}"""
    return dict(REGISTRATION_RE.findall(text))


def mailboxes(text):
    """`voicemail show users for fusionvoice` -> the set of mailbox numbers"""
    return set(re.findall(r"(?m)^fusionvoice\s+([0-9]{4})\b", text))


def priorities(text):
    """the number of priorities in the summary line of `dialplan show <context>`; None when the context does not exist"""
    m = PRIORITIES_RE.search(text)
    return int(m.group(1)) if m else None


def channels(text):
    """`core show channels concise` -> calls, grouped by linked id"""
    calls = {}
    for line in text.splitlines():
        f = line.split("!")
        if len(f) < 14:
            continue
        chan, ctx, exten, state, app, caller, seconds, linked = f[0], f[1], f[2], f[4], f[5], f[7], f[11], f[13]
        c = calls.setdefault(linked or chan, {"channels": [], "seconds": 0, "state": state})
        c["channels"].append({"channel": chan[:60], "context": ctx, "exten": exten, "state": state, "app": app, "callerid": caller[:40]})
        if seconds.isdigit():
            c["seconds"] = max(c["seconds"], int(seconds))
        if state == "Up":
            c["state"] = "Up"
    return list(calls.values())


def uptime(text):
    m = re.search(r"System uptime:\s*(\d+)", text)
    return int(m.group(1)) if m else None


def cdr_rows(text, limit=50):
    """Master.csv -> newest first. Columns: accountcode,src,dst,dcontext,clid,channel,dstchannel,lastapp,lastdata,start,answer,end,duration,billsec,disposition,..."""
    rows = []
    for r in csv.reader(io.StringIO(text)):
        if len(r) < 15:
            continue
        phone = re.compile(r"PJSIP/[0-9]{4}-")
        if not r[3].startswith("fusionvoice-"):
            kind = "other"
        elif r[5].startswith("PJSIP/") and not phone.match(r[5]):
            kind = "incoming"                      # the caller is a line, not one of the phones
        elif r[6].startswith("PJSIP/") and not phone.match(r[6]):
            kind = "outgoing"
        else:
            kind = "internal"
        try:
            seconds, talk = int(r[12]), int(r[13])
        except ValueError:
            seconds = talk = 0
        rows.append({"start_utc": r[9], "from": r[1][:40], "to": r[2][:40], "kind": kind, "seconds": seconds, "talk": talk, "result": "VOICEMAIL" if r[7] == "VoiceMail" else r[14][:20]})
    rows.reverse()
    return rows[:max(1, min(int(limit), 500))]


SECRET_KV = re.compile(r'(?i)\b(pass(?:word|wd)?|pwd|secret|token|md5_cred|nonce|response)\b(\s*[=:]\s*)"?[^\s",;]+')
SECRET_HEADER = re.compile(r"(?i)\b(authorization|proxy-authorization)\s*:.*")


def redact(line):
    """log lines go to a browser: anything that looks like a password, token or digest answer is hidden first"""
    line = SECRET_KV.sub(r"\1\2<hidden>", line)
    line = SECRET_HEADER.sub(r"\1: <hidden>", line)
    return line[:400]
