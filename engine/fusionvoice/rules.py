"""fusionvoice.rules - what a phone system may look like and how the Asterisk files are generated from it.

No I/O and no Asterisk in this module, so it can be tested anywhere. One state object (see `clean_state`) is the single source of truth; every Asterisk
file is generated from it. Everything that is written into a config file is checked against a strict whitelist first (no quote, newline, semicolon,
slash or '#' in a name, no way to inject a line into a generated file).

Passwords of extensions are never stored: only md5(user:realm:password), which is all Asterisk needs to check a phone. A trunk to a provider needs its
secret in clear (Asterisk must send it), so it is kept in the state file (owner-only) and in the generated pjsip file (asterisk-only); the GUI never shows it.
"""
import datetime
import hashlib
import ipaddress
import re
import secrets

STATE_VERSION = 2
REALM = "fusionvoice"
EXT_MIN, EXT_MAX = 1000, 9999           # four-digit extensions
MAX_EXTENSIONS = 50
MAX_TRUNKS = 10
MAX_RULES = 30
MAX_CALLERS = 20
MAX_GROUPS = 30
MAX_SCHEDULES = 20
MAX_IVRS = 20
MAX_QUEUES = 20
MAX_CONFS = 20
STRATEGIES = ("ringall", "inorder")
QUEUE_STRATEGIES = ("rrmemory", "ringall", "leastrecent", "fewestcalls", "random")
QUEUE_WAITS = (30, 60, 120, 180, 300, 600)
CONF_PIN_RE = re.compile(r"^(?:|[0-9]{4,8})$")
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
IVR_KEYS = tuple("0123456789*#")
IVR_TIMEOUTS = (3, 5, 8, 10, 15, 20, 30)
IVR_RETRIES = (0, 1, 2, 3)
DEST_RE = re.compile(r"^(?:|hangup|busy|congestion|ext:[0-9]{4}|vm:[0-9]{4}|group:[0-9]{4}|queue:[0-9]{4}|conf:[0-9]{4}|time:[a-z][a-z0-9-]{1,19}|ivr:[a-z][a-z0-9-]{1,19})$")
LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._()-]{0,31}$")
ID_RE = re.compile(r"^[a-z][a-z0-9-]{1,19}$")               # trunk and rule ids
HOST_RE = re.compile(r"^(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*|\[?[0-9A-Fa-f:.]{2,45}\]?)$")
USER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@+-]{0,63}$")
SECRET_RE = re.compile(r"^[A-Za-z0-9._~!@%^*()+=:,-]{8,64}$")
PATTERN_RE = re.compile(r"^_?[0-9XZN.!+\[\]-]{1,32}$")      # an Asterisk dial pattern
DIGITS_RE = re.compile(r"^[0-9]{0,8}$")
RING_SECONDS = (10, 15, 20, 25, 30, 35, 40, 45, 60)
NO_ANSWER = ("hangup", "busy", "congestion")
TRUNK_KINDS = ("sip", "bridge")                              # sip = a provider that we register to; bridge = a local B2BUA on this machine (e.g. the optional Jio bridge)
PASSWORD_LEN = 24
ALPHABET = "abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # no look-alike characters

DEFAULT_SETTINGS = {"outbound_enabled": True, "ring_seconds": 30, "sip_port": 5060, "rtp_start": 10000, "rtp_end": 20000,
                    "external_address": "", "local_nets": [], "provider_nets": [], "encrypt_all": False}
TLS_PORT = 5061                                  # encrypted phones and lines
TLS_CERT = "/etc/fusionvoice/tls/server.crt"     # the box's own certificate ...
TLS_KEY = "/etc/fusionvoice/tls/asterisk.key"    # ... and the phone engine's copy of its key


class RuleError(Exception):
    pass


# ---------------------------------------------------------------- small checks
def check_ext(ext):
    ext = str(ext)
    if not re.fullmatch(r"[0-9]{4}", ext) or not EXT_MIN < int(ext) <= EXT_MAX:
        raise RuleError(f"An extension is a four-digit number from {EXT_MIN + 1} to {EXT_MAX}.")
    return ext


def check_label(value, what):
    value = str(value if value is not None else "").strip()
    if not LABEL_RE.fullmatch(value):
        raise RuleError(f"{what}: 1 to 32 characters, letters, digits, space and . _ ( ) - only (it starts with a letter or digit).")
    return value


def check_id(value, what):
    value = str(value if value is not None else "").strip()
    if not ID_RE.fullmatch(value):
        raise RuleError(f"{what}: 2 to 20 characters, lower-case letters, digits and - only (it starts with a letter).")
    return value


def new_password():
    return "".join(secrets.choice(ALPHABET) for _ in range(PASSWORD_LEN))


def md5_cred(ext, password):
    return hashlib.md5(f"{ext}:{REALM}:{password}".encode("utf-8")).hexdigest()


def new_pin():
    return "".join(secrets.choice("0123456789") for _ in range(6))


def next_free(exts):
    used = {e["ext"] for e in exts}
    for n in range(EXT_MIN + 1, EXT_MAX + 1):
        if str(n) not in used:
            return str(n)
    raise RuleError("All extensions are in use.")


def check_callers(value):
    """'only for these callers': a list (or comma/newline separated text) of phone numbers -> list of normalised numbers.
    A number is kept as digits with an optional leading +; matching later compares the LAST digits (up to 10), so +91 90000 12345, 090000 12345 and
    9000012345 are the same caller. Empty = every caller."""
    if value is None or value == "":
        return []
    if isinstance(value, str):
        value = [x for x in re.split(r"[,;\n]+", value) if x.strip()]
    if not isinstance(value, list):
        raise RuleError("Callers: a list of phone numbers.")
    out = []
    for raw in value:
        t = re.sub(r"[\s().-]", "", str(raw))
        if not re.fullmatch(r"\+?[0-9]{7,15}", t):
            raise RuleError(f"'{str(raw)[:20]}' is not a phone number (7 to 15 digits, with or without +).")
        if t not in out:
            out.append(t)
    if len(out) > MAX_CALLERS:
        raise RuleError(f"At most {MAX_CALLERS} caller numbers per rule.")
    return sorted(out)


def caller_tail(number):
    """the part of a caller number that is compared: its last 10 digits (fewer if the number is shorter)"""
    d = number.lstrip("+")
    return d[-10:]


def check_pattern(p):
    p = str(p).strip()
    if not PATTERN_RE.fullmatch(p) or p.lstrip("_") in (".", "!"):
        raise RuleError("A dial pattern uses digits and X Z N . ! + [ ] - only, for example _[6-9]XXXXXXXXX or 911.")
    return p


def provider_net(value):
    """may the firewall let this address or range of a provider in? IPv4, no wider than /16, nothing that is not a real host"""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,3}(\.[0-9]{1,3}){3}(/[0-9]{1,2})?", value):
        return False
    try:
        net = ipaddress.ip_network(value)          # strict: 203.0.113.5/24 is refused
    except ValueError:
        return False
    return net.prefixlen >= 16 and not (net.is_loopback or net.is_multicast or net.is_unspecified or net.is_link_local)


def check_settings(s):
    out = dict(DEFAULT_SETTINGS)
    if not isinstance(s, dict):
        return out
    if isinstance(s.get("outbound_enabled"), bool):
        out["outbound_enabled"] = s["outbound_enabled"]
    if s.get("ring_seconds") in RING_SECONDS:
        out["ring_seconds"] = s["ring_seconds"]
    for k, lo, hi in (("sip_port", 1024, 65535), ("rtp_start", 1024, 65000), ("rtp_end", 1100, 65535)):
        if isinstance(s.get(k), int) and not isinstance(s.get(k), bool) and lo <= s[k] <= hi:
            out[k] = s[k]
    if out["rtp_end"] <= out["rtp_start"]:
        out["rtp_start"], out["rtp_end"] = DEFAULT_SETTINGS["rtp_start"], DEFAULT_SETTINGS["rtp_end"]
    if isinstance(s.get("encrypt_all"), bool):
        out["encrypt_all"] = s["encrypt_all"]
    if out["sip_port"] == TLS_PORT:
        out["sip_port"] = DEFAULT_SETTINGS["sip_port"]
    ea = s.get("external_address", "")
    if isinstance(ea, str) and (ea == "" or HOST_RE.fullmatch(ea)):
        out["external_address"] = ea
    nets = s.get("local_nets", [])
    if isinstance(nets, list):
        out["local_nets"] = [n for n in nets if isinstance(n, str) and re.fullmatch(r"[0-9]{1,3}(\.[0-9]{1,3}){3}/[0-9]{1,2}", n)][:10]
    nets = s.get("provider_nets", [])
    if isinstance(nets, list):
        out["provider_nets"] = [n for n in nets if provider_net(n)][:20]
    return out


def check_trunk(t, keep_secret=None):
    """one trunk -> a clean trunk. kind 'sip': host, port, username, secret (kept as is when `keep_secret` is given and no new one is sent), register flag.
    kind 'bridge': a local program on this machine, no authentication, only host and port (default 127.0.0.1)."""
    if not isinstance(t, dict):
        raise RuleError("The line could not be read.")
    kind = t.get("kind", "sip")
    if kind not in TRUNK_KINDS:
        raise RuleError("Choose how the line connects.")
    tid = check_id(t.get("id"), "Line id")
    host = str(t.get("host", "127.0.0.1" if kind == "bridge" else "")).strip()
    if not HOST_RE.fullmatch(host):
        raise RuleError("Server: a name like sip.example.com, or an IP address.")
    port = t.get("port", 5060 if kind == "sip" else 5070)
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        raise RuleError("Port: a number from 1 to 65535.")
    out = {"id": tid, "name": check_label(t.get("name", tid), "Line name"), "kind": kind, "enabled": bool(t.get("enabled", True)),
           "host": host, "port": port, "username": "", "secret": "", "register": False, "caller_header": "", "listen_port": 0, "tls": False}
    if kind == "sip":
        out["username"] = str(t.get("username", ""))
        if not USER_RE.fullmatch(out["username"]):
            raise RuleError("User name of the line: letters, digits and . _ @ + - only.")
        secret = t.get("secret")
        if secret in (None, "") and keep_secret:
            secret = keep_secret
        if not isinstance(secret, str) or not SECRET_RE.fullmatch(secret):
            raise RuleError("Password of the line: 8 to 64 characters; letters, digits and . _ ~ ! @ % ^ * ( ) + = : , - only.")
        out["secret"] = secret
        out["register"] = bool(t.get("register", True))
        out["tls"] = bool(t.get("tls", False))
    else:
        h = str(t.get("caller_header", "")).strip()
        if h and not re.fullmatch(r"X-[A-Za-z0-9-]{1,30}", h):
            raise RuleError("Caller header: a header name that starts with X-.")
        out["caller_header"] = h      # a header in which the bridge passes the real caller number
        # a bridge that sends its calls to a port of its own: the box listens there too, on itself only
        lp = t.get("listen_port", 0)
        if not isinstance(lp, int) or isinstance(lp, bool) or not 0 <= lp <= 65535 or (lp and lp == port):
            raise RuleError("Listening port: 0 (not used) or 1 to 65535, and not the bridge's own port.")
        out["listen_port"] = lp
    return out


# ---------------------------------------------------------------- destinations, ring groups, office hours, menus (IVR)
def check_dest(value):
    """where a call goes: '' (same as hangup) | hangup | busy | congestion | ext:1001 | vm:1001 | group:2001 | time:office | ivr:main"""
    value = str(value or "").strip()
    if not DEST_RE.fullmatch(value):
        raise RuleError("A destination is hang up, busy, an extension, voicemail, a ring group, office hours or a menu.")
    return value


def check_group(g):
    if not isinstance(g, dict):
        raise RuleError("A ring group is an object.")
    members = g.get("members", [])
    if not isinstance(members, list):
        raise RuleError("Members: a list of extensions.")
    members = [check_ext(x) for x in members]
    if len(set(members)) != len(members):
        raise RuleError("A member is listed twice.")
    strategy = g.get("strategy", "ringall")
    if strategy not in STRATEGIES:
        raise RuleError("Ring the members all together (ringall) or one after another (inorder).")
    seconds = g.get("seconds", 20)
    if seconds not in RING_SECONDS:
        raise RuleError("Ring time: " + ", ".join(str(x) for x in RING_SECONDS) + " seconds.")
    number = check_ext(g.get("number"))
    return {"number": number, "name": check_label(g.get("name", number), "Group name"), "members": members, "strategy": strategy,
            "seconds": seconds, "no_answer": check_dest(g.get("no_answer", "hangup"))}


def _clock(value):
    value = str(value or "")
    if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value):
        raise RuleError("A time is written HH:MM, for example 09:00.")
    return value


def check_schedule(s):
    if not isinstance(s, dict):
        raise RuleError("Office hours are an object.")
    periods = s.get("periods", [])
    if not isinstance(periods, list) or not 1 <= len(periods) <= 4:
        raise RuleError("Office hours need 1 to 4 open periods.")
    out = []
    for p in periods:
        days = [d for d in DAYS if isinstance(p, dict) and d in p.get("days", [])]
        if not days:
            raise RuleError("Each open period needs at least one day.")
        start, end = _clock(p.get("start")), _clock(p.get("end"))
        if start >= end:
            raise RuleError("A period must end after it starts.")
        out.append({"days": days, "start": start, "end": end})
    holidays = s.get("holidays", [])
    if isinstance(holidays, str):
        holidays = [x for x in re.split(r"[,;\s]+", holidays) if x]
    if not isinstance(holidays, list) or len(holidays) > 60:
        raise RuleError("Holidays: at most 60 dates.")
    for d in holidays:
        try:
            datetime.date.fromisoformat(str(d))
        except ValueError:
            raise RuleError(f"'{str(d)[:12]}' is not a date (YYYY-MM-DD).")
    sid = check_id(s.get("id"), "Office hours id")
    return {"id": sid, "name": check_label(s.get("name", sid), "Name"), "periods": out, "holidays": sorted(set(map(str, holidays))),
            "open": check_dest(s.get("open")), "closed": check_dest(s.get("closed"))}


def check_ivr(m):
    if not isinstance(m, dict):
        raise RuleError("A menu is an object.")
    mid = check_id(m.get("id"), "Menu id")
    greeting = str(m.get("greeting", ""))
    if greeting not in ("", "custom"):
        raise RuleError("Greeting: built-in chime ('') or custom recording ('custom').")
    timeout = m.get("timeout", 8)
    if timeout not in IVR_TIMEOUTS:
        raise RuleError("Wait time: " + ", ".join(str(x) for x in IVR_TIMEOUTS) + " seconds.")
    retries = m.get("retries", 2)
    if retries not in IVR_RETRIES:
        raise RuleError("Repeats: 0 to 3.")
    raw_choices = m.get("choices", [])
    if not isinstance(raw_choices, list) or len(raw_choices) > len(IVR_KEYS):
        raise RuleError("Too many menu choices.")
    choices, seen = [], set()
    for c in raw_choices:
        if not isinstance(c, dict):
            raise RuleError("A menu choice is an object.")
        key = str(c.get("key", ""))
        if key not in IVR_KEYS:
            raise RuleError("Menu keys: 0 to 9, * or #.")
        if key in seen:
            raise RuleError(f"Key '{key}' is used twice in this menu.")
        seen.add(key)
        choices.append({"key": key, "label": check_label(c.get("label", "Option " + key), "Choice label"),
                        "to": check_dest(c.get("to", "hangup")) or "hangup"})
    choices.sort(key=lambda c: IVR_KEYS.index(c["key"]))
    return {"id": mid, "name": check_label(m.get("name", mid), "Menu name"), "greeting": greeting, "timeout": timeout, "retries": retries,
            "direct_dial": bool(m.get("direct_dial", False)), "choices": choices,
            "invalid": check_dest(m.get("invalid", "hangup")) or "hangup",
            "timeout_to": check_dest(m.get("timeout_to", "hangup")) or "hangup"}


def check_queue(q):
    if not isinstance(q, dict):
        raise RuleError("A call queue is an object.")
    members = q.get("members", [])
    if not isinstance(members, list):
        raise RuleError("Members: a list of extensions.")
    members = [check_ext(x) for x in members]
    if len(set(members)) != len(members):
        raise RuleError("A member is listed twice.")
    strategy = q.get("strategy", "rrmemory")
    if strategy not in QUEUE_STRATEGIES:
        raise RuleError("Queue ring order: " + ", ".join(QUEUE_STRATEGIES) + ".")
    timeout = q.get("timeout", 15)
    if timeout not in RING_SECONDS:
        raise RuleError("Agent ring time: " + ", ".join(str(x) for x in RING_SECONDS) + " seconds.")
    max_wait = q.get("max_wait", 120)
    if max_wait not in QUEUE_WAITS:
        raise RuleError("Max wait time: " + ", ".join(str(x) for x in QUEUE_WAITS) + " seconds.")
    number = check_ext(q.get("number"))
    return {"number": number, "name": check_label(q.get("name", number), "Queue name"), "members": members, "strategy": strategy,
            "timeout": timeout, "max_wait": max_wait, "announce_pos": bool(q.get("announce_pos", True)),
            "record": bool(q.get("record", False)), "no_answer": check_dest(q.get("no_answer", "hangup")) or "hangup"}


def check_conf(c):
    if not isinstance(c, dict):
        raise RuleError("A conference room is an object.")
    number = check_ext(c.get("number"))
    pin = str(c.get("pin", "") or "").strip()
    if not CONF_PIN_RE.fullmatch(pin):
        raise RuleError("Conference PIN: empty (no PIN) or 4 to 8 digits.")
    return {"number": number, "name": check_label(c.get("name", number), "Room name"), "pin": pin,
            "wait_music": bool(c.get("wait_music", True)), "announce": bool(c.get("announce", True)),
            "record": bool(c.get("record", False))}


def dest_exists(dest, state):
    kind, _, key = dest.partition(":")
    if kind == "vm":
        return any(e["ext"] == key and e["enabled"] and e["voicemail"] for e in state["extensions"])
    if kind == "ext":
        return any(e["ext"] == key and e["enabled"] for e in state["extensions"])
    if kind == "group":
        return any(g["number"] == key for g in state["groups"])
    if kind == "queue":
        return any(q["number"] == key for q in state.get("queues", []))
    if kind == "conf":
        return any(c["number"] == key for c in state.get("conferences", []))
    if kind == "time":
        return any(t["id"] == key for t in state["schedules"])
    if kind == "ivr":
        return any(m["id"] == key for m in state.get("ivrs", []))
    return True


def users_of(state, dest):
    """the names of everything that sends calls to this destination"""
    out = [f"{e['ext']} {e['name']}" for e in state["extensions"] if dest in (e["fwd_always"], e["fwd_busy"], e["fwd_noanswer"])]
    out += [r["name"] for r in state["inbound"] if dest in (r["to"], r["no_answer"])]
    out += [g["name"] for g in state["groups"] if g["no_answer"] == dest]
    out += [q["name"] for q in state.get("queues", []) if q["no_answer"] == dest]
    out += [t["name"] for t in state["schedules"] if dest in (t["open"], t["closed"])]
    out += [m["name"] for m in state.get("ivrs", []) if dest in ([c["to"] for c in m["choices"]] + [m["invalid"], m["timeout_to"]])]
    return out


def find_loop(state):
    """-> the name of an extension, ring group, queue, office-hours entry or menu that a call could reach again from itself, or None"""
    nxt = {"ext:" + e["ext"]: [d for d in (e["fwd_always"], e["fwd_busy"], e["fwd_noanswer"]) if d] for e in state["extensions"]}
    nxt.update({"group:" + g["number"]: [g["no_answer"]] for g in state["groups"]})
    nxt.update({"queue:" + q["number"]: [q["no_answer"]] for q in state.get("queues", [])})
    nxt.update({"time:" + t["id"]: [t["open"], t["closed"]] for t in state["schedules"]})
    nxt.update({"ivr:" + m["id"]: [c["to"] for c in m["choices"]] + [m.get("invalid", ""), m.get("timeout_to", "")] for m in state.get("ivrs", [])})
    names = {"ext:" + e["ext"]: f"{e['ext']} {e['name']}" for e in state["extensions"]}
    names.update({"group:" + g["number"]: g["name"] for g in state["groups"]})
    names.update({"queue:" + q["number"]: q["name"] for q in state.get("queues", [])})
    names.update({"time:" + t["id"]: t["name"] for t in state["schedules"]})
    names.update({"ivr:" + m["id"]: m["name"] for m in state.get("ivrs", [])})

    def walk(node, seen):
        for n in nxt.get(node, []):
            if n in seen or (n in nxt and walk(n, seen | {n})):
                return True
        return False

    return next((names[k] for k in nxt if walk(k, {k})), None)


def check_inbound_rule(r, trunk_ids):
    if not isinstance(r, dict):
        raise RuleError("A rule is an object.")
    ring = r.get("ring", [])
    if not isinstance(ring, list):
        raise RuleError("Ring: a list of extensions.")
    ring = [check_ext(x) for x in ring]
    if len(set(ring)) != len(ring):
        raise RuleError("Ring: an extension is listed twice.")
    secs = r.get("seconds", None)
    if secs is not None and secs not in RING_SECONDS:
        raise RuleError("Ring time: " + ", ".join(str(x) for x in RING_SECONDS) + " seconds.")
    na = r.get("no_answer", "hangup")
    na = check_dest(na) or "hangup"
    trunk = r.get("trunk", "")
    if trunk and trunk not in trunk_ids:
        raise RuleError("That outside line does not exist.")
    return {"id": check_id(r.get("id"), "Rule id"), "name": check_label(r.get("name", r.get("id")), "Rule name"), "enabled": bool(r.get("enabled", True)),
            "trunk": trunk, "callers": check_callers(r.get("callers")), "ring": ring, "seconds": secs, "no_answer": na, "to": check_dest(r.get("to")),
            "record": bool(r.get("record", False))}


def check_outbound_rule(r, trunk_ids):
    if not isinstance(r, dict):
        raise RuleError("A rule is an object.")
    strip = r.get("strip", 0)
    if not isinstance(strip, int) or isinstance(strip, bool) or not 0 <= strip <= 15:
        raise RuleError("Strip: how many leading digits to remove (0 to 15).")
    prepend = str(r.get("prepend", ""))
    if not DIGITS_RE.fullmatch(prepend.lstrip("+")):
        raise RuleError("Prepend: up to 8 digits (a leading + is allowed).")
    trunk = r.get("trunk")
    if trunk not in trunk_ids:
        raise RuleError("Choose an outside line.")
    return {"id": check_id(r.get("id"), "Rule id"), "name": check_label(r.get("name", r.get("id")), "Rule name"), "enabled": bool(r.get("enabled", True)),
            "pattern": check_pattern(r.get("pattern")), "strip": strip, "prepend": prepend, "trunk": trunk, "record": bool(r.get("record", False))}


def check_email(value):
    """an address new voice messages are sent to, or "" for none"""
    value = str(value or "").strip()
    if value and (len(value) > 254 or not re.fullmatch(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,189}", value)):
        raise RuleError("E-mail address: one address, like name@example.com.")
    return value


def clean_extension(e):
    ext = check_ext(e["ext"])
    if not re.fullmatch(r"[0-9a-f]{32}", str(e.get("md5", ""))):
        raise RuleError("bad digest")
    pin = str(e.get("vm_pin", ""))
    if not re.fullmatch(r"[0-9]{6,10}", pin):
        pin = ""                 # voicemail is never on without a proper PIN
    return {"ext": ext, "name": check_label(e.get("name", ""), "name"), "device": check_label(e.get("device", "Phone"), "device"),
            "enabled": bool(e.get("enabled", True)), "outbound": bool(e.get("outbound", True)),
            "voicemail": bool(e.get("voicemail", False)) and bool(pin), "vm_pin": pin,
            "dnd": bool(e.get("dnd", False)), "fwd_always": check_dest(e.get("fwd_always", "")),
            "fwd_busy": check_dest(e.get("fwd_busy", "")), "fwd_noanswer": check_dest(e.get("fwd_noanswer", "")),
            "record": bool(e.get("record", False)), "email": check_email(e.get("email", "")), "encrypted": bool(e.get("encrypted", False)),
            "md5": e["md5"], "created": int(e.get("created", 0)), "updated": int(e.get("updated", 0))}


def _clean_list(raw, fn, limit, *args):
    out, seen = [], set()
    for item in raw if isinstance(raw, list) else []:
        try:
            c = fn(item, *args)
        except (RuleError, KeyError, ValueError, TypeError, AttributeError):
            continue          # a damaged entry is dropped, never written into a config file
        if c["id"] in seen:
            continue
        seen.add(c["id"])
        out.append(c)
    return out[:limit]


def clean_state(raw):
    """-> a state that is safe to generate files from, whatever was on disk."""
    raw = raw if isinstance(raw, dict) else {}
    exts, seen = [], set()
    for e in raw.get("extensions", []) if isinstance(raw.get("extensions"), list) else []:
        try:
            c = clean_extension(e)
        except (RuleError, KeyError, ValueError, TypeError, AttributeError):
            continue
        if c["ext"] in seen:
            continue
        seen.add(c["ext"])
        exts.append(c)
    exts.sort(key=lambda x: x["ext"])
    trunks = _clean_list(raw.get("trunks"), check_trunk, MAX_TRUNKS)
    ids = {t["id"] for t in trunks}
    ext_ids = {e["ext"] for e in exts}
    inbound = []
    for r in raw.get("inbound", []) if isinstance(raw.get("inbound"), list) else []:
        try:
            c = check_inbound_rule(r, ids)
        except (RuleError, KeyError, ValueError, TypeError, AttributeError):
            # a damaged inbound rule must never turn into "rings for everybody": it is dropped, so it rings nobody
            continue
        if c["id"] in {x["id"] for x in inbound}:
            continue
        c["ring"] = [x for x in c["ring"] if x in ext_ids]
        inbound.append(c)
    outbound = _clean_list(raw.get("outbound"), check_outbound_rule, MAX_RULES, ids)
    groups = []
    for g in raw.get("groups", []) if isinstance(raw.get("groups"), list) else []:
        try:
            c = check_group(g)
        except (RuleError, KeyError, ValueError, TypeError, AttributeError):
            continue
        if c["number"] in ext_ids or c["number"] in {x["number"] for x in groups}:
            continue
        c["members"] = [m for m in c["members"] if m in ext_ids]
        groups.append(c)
    schedules = _clean_list(raw.get("schedules"), check_schedule, MAX_SCHEDULES)
    ivrs = _clean_list(raw.get("ivrs"), check_ivr, MAX_IVRS)
    taken = ext_ids | {g["number"] for g in groups}
    queues = []
    for q in raw.get("queues", []) if isinstance(raw.get("queues"), list) else []:
        try:
            c = check_queue(q)
        except (RuleError, KeyError, ValueError, TypeError, AttributeError):
            continue
        if c["number"] in taken:
            continue
        taken.add(c["number"])
        c["members"] = [m for m in c["members"] if m in ext_ids]
        queues.append(c)
    confs = []
    for cf in raw.get("conferences", []) if isinstance(raw.get("conferences"), list) else []:
        try:
            c = check_conf(cf)
        except (RuleError, KeyError, ValueError, TypeError, AttributeError):
            continue
        if c["number"] in taken:
            continue
        taken.add(c["number"])
        confs.append(c)
    state = {"version": STATE_VERSION, "settings": check_settings(raw.get("settings")), "extensions": exts, "trunks": trunks,
             "inbound": inbound[:MAX_RULES], "outbound": outbound, "groups": groups[:MAX_GROUPS], "schedules": schedules, "ivrs": ivrs,
             "queues": queues[:MAX_QUEUES], "conferences": confs[:MAX_CONFS]}
    # a destination that no longer exists becomes "hang up": a call is never sent to something that is not there
    for items, keys in ((state["inbound"], ("no_answer",)), (state["groups"], ("no_answer",)), (state["queues"], ("no_answer",)),
                        (state["schedules"], ("open", "closed")), (state["ivrs"], ("invalid", "timeout_to"))):
        for item in items:
            for k in keys:
                if not dest_exists(item[k], state):
                    item[k] = "hangup"
    for m in state["ivrs"]:
        for c in m["choices"]:
            if not dest_exists(c["to"], state):
                c["to"] = "hangup"
    for e in state["extensions"]:
        for k in ("fwd_always", "fwd_busy", "fwd_noanswer"):
            if e[k] and not dest_exists(e[k], state):
                e[k] = ""
    for r in state["inbound"]:
        if r["to"] and not dest_exists(r["to"], state):
            r["to"] = "congestion"
    return state


# ---------------------------------------------------------------- generated Asterisk files
HEADER = "; written by fusionvoice ({what}); do not edit by hand - use the web page. A hand edit is overwritten on the next change.\n"


def encrypted(state, e):
    """must this phone use encryption?"""
    return bool(e.get("encrypted") or state["settings"].get("encrypt_all"))


def gen_pjsip(state, tls=False):
    """endpoints, auths and aors of the extensions and of the trunks (the transports are in gen_base_hint; `tls`: the box has a certificate)"""
    out = [HEADER.format(what="PJSIP extensions and trunks")]
    for e in state["extensions"]:
        if not e["enabled"]:
            continue
        ctx = "fusionvoice-phone" if e["outbound"] else "fusionvoice-local"
        transport, crypt = "transport-udp", ""
        if encrypted(state, e):      # never silently less: without a certificate the sound must still be encrypted, so calls just fail
            ctx = ctx.replace("fusionvoice-", "fusionvoice-secure-")
            transport, crypt = "transport-tls" if tls else "transport-udp", "media_encryption=sdes\n"
        out.append(f"""
[{e['ext']}]
type=endpoint
transport={transport}
context={ctx}
{crypt}disallow=all
allow=ulaw,alaw
auth={e['ext']}-auth
aors={e['ext']}
callerid="{e['name']}" <{e['ext']}>
{"mailboxes=" + e['ext'] + "@fusionvoice" + chr(10) if e['voicemail'] else ""}direct_media=no
rtp_symmetric=yes
force_rport=yes
rewrite_contact=yes

[{e['ext']}-auth]
type=auth
auth_type=md5
realm={REALM}
username={e['ext']}
md5_cred={e['md5']}

[{e['ext']}]
type=aor
max_contacts=1
remove_existing=yes
qualify_frequency=60
""")
    for t in state["trunks"]:
        if not t["enabled"]:
            continue
        tid, hp = t["id"], f"{t['host']}:{t['port']}"
        if t["kind"] == "bridge":
            out.append(f"""
[{tid}]
type=endpoint
transport=transport-udp
context=fusionvoice-in-{tid}
disallow=all
allow=ulaw,alaw
aors={tid}
direct_media=no
rtp_symmetric=yes
force_rport=yes

[{tid}]
type=aor
contact=sip:{hp}
qualify_frequency=60

[{tid}]
type=identify
endpoint={tid}
match={t['host']}
""")
        else:
            transport, crypt, uri = "transport-udp", "", ""
            if t.get("tls"):
                transport, crypt, uri = "transport-tls" if tls else "transport-udp", "media_encryption=sdes\n", "\\;transport=tls"
            out.append(f"""
[{tid}]
type=endpoint
transport={transport}
{crypt}context=fusionvoice-in-{tid}
disallow=all
allow=ulaw,alaw
outbound_auth={tid}-auth
aors={tid}
from_user={t['username']}
direct_media=no
rtp_symmetric=yes
force_rport=yes

[{tid}-auth]
type=auth
auth_type=userpass
username={t['username']}
password={t['secret']}

[{tid}]
type=aor
contact=sip:{hp}{uri}
qualify_frequency=60

[{tid}]
type=identify
endpoint={tid}
match={t['host']}
""")
            if t["register"]:
                out.append(f"""
[{tid}-reg]
type=registration
transport={transport}
outbound_auth={tid}-auth
server_uri=sip:{hp}{uri}
client_uri=sip:{t['username']}@{t['host']}{uri}
retry_interval=60
expiration=3600
""")
    return "".join(out)


def _cond_callers(callers):
    # the number comes from outside: only digits and + reach the expression
    return " | ".join('"${FILTER(0-9+,${CALLERID(num)}):-%d}" = "%s"' % (len(caller_tail(n)), caller_tail(n)) for n in callers)


def goto(dest):
    """the dialplan step that sends a call to a destination"""
    kind, _, key = dest.partition(":")
    if kind == "vm":
        return f"Goto(fusionvoice-vm,{key},1)"
    if kind in ("ext", "group", "queue", "conf"):
        return f"Goto(fusionvoice-local,{key},1)"
    if kind == "time":
        return f"Goto(fusionvoice-time-{key},s,1)"
    if kind == "ivr":
        return f"Goto(fusionvoice-ivr-{key},s,1)"
    return {"busy": "Busy(20)", "congestion": "Congestion(20)"}.get(dest, "Hangup()")


HOPS = " same => n,Set(FVHOPS=$[0${FVHOPS}+1])\n same => n,GotoIf($[${FVHOPS} > 8]?over)\n"     # a safety net against endless forwarding


# who is calling, for the file name of a recording
REC_FROM = (" same => n,Set(FVFROM=${FILTER(0-9+,${CALLERID(num)})})\n"
            " same => n,Set(FVFROM=${IF($[\"${FVFROM}\" = \"\"]?hidden:${FVFROM:0:15})})\n")


def _answer_option(dialled, rec_exts):
    """a Dial option that runs on the phone that ANSWERS, so a recorded phone is recorded however it was rung, and only when it is the one who answers"""
    if not set(dialled) & set(rec_exts):
        return ""
    return ",U(fusionvoice-ans^${IF($[\"${FVKIND}\" = \"\"]?int:${FVKIND})}^${FVFROM}^${FVREC})"


def _caller_rec(number, rec_exts):
    """record a call that a recorded phone MAKES to a ring group, queue or conference room"""
    if not rec_exts:
        return ""
    cond = " | ".join(f'"${{CHANNEL(endpoint)}}" = "{x}"' for x in rec_exts)
    return f" same => n,ExecIf($[{cond}]?GoSub(fusionvoice-rec,s,1(int,{number})))\n"


def _gen_group(g, on, rec_exts=()):
    out = [f"exten => {g['number']},1,NoOp(Ring group {g['number']})\n", HOPS]
    out.append(_caller_rec(g["number"], rec_exts))
    members = [m for m in g["members"] if m in on]
    if set(members) & set(rec_exts):
        out.append(REC_FROM)
    if members and g["strategy"] == "ringall":
        out.append(f" same => n,Dial({'&'.join('PJSIP/' + m for m in members)},{g['seconds']}{_answer_option(members, rec_exts)})\n")
    else:
        out += [f" same => n,Dial(PJSIP/{m},{g['seconds']}{_answer_option([m], rec_exts)})\n" for m in members]
    out.append(f" same => n,{goto(g['no_answer'])}\n same => n(over),Hangup()\n")
    return "".join(out)


def _gen_schedule(t):
    out = [f"\n[fusionvoice-time-{t['id']}]\nexten => s,1,NoOp(Office hours {t['id']})\n", HOPS]
    for day in t["holidays"]:
        out.append(f' same => n,GotoIf($["${{STRFTIME(${{EPOCH}},,%Y-%m-%d)}}" = "{day}"]?closed)\n')
    for p in t["periods"]:
        out.append(f" same => n,GotoIfTime({p['start']}-{p['end']},{'&'.join(p['days'])},*,*?open)\n")
    out.append(f" same => n(closed),{goto(t['closed'])}\n same => n(open),{goto(t['open'])}\n same => n(over),Hangup()\n")
    return "".join(out)


def _gen_ivr(m, on, sounds_dir):
    sound = f"{sounds_dir.rstrip('/')}/ivr-{m['id']}" if m["greeting"] == "custom" else "beep"
    out = [f"\n[fusionvoice-ivr-{m['id']}]\nexten => s,1,NoOp(Menu {m['id']})\n", HOPS,
           " same => n,Answer()\n same => n,Set(FVTRIES=0)\n",
           f" same => n(ask),Background({sound})\n same => n,WaitExten({m['timeout']})\n same => n(over),Hangup()\n"]
    for c in m["choices"]:
        out.append(f"exten => {c['key']},1,NoOp(Choice {c['key']})\n same => n,{goto(c['to'])}\n")
    if m["direct_dial"]:
        taken = {c["key"] for c in m["choices"]}
        for e in on:
            if e["ext"] not in taken:
                out.append(f"exten => {e['ext']},1,Goto(fusionvoice-local,{e['ext']},1)\n")
    out.append(f"exten => i,1,Set(FVTRIES=$[${{FVTRIES}}+1])\n same => n,GotoIf($[${{FVTRIES}} > {m['retries']}]?fail)\n"
               f" same => n,Playback(invalid)\n same => n,Goto(s,ask)\n same => n(fail),{goto(m['invalid'])}\n")
    out.append(f"exten => t,1,Set(FVTRIES=$[${{FVTRIES}}+1])\n same => n,GotoIf($[${{FVTRIES}} > {m['retries']}]?fail)\n"
               f" same => n,Goto(s,ask)\n same => n(fail),{goto(m['timeout_to'])}\n")
    return "".join(out)


def _gen_ext_local(e, ring_seconds, rec_exts):
    out = [f"exten => {e['ext']},1,NoOp(Ext {e['ext']})\n", HOPS]
    if e["dnd"]:
        dest = e["fwd_busy"] or (f"vm:{e['ext']}" if e["voicemail"] else "busy")
        out.append(f" same => n,{goto(dest)}\n same => n(over),Hangup()\n")
        return "".join(out)
    if e["fwd_always"]:
        out.append(f" same => n,{goto(e['fwd_always'])}\n same => n(over),Hangup()\n")
        return "".join(out)
    if rec_exts:                  # calls MADE by a recorded phone; calls answered by one are handled by the Dial option below
        cond = " | ".join(f'"${{CHANNEL(endpoint)}}" = "{x}"' for x in rec_exts)
        out.append(f" same => n,ExecIf($[{cond}]?GoSub(fusionvoice-rec,s,1(int,{e['ext']})))\n")
    if e["ext"] in rec_exts:
        out.append(REC_FROM)
    out.append(f" same => n,Dial(PJSIP/{e['ext']},{ring_seconds}{_answer_option([e['ext']], rec_exts)})\n")
    noans = e["fwd_noanswer"] or (f"vm:{e['ext']}" if e["voicemail"] else "hangup")
    if e["fwd_busy"]:
        out.append(f' same => n,GotoIf($["${{DIALSTATUS}}" = "BUSY"]?busy)\n')
        out.append(f" same => n,{goto(noans)}\n")
        out.append(f" same => n(busy),{goto(e['fwd_busy'])}\n")
    else:
        out.append(f" same => n,{goto(noans)}\n")
    out.append(" same => n(over),Hangup()\n")
    return "".join(out)


def gen_dialplan(state, sounds_dir="/var/lib/fusionvoice/sounds", rec_dir="/var/lib/fusionvoice/recordings"):
    s = state["settings"]
    on = [e for e in state["extensions"] if e["enabled"]]
    rec_exts = [e["ext"] for e in on if e["record"]]
    has_rec = bool(rec_exts or any(r["record"] for r in state["inbound"] if r["enabled"]) or any(r["record"] for r in state["outbound"] if r["enabled"])
                   or any(q["record"] for q in state.get("queues", [])))
    trunks = [t for t in state["trunks"] if t["enabled"]]
    out = [HEADER.format(what="dialplan")]
    if has_rec:
        out.append(f"\n[fusionvoice-rec]\nexten => s,1,ExecIf($[\"${{FVREC}}\" != \"\"]?Return())\n same => n,Set(FVREC=1)\n"
                   " same => n,Set(FVFROM=${FILTER(0-9+,${CALLERID(num)})})\n"
                   " same => n,Set(FVFROM=${IF($[\"${FVFROM}\" = \"\"]?hidden:${FVFROM:0:15})})\n"
                   f" same => n,MixMonitor({rec_dir.rstrip('/')}/rec_${{STRFTIME(${{EPOCH}},,%Y%m%d-%H%M%S)}}_${{ARG1}}_${{FVFROM}}_${{ARG2}}_${{FILTER(0-9.,${{UNIQUEID}})}}.wav,b)\n"
                   " same => n,Return()\n")
    if rec_exts:
        answered = " | ".join(f'"${{CHANNEL(endpoint)}}" = "{x}"' for x in rec_exts)
        out.append(f"\n[fusionvoice-ans]\nexten => s,1,GotoIf($[\"${{ARG3}}\" = \"\" & ({answered})]?rec)\n same => n,Return()\n"
                   f" same => n(rec),MixMonitor({rec_dir.rstrip('/')}/rec_${{STRFTIME(${{EPOCH}},,%Y%m%d-%H%M%S)}}_${{ARG1}}_${{ARG2}}_${{CHANNEL(endpoint)}}_${{FILTER(0-9.,${{UNIQUEID}})}}.wav,b)\n"
                   " same => n,Return()\n")
        if any(set(q["members"]) & set(rec_exts) for q in state.get("queues", [])):
            # the same on a queue's agent: app_queue passes no arguments, so the caller hands the values over as inherited variables
            out.append(f"\n[fusionvoice-qans]\nexten => s,1,GotoIf($[\"${{FVQREC}}\" = \"\" & ({answered})]?rec)\n same => n,Return()\n"
                       f" same => n(rec),MixMonitor({rec_dir.rstrip('/')}/rec_${{STRFTIME(${{EPOCH}},,%Y%m%d-%H%M%S)}}_${{FVQKIND}}_${{FVQFROM}}_${{CHANNEL(endpoint)}}_${{FILTER(0-9.,${{UNIQUEID}})}}.wav,b)\n"
                       " same => n,Return()\n")
    # ---- calls between the phones and the echo test
    out.append("\n[fusionvoice-local]\nexten => 600,1,Answer()\n same => n,Wait(1)\n same => n,Echo()\n same => n,Hangup()\n")
    if any(e["voicemail"] for e in on):
        # *97: the caller's OWN mailbox, chosen by the logged-in phone (not by caller ID), and it always asks for the PIN
        out.append("exten => *97,1,Answer()\n same => n,Wait(1)\n same => n,VoiceMailMain(${CHANNEL(endpoint)}@fusionvoice)\n same => n,Hangup()\n")
    for e in on:
        out.append(_gen_ext_local(e, s["ring_seconds"], rec_exts))
    ringable = {e["ext"] for e in on if not e["dnd"] and not e["fwd_always"]}
    away = {e["ext"] for e in on} - ringable
    for g in state["groups"]:
        out.append(_gen_group(g, ringable, rec_exts))
    for q in state.get("queues", []):
        out.append(f"exten => {q['number']},1,NoOp(Queue {q['number']})\n{HOPS} same => n,Answer()\n")
        if q["record"]:
            out.append(f" same => n,GoSub(fusionvoice-rec,s,1(in,q-{q['number']}))\n")
        out.append(_caller_rec(q["number"], rec_exts))
        hook = ""
        if set(q["members"]) & set(rec_exts):
            out.append(REC_FROM + " same => n,Set(__FVQFROM=${FVFROM})\n same => n,Set(__FVQREC=${FVREC})\n"
                       ' same => n,Set(__FVQKIND=${IF($["${FVKIND}" = ""]?int:${FVKIND})})\n')
            hook = ",,fusionvoice-qans"
        out.append(f" same => n,Queue(q-{q['number']},,,,{q['max_wait']}{hook})\n same => n,{goto(q['no_answer'])}\n same => n(over),Hangup()\n")
    for cf in state.get("conferences", []):
        out.append(f"exten => {cf['number']},1,NoOp(Conference {cf['number']})\n{HOPS} same => n,Answer()\n"
                   f"{_caller_rec(cf['number'], rec_exts)}"
                   f" same => n,ConfBridge({cf['number']},conf-{cf['number']}-bridge,conf-{cf['number']}-user)\n same => n(over),Hangup()\n")
    # ---- phones that may call out
    # Asterisk searches a context's own patterns BEFORE its includes, so the outbound patterns live in a second include that comes AFTER the local one:
    # a broad pattern such as _X. can then never take over calls between extensions or the echo test.
    # phones that must be encrypted come in here: a call that did not arrive over TLS is refused
    for plain in sorted({"phone" if e["outbound"] else "local" for e in on if encrypted(state, e)}):
        out.append(f'\n[fusionvoice-secure-{plain}]\nexten => _[0-9*#+]!,1,GotoIf($["${{CHANNEL(pjsip,secure)}}" = "1"]?fusionvoice-{plain},${{EXTEN}},1)\n'
                   " same => n,Hangup(21)\n")
    out.append("\n[fusionvoice-phone]\ninclude => fusionvoice-local\ninclude => fusionvoice-out\n\n[fusionvoice-out]\n")
    if s["outbound_enabled"]:
        usable = {t["id"] for t in trunks}
        for r in state["outbound"]:
            if not r["enabled"] or r["trunk"] not in usable:
                continue
            strip = f":{r['strip']}" if r["strip"] else ""
            # FILTER keeps only dialable characters: a dialled string such as 1&PJSIP/... must never reach Dial()
            number = f"{r['prepend']}${{FILTER(0-9+*#,${{EXTEN{strip}}})}}"
            out.append(f"; {r['name']}\nexten => {r['pattern']},1,NoOp(OUT {r['id']})\n")
            if r["record"]:
                out.append(" same => n,GoSub(fusionvoice-rec,s,1(out,${FILTER(0-9+,${EXTEN}):0:15}))\n")
            elif rec_exts:
                cond = " | ".join(f'"${{CHANNEL(endpoint)}}" = "{x}"' for x in rec_exts)
                out.append(f" same => n,ExecIf($[{cond}]?GoSub(fusionvoice-rec,s,1(out,${{FILTER(0-9+,${{EXTEN}}):0:15}})))\n")
            out.append(f" same => n,Dial(PJSIP/{number}@{r['trunk']},60)\n same => n,Hangup()\n")
    else:
        out.append("; outbound calls are switched OFF in the web page\n")
    # ---- incoming: one entry context per trunk, then the shared rule list
    for t in trunks:
        out.append(f"\n[fusionvoice-in-{t['id']}]\nexten => s,1,NoOp(Incoming call on trunk {t['id']})\n")
        if t["kind"] == "bridge" and t["caller_header"]:
            h = t["caller_header"]
            out.append(f' same => n,Set(FVCID=${{FILTER(0-9+,${{PJSIP_HEADER(read,{h})}})}})\n same => n,ExecIf($["${{FVCID}}" != ""]?Set(CALLERID(num)=${{FVCID}}))\n')
        out.append(" same => n,Goto(fusionvoice-inbound,s,1)\nexten => _.,1,Goto(s,1)\n")
    out.append("\n[fusionvoice-inbound]\nexten => s,1,NoOp(Inbound rules)\n")
    if rec_exts:
        out.append(" same => n,Set(FVKIND=in)\n")
    rules = [r for r in state["inbound"] if r["enabled"]]
    tids = {t["id"] for t in trunks}
    for i, r in enumerate(rules):
        conds = []
        if r["trunk"]:
            conds.append('"${CHANNEL(endpoint)}" = "%s"' % r["trunk"])
        if r["callers"]:
            conds.append("(%s)" % _cond_callers(r["callers"]))
        label = f"r{i}"
        if conds:
            out.append(f" same => n,GotoIf($[{' & '.join(conds)}]?{label})\n")
        else:
            out.append(f" same => n,Goto({label})\n")
    out.append(" same => n,Goto(nobody)\n")
    for i, r in enumerate(rules):
        secs = r["seconds"] or s["ring_seconds"]
        ring = [x for x in r["ring"] if x in ringable]
        out.append(f"; rule {r['id']}: {r['name']}\n")
        prefix = f" same => n(r{i}),GoSub(fusionvoice-rec,s,1(in,{r['id']}))\n same => n," if r["record"] else f" same => n(r{i}),"
        if r["to"]:
            out.append(f"{prefix}{goto(r['to'])}\n")
            continue
        gone = [x for x in r["ring"] if x in away]
        if ring:
            if set(ring) & set(rec_exts):
                out.append(prefix + REC_FROM[len(" same => n,"):])
                prefix = " same => n,"
            out.append(f"{prefix}Dial({'&'.join('PJSIP/' + x for x in ring)},{secs}{_answer_option(ring, rec_exts)})\n")
        elif gone:                  # every ticked phone forwards or does not want to be disturbed: its own choice applies
            out.append(f"{prefix}Goto(fusionvoice-local,{gone[0]},1)\n")
        else:
            out.append(f"{prefix}NoOp(no extension to ring)\n")
        na = r["no_answer"]
        out.append(f" same => n,Goto(end-{na},1)\n" if na in NO_ANSWER else f" same => n,{goto(na)}\n")
    out.append(" same => n(nobody),NoOp(no inbound rule matched)\n same => n,Goto(end-congestion,1)\n")
    out.append("exten => end-hangup,1,Hangup()\nexten => end-busy,1,Busy(20)\n same => n,Hangup()\nexten => end-congestion,1,Congestion(20)\n same => n,Hangup()\n")
    for t in state["schedules"]:
        out.append(_gen_schedule(t))
    for m in state.get("ivrs", []):
        out.append(_gen_ivr(m, on, sounds_dir))
    boxes = [e["ext"] for e in on if e["voicemail"]]
    if boxes:
        out.append("\n[fusionvoice-vm]\n")
        for x in boxes:
            out.append(f'exten => {x},1,VoiceMail({x}@fusionvoice,${{IF($["${{DIALSTATUS}}" = "BUSY"]?b:u)}})\n same => n,Hangup()\n')
    if not tids:
        out.append("; no trunk is enabled: nothing can come in from outside\n")
    return "".join(out)


def gen_voicemail(state):
    out = [HEADER.format(what="voicemail boxes")]
    # passwordlocation=spooldir: a PIN changed from the phone is kept next to the messages, Asterisk never rewrites this file
    out.append("\n[general]\nformat=wav\nmaxmsg=50\nmaxsecs=180\nminsecs=2\nmaxlogins=3\nminpassword=6\npasswordlocation=spooldir\npollmailboxes=yes\npollfreq=30\n")
    out.append("\n[fusionvoice]\n")
    for e in state["extensions"]:
        if e["enabled"] and e["voicemail"]:
            out.append(f"{e['ext']} => {e['vm_pin']},{e['name']}\n")
    return "".join(out)


def gen_base_hint(state, tls=False):
    """settings Asterisk needs outside the PJSIP objects (kept in a separate small file so the installer can wire it once)"""
    s = state["settings"]
    out = [HEADER.format(what="transport settings")]
    out.append(f"\n[transport-udp]\ntype=transport\nprotocol=udp\nbind=0.0.0.0:{s['sip_port']}\n")
    if s["external_address"]:
        out.append(f"external_media_address={s['external_address']}\nexternal_signaling_address={s['external_address']}\n")
    for n in s["local_nets"]:
        out.append(f"local_net={n}\n")
    if tls:
        # verify_server: a phone company's certificate is checked against the system's list before anything is sent to it
        out.append(f"\n[transport-tls]\ntype=transport\nprotocol=tls\nbind=0.0.0.0:{TLS_PORT}\ncert_file={TLS_CERT}\npriv_key_file={TLS_KEY}\n"
                   "method=tlsv1_2\nverify_server=yes\nca_list_file=/etc/ssl/certs/ca-certificates.crt\n")
        if s["external_address"]:
            out.append(f"external_media_address={s['external_address']}\nexternal_signaling_address={s['external_address']}\n")
        for n in s["local_nets"]:
            out.append(f"local_net={n}\n")
    extra = {t["listen_port"] for t in state.get("trunks", []) if t["enabled"] and t["kind"] == "bridge" and t.get("listen_port")}
    for p in sorted(extra - {s["sip_port"]}):
        out.append(f"\n[transport-box-{p}]\ntype=transport\nprotocol=udp\nbind=127.0.0.1:{p}\n")
    return "".join(out)


def gen_rtp(state):
    s = state["settings"]
    return HEADER.format(what="audio ports") + f"\n[general]\nrtpstart={s['rtp_start']}\nrtpend={s['rtp_end']}\n"


def gen_queues(state):
    out = [HEADER.format(what="call queues"), "\n[general]\npersistentmembers=yes\nmonitor-type=MixMonitor\n"]
    # a phone on do-not-disturb or with "forward all" takes no queue calls
    on = {e["ext"] for e in state["extensions"] if e["enabled"] and not e["dnd"] and not e["fwd_always"]}
    for q in state.get("queues", []):
        out.append(f"\n[q-{q['number']}]\nmusicclass=default\nstrategy={q['strategy']}\ntimeout={q['timeout']}\nretry=3\nwrapuptime=5\n"
                   f"announce-frequency={30 if q['announce_pos'] else 0}\nannounce-holdtime=no\nannounce-position={'yes' if q['announce_pos'] else 'no'}\n"
                   "joinempty=yes\nleavewhenempty=no\nringinuse=no\n")
        for m in q["members"]:
            if m in on:
                out.append(f"member => PJSIP/{m}\n")
    return "".join(out)


def gen_confbridge(state, rec_dir="/var/lib/fusionvoice/recordings"):
    out = [HEADER.format(what="conference rooms"),
           "\n[general]\n\n[default_bridge]\ntype=bridge\nvideo_mode=follow_talker\n\n"
           "[default_user]\ntype=user\nmusic_on_hold_when_empty=yes\nannounce_user_count=yes\nannounce_join_leave=yes\ndsp_drop_silence=yes\n"]
    for cf in state.get("conferences", []):
        out.append(f"\n[conf-{cf['number']}-bridge]\ntype=bridge\nmax_members=50\nvideo_mode=follow_talker\n")
        if cf["record"]:
            out.append(f"record_conference=yes\nrecord_file={rec_dir.rstrip('/')}/conf_{cf['number']}.wav\n")
        out.append(f"\n[conf-{cf['number']}-user]\ntype=user\n"
                   f"music_on_hold_when_empty={'yes' if cf['wait_music'] else 'no'}\n"
                   f"announce_only_user={'yes' if cf['announce'] else 'no'}\n"
                   f"announce_user_count={'yes' if cf['announce'] else 'no'}\n"
                   f"announce_join_leave={'yes' if cf['announce'] else 'no'}\ndsp_drop_silence=yes\n")
        if cf["pin"]:
            out.append(f"pin={cf['pin']}\n")
    return "".join(out)
