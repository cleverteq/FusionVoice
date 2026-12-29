"""fusionvoice.helper - the only thing that changes the phone system. The web page asks it; it owns the state file and the generated Asterisk files.

A change is: copy the state -> apply the operation with strict checks -> generate the files -> write the changed ones -> reload only what changed ->
CHECK that Asterisk really loaded them -> save the state. If the check fails, the old files are put back and the state is not touched.
"""
import base64
import copy
import json
import os
import re
import shutil
import subprocess
import threading
import time
import wave

from . import astinfo as A
from . import backup as B
from . import rules as R
from . import wiring

CALL_TAIL = 200_000          # how much of the call record file is read (bytes)
LOG_TAIL = 60_000
# "pjsip reload" is only a shortcut from Asterisk's sample cli_aliases.conf, which a self-built Asterisk does not have: name the modules themselves
PJSIP_RELOAD = ("module reload res_pjsip.so res_pjsip_authenticator_digest.so res_pjsip_endpoint_identifier_ip.so res_pjsip_mwi.so "
                "res_pjsip_outbound_registration.so")
FOLDERS = ("INBOX", "Urgent", "Old", "Work", "Family", "Friends")          # the folders Asterisk uses inside a mailbox
MSG_RE = re.compile(r"msg[0-9]{4}")
REC_RE = B.REC_RE


class HelperError(Exception):
    """a refusal or failure that is safe to show to the user"""


def asterisk_cli(cmd, timeout=30):
    p = subprocess.run(["/usr/sbin/asterisk", "-rx", cmd], stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
    return p.stdout.decode("utf-8", "replace")


def _find(items, key, value, what):
    for x in items:
        if x[key] == value:
            return x
    raise HelperError(f"That {what} does not exist.")


class Helper:
    def __init__(self, state_path, gen_dir, ast=asterisk_cli, cdr_path="/var/log/asterisk/cdr-csv/Master.csv",
                 log_path="/var/log/asterisk/messages.log", settle=1.0, owner=None, vm_dir="/var/spool/asterisk/voicemail",
                 update_status="/var/lib/fusionvoice-update/status.json", transfer_dir="/var/lib/fusionvoice-transfer"):
        self.transfer_dir = transfer_dir
        # the helper only leaves a one-word request for the root update service, and reads what that service reports
        self.update_status, self.update_request = update_status, os.path.join(os.path.dirname(state_path), "update-request")
        self.sounds_dir = os.path.join(os.path.dirname(state_path), "sounds")
        self.rec_dir = os.path.join(os.path.dirname(state_path), "recordings")
        self.vm_dir = vm_dir
        self.state_path, self.gen_dir, self.ast, self.owner = state_path, gen_dir, ast, owner
        self.cdr_path, self.log_path, self.settle = cdr_path, log_path, settle
        self.lock = threading.Lock()
        self.restart_needed = False

    # ---------------------------------------------------------------- state
    def load(self):
        try:
            with open(self.state_path, encoding="utf-8") as f:
                return R.clean_state(json.load(f))
        except FileNotFoundError:
            return R.clean_state({})

    def save(self, state):
        tmp = self.state_path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=1)
        os.replace(tmp, self.state_path)

    # ---------------------------------------------------------------- apply
    def running(self):
        return A.uptime(self.ast("core show uptime seconds")) is not None

    def _reload(self, changed):
        """-> the commands Asterisk did not know (empty list = all ran)"""
        commands = [cmd for name, cmd in (("voicemail.conf", "voicemail reload"),
                                          ("queues.conf", "module reload app_queue.so"),
                                          ("confbridge.conf", "module reload app_confbridge.so"),
                                          ("pjsip.conf", PJSIP_RELOAD),        # phones lose their registration until they register again
                                          ("extensions.conf", "dialplan reload"),
                                          ("rtp.conf", "module reload res_rtp_asterisk.so")) if name in changed]
        return [f"Asterisk does not know '{cmd.split(' res_')[0].split(' app_')[0]}'" for cmd in commands if "No such command" in self.ast(cmd, 60)]

    def problems(self, state):
        """what Asterisk did NOT load from the files of this state (empty list = all good)"""
        bad = []
        have = A.endpoints(self.ast("pjsip show endpoints"))
        want = [e["ext"] for e in state["extensions"] if e["enabled"]] + [t["id"] for t in state["trunks"] if t["enabled"]]
        bad += [f"{x} is missing" for x in want if x not in have]
        boxes = [e["ext"] for e in state["extensions"] if e["enabled"] and e["voicemail"]]
        if boxes:
            loaded = A.mailboxes(self.ast("voicemail show users for fusionvoice"))
            bad += [f"voicemail {x} is missing" for x in boxes if x not in loaded]
        context = None
        expected = {}
        for line in R.gen_dialplan(state, sounds_dir=self.sounds_dir, rec_dir=self.rec_dir).splitlines():
            m = re.match(r"^\[([^\]]+)\]", line)
            if m:
                context = m.group(1)
                expected[context] = 0
            elif context and (line.startswith("exten =>") or line.startswith(" same =>")):
                expected[context] += 1
        for name, n in expected.items():
            if n == 0:
                continue                           # a context that only holds includes, or an empty one
            got = A.priorities(self.ast(f"dialplan show {name}"))
            if got != n:
                bad.append(f"dialplan {name}: {got} lines loaded, {n} expected")
        return bad

    def apply(self, state, force=False):
        """-> list of changed files; raises HelperError and puts the old files back when Asterisk does not accept the new ones"""
        if not self.running():
            raise HelperError("Asterisk is not running, so nothing was changed.")
        os.makedirs(self.rec_dir, mode=0o750, exist_ok=True)
        texts = wiring.generated(state, sounds_dir=self.sounds_dir, rec_dir=self.rec_dir)
        old = {name: wiring.read(os.path.join(self.gen_dir, name)) for name in texts}
        changed = [n for n in texts if texts[n] != old[n]]
        if force:
            changed = list(texts)
        for name in changed:
            wiring.write(os.path.join(self.gen_dir, name), texts[name], self.owner)
        try:
            unknown = self._reload(changed)
            time.sleep(self.settle if changed else 0)
            bad = unknown + (self.problems(state) if changed else [])
            if bad and self.settle:
                time.sleep(2)                      # a slow reload gets one more look
                bad = unknown + self.problems(state)
        except (OSError, subprocess.TimeoutExpired) as e:
            bad = [f"the check could not run ({type(e).__name__})"]
        if bad:
            for name in changed:
                wiring.write(os.path.join(self.gen_dir, name), old[name], self.owner)
            self._reload(changed)
            raise HelperError("Asterisk did not accept the change, the previous settings are back: " + "; ".join(bad[:5]))
        if "transport.conf" in changed:
            self.restart_needed = True             # a network port or address cannot be changed by a reload
        return changed

    def commit(self, state, new):
        """`new` must survive cleaning unchanged: nothing may be silently dropped between what was asked and what is written"""
        for dest in _destinations(new):
            if not R.dest_exists(dest, new):
                users = R.users_of(new, dest)
                raise HelperError(f"'{dest}' is still used by: {', '.join(users[:5])}. Change that first." if R.dest_exists(dest, state)
                                  else f"The destination '{dest}' does not exist.")
        loop = R.find_loop(new)
        if loop:
            raise HelperError(f"'{loop}' would send the call back to itself. Choose another destination.")
        clean = R.clean_state(new)
        for key in ("extensions", "trunks", "inbound", "outbound", "groups", "schedules", "ivrs", "queues", "conferences"):
            if clean[key] != new[key]:
                raise HelperError(f"Internal check failed: an entry of {key} would be changed or lost. Nothing was changed.")
        changed = self.apply(clean)
        self.save(clean)
        return {"changed": changed, "restart_needed": self.restart_needed}

    # ---------------------------------------------------------------- read operations
    def op_status(self, state, req):
        up = A.uptime(self.ast("core show uptime seconds"))
        if up is None:
            return {"asterisk": {"up": False}, "restart_needed": self.restart_needed}
        contacts = A.contacts(self.ast("pjsip show contacts"))
        regs = A.registrations(self.ast("pjsip show registrations"))
        trunks = []
        for t in state["trunks"]:
            c = contacts.get(t["id"])
            trunks.append({"id": t["id"], "name": t["name"], "enabled": t["enabled"], "registration": regs.get(t["id"]),
                           "reachable": bool(c and c["status"] in A.UP_STATES)})
        phones = [e for e in state["extensions"] if e["enabled"]]
        return {"asterisk": {"up": True, "uptime": up, "calls": len(A.channels(self.ast("core show channels concise")))},
                "phones": {"total": len(phones), "registered": sum(1 for e in phones if e["ext"] in contacts and contacts[e["ext"]]["status"] in A.UP_STATES)},
                "trunks": trunks, "problems": self.problems(state), "restart_needed": self.restart_needed}

    def op_get(self, state, req):
        """the whole configuration for the web page, WITHOUT digests and trunk secrets"""
        contacts = A.contacts(self.ast("pjsip show contacts"))
        out = copy.deepcopy(state)
        for e in out["extensions"]:
            del e["md5"], e["vm_pin"]
            c = contacts.get(e["ext"])
            e["contact"], e["registered"] = c, bool(c and c["status"] in A.UP_STATES)
        for t in out["trunks"]:
            t["has_secret"] = bool(t.pop("secret"))
        return out

    def op_active(self, state, req):
        return {"calls": A.channels(self.ast("core show channels concise"))}

    def _tail(self, path, size, what):
        try:
            with open(path, "rb") as f:
                f.seek(0, 2)
                end = f.tell()
                f.seek(max(0, end - size))
                text = f.read().decode("utf-8", "replace")
        except FileNotFoundError:
            return ""
        except OSError as e:
            raise HelperError(f"Cannot read the {what} ({type(e).__name__}).")
        return text.split("\n", 1)[-1] if end > size else text

    def op_calls(self, state, req):
        return {"calls": A.cdr_rows(self._tail(self.cdr_path, CALL_TAIL, "call records"), req.get("limit", 50)), "note": "times are UTC"}

    def op_log(self, state, req):
        n = max(5, min(int(req.get("lines", 60)), 200))
        return {"lines": [A.redact(x) for x in self._tail(self.log_path, LOG_TAIL, "log").splitlines()[-n:]]}

    # ---------------------------------------------------------------- extensions
    def op_ext_create(self, state, req):
        new = copy.deepcopy(state)
        if len(new["extensions"]) >= R.MAX_EXTENSIONS:
            raise HelperError(f"At most {R.MAX_EXTENSIONS} extensions.")
        taken = [{"ext": x["number"]} for x in new["groups"] + new["queues"] + new["conferences"]]
        ext = R.check_ext(req["ext"]) if req.get("ext") else R.next_free(new["extensions"] + taken)
        if any(e["ext"] == ext for e in new["extensions"] + taken):
            raise HelperError("That number is already used by an extension, group, queue or conference room.")
        password, now = R.new_password(), int(time.time())
        voicemail = _flag(req, "voicemail", False)
        pin = R.new_pin() if voicemail else ""
        new["extensions"].append({"ext": ext, "name": R.check_label(req.get("name"), "Name"), "device": R.check_label(req.get("device", "Phone"), "Device"),
                                  "enabled": True, "outbound": _flag(req, "outbound", True), "voicemail": voicemail, "vm_pin": pin,
                                  "dnd": _flag(req, "dnd", False), "fwd_always": R.check_dest(req.get("fwd_always", "")),
                                  "fwd_busy": R.check_dest(req.get("fwd_busy", "")), "fwd_noanswer": R.check_dest(req.get("fwd_noanswer", "")),
                                  "record": _flag(req, "record", False), "email": R.check_email(req.get("email", "")), "encrypted": _flag(req, "encrypted", False),
                                  "md5": R.md5_cred(ext, password), "created": now, "updated": now})
        new["extensions"].sort(key=lambda x: x["ext"])
        done = self.commit(state, new)
        self._forget_mailbox(ext)                       # a new phone never inherits an earlier owner's messages
        return {**done, "ext": ext, "password": password, **({"pin": pin} if pin else {})}

    def op_ext_update(self, state, req):
        new = copy.deepcopy(state)
        e = _find(new["extensions"], "ext", req.get("ext"), "extension")
        if "name" in req:
            e["name"] = R.check_label(req["name"], "Name")
        if "device" in req:
            e["device"] = R.check_label(req["device"], "Device")
        for key in ("enabled", "outbound", "voicemail", "dnd", "record", "encrypted"):
            if key in req:
                e[key] = _flag(req, key, e[key])
        for key in ("fwd_always", "fwd_busy", "fwd_noanswer"):
            if key in req:
                e[key] = R.check_dest(req[key])
        if "email" in req:
            e["email"] = R.check_email(req["email"])
        pin = ""
        if e["voicemail"] and not e["vm_pin"]:
            e["vm_pin"] = pin = R.new_pin()
        e["updated"] = int(time.time())
        return {**self.commit(state, new), "ext": e["ext"], **({"pin": pin} if pin else {})}

    def op_ext_pin(self, state, req):
        new = copy.deepcopy(state)
        e = _find(new["extensions"], "ext", req.get("ext"), "extension")
        if not e["voicemail"]:
            raise HelperError("Voicemail is switched off for this phone.")
        e["vm_pin"], e["updated"] = R.new_pin(), int(time.time())
        done = self.commit(state, new)
        secret = os.path.join(self._mailbox(e["ext"]), "secret.conf")     # a PIN chosen on the phone would override the new one
        if os.path.exists(secret):
            os.remove(secret)
        return {**done, "ext": e["ext"], "pin": e["vm_pin"]}

    def op_ext_password(self, state, req):
        new = copy.deepcopy(state)
        e = _find(new["extensions"], "ext", req.get("ext"), "extension")
        password = R.new_password()
        e["md5"], e["updated"] = R.md5_cred(e["ext"], password), int(time.time())
        return {**self.commit(state, new), "ext": e["ext"], "password": password}

    def op_ext_delete(self, state, req):
        new = copy.deepcopy(state)
        e = _find(new["extensions"], "ext", req.get("ext"), "extension")
        new["extensions"].remove(e)
        for rule in new["inbound"]:
            rule["ring"] = [x for x in rule["ring"] if x != e["ext"]]
        for group in new["groups"]:
            group["members"] = [x for x in group["members"] if x != e["ext"]]
        for queue in new["queues"]:
            queue["members"] = [x for x in queue["members"] if x != e["ext"]]
        done = self.commit(state, new)
        self._forget_mailbox(e["ext"])
        return {**done, "ext": e["ext"]}

    # ---------------------------------------------------------------- backup and restore (the phone part; docs/BACKUP.md)
    def _transfer(self, name, ext=".tar"):
        if not re.fullmatch(r"[a-f0-9]{32}", str(name)):
            raise HelperError("unknown operation")
        return os.path.join(self.transfer_dir, str(name) + ext)

    def op_backup_export(self, state, req):
        path = self._transfer(req.get("name"))
        B.pack_phone(state, os.path.join(self.vm_dir, "fusionvoice"), self.cdr_path, path, sounds_dir=self.sounds_dir, rec_dir=self.rec_dir,
                     settings_only=req.get("settings_only") is True)
        os.chmod(path, 0o640)
        return {"size": os.path.getsize(path)}

    def op_backup_import(self, state, req):
        path = self._transfer(req.get("name"))
        if A.channels(self.ast("core show channels concise")):
            raise HelperError("A call is in progress. Restore when nobody is on the phone.")
        staging = os.path.join(self.vm_dir, ".fusionvoice-restore")
        shutil.rmtree(staging, ignore_errors=True)
        try:
            raw = B.unpack_phone(path, staging)
            new = R.clean_state(raw)
            for key in ("extensions", "trunks", "inbound", "outbound", "groups", "schedules", "ivrs", "queues", "conferences"):
                if len(new[key]) != len(raw.get(key, [])):
                    raise HelperError(f"The backup holds entries of {key} that are not valid. Nothing was changed.")
            self.commit(state, new)                      # the usual checked change: refused by Asterisk -> nothing changes
            if os.path.exists(os.path.join(staging, "settings-only")):     # messages on the box stay; PINs and greetings are put back
                shutil.copytree(os.path.join(staging, "voicemail"), os.path.join(self.vm_dir, "fusionvoice"), dirs_exist_ok=True)
            else:
                self._swap_dir(os.path.join(staging, "voicemail"), os.path.join(self.vm_dir, "fusionvoice"))
            self._swap_dir(os.path.join(staging, "sounds"), self.sounds_dir)
            os.makedirs(self.rec_dir, mode=0o750, exist_ok=True)     # recordings are added, never removed, by a restore
            for n in os.listdir(os.path.join(staging, "recordings")):
                shutil.copyfile(os.path.join(staging, "recordings", n), os.path.join(self.rec_dir, n))
            history = os.path.join(staging, "cdr.csv")
            if os.path.exists(history):
                shutil.copyfile(history, self.cdr_path)
            self.ast("voicemail reload", 60)             # reads the PINs people changed on their phones
            if any(state["settings"][k] != new["settings"][k] for k in ("sip_port", "rtp_start", "rtp_end", "provider_nets", "encrypt_all")) and os.path.exists(self.update_status):
                self._ask_updater("network")
            if self.restart_needed:
                self.op_restart(new, {})
        except B.BackupError as e:
            raise HelperError(str(e))
        finally:
            shutil.rmtree(staging, ignore_errors=True)
        return {"restored": {key: len(new[key]) for key in ("extensions", "trunks", "inbound", "outbound", "groups", "schedules", "ivrs", "queues", "conferences")}}

    def _swap_dir(self, incoming, live):
        new_dir, old = live + ".new", live + ".old"
        shutil.rmtree(new_dir, ignore_errors=True)
        shutil.rmtree(old, ignore_errors=True)
        shutil.copytree(incoming, new_dir)     # copy onto the target filesystem first (systemd ReadWritePaths are separate mounts)
        had = os.path.isdir(live)
        if had:
            os.rename(live, old)
        try:
            os.rename(new_dir, live)
        except OSError:
            if had:
                os.rename(old, live)
            shutil.rmtree(new_dir, ignore_errors=True)
            raise
        shutil.rmtree(old, ignore_errors=True)

    # ---------------------------------------------------------------- updates
    def op_update_status(self, state, req):
        try:
            with open(self.update_status, encoding="utf-8") as f:
                data = json.load(f)
            if os.path.exists("/var/run/reboot-required"):
                data["reboot_required"] = True
            return {"update": data}
        except (OSError, ValueError):
            return {"update": {"configured": False}}

    def _ask_updater(self, word):
        if not os.path.exists(self.update_status):
            raise HelperError("The update service is not installed on this box.")
        with open(self.update_request, "w", encoding="ascii") as f:
            f.write(word + "\n")
        return {"asked": word}

    def op_update_source(self, state, req):
        """where this box looks for new versions; releases must still be signed with the key inside the box"""
        url = str(req.get("url", "")).strip()
        if url and not re.fullmatch(r"https://[!-~]{1,300}", url):
            raise HelperError("The update address must start with https:// and contain no spaces.")
        return self._ask_updater(f"source {'on' if req.get('auto') is True else 'off'} {url or '-'}")

    def op_update_previous(self, state, req):
        if A.channels(self.ast("core show channels concise")):
            raise HelperError("A call is in progress. Change the version when nobody is on the phone.")
        return self._ask_updater("previous")

    def op_factory_reset(self, state, req):
        """everything back to how it came; only the root service can do it, and it is asked with one word"""
        if req.get("confirm") != "ERASE":
            raise HelperError("Type ERASE to confirm.")
        if A.channels(self.ast("core show channels concise")):
            raise HelperError("A call is in progress. Reset when nobody is on the phone.")
        return self._ask_updater("factory-reset")

    def op_update_check(self, state, req):
        return self._ask_updater("check")

    def op_update_install(self, state, req):
        return self._ask_updater("install")

    def op_update_os(self, state, req):
        return self._ask_updater("os")

    def op_update_reboot(self, state, req):
        if A.channels(self.ast("core show channels concise")):
            raise HelperError("A call is in progress. Restart when nobody is on the phone.")
        return self._ask_updater("reboot")

    def op_update_upload(self, state, req):
        path = self._transfer(req.get("name"), ".fvfw")
        if not os.path.isfile(path):
            raise HelperError("The uploaded firmware file is missing.")
        if A.channels(self.ast("core show channels concise")):
            os.remove(path)
            raise HelperError("A call is in progress. Update when nobody is on the phone.")
        try:
            return self._ask_updater("upload " + str(req["name"]) + (" older" if req.get("older") is True else ""))
        except HelperError:
            if os.path.exists(path):
                os.remove(path)
            raise

    # ---------------------------------------------------------------- voicemail messages
    def _mailbox(self, ext):
        return os.path.join(self.vm_dir, "fusionvoice", R.check_ext(ext))

    def _forget_mailbox(self, ext):
        shutil.rmtree(self._mailbox(ext), ignore_errors=True)

    @staticmethod
    def _message_info(path):
        with open(path, encoding="utf-8", errors="replace") as f:
            d = dict(x.rstrip("\n").split("=", 1) for x in f if "=" in x and not x.startswith(";"))
        caller = d.get("callerid", "")
        m = re.search(r"<([^>]*)>", caller)
        number = (m.group(1) if m else caller).strip().strip('"')
        return {"from": "" if number.lower() == "unknown" else number[:40], "time": int(d.get("origtime") or 0), "seconds": int(d.get("duration") or 0)}

    def op_voicemail_list(self, state, req):
        rows = []
        for e in state["extensions"]:
            for folder in FOLDERS:
                path = os.path.join(self._mailbox(e["ext"]), folder)
                try:
                    names = sorted(os.listdir(path))
                except FileNotFoundError:
                    continue
                except OSError as err:
                    raise HelperError(f"Cannot read the voicemail ({type(err).__name__}).")
                for name in names:
                    if not (name.endswith(".txt") and MSG_RE.fullmatch(name[:-4])):
                        continue
                    try:
                        info = self._message_info(os.path.join(path, name))
                    except (OSError, ValueError):
                        continue                # being written or moved at this moment
                    rows.append({"box": e["ext"], "folder": folder, "msg": name[:-4], "new": folder in ("INBOX", "Urgent"), **info})
        rows.sort(key=lambda r: r["time"], reverse=True)
        return {"messages": rows[:500]}

    def _message(self, state, req):
        """-> (folder path, message name) after checking that it is still the message the caller means"""
        e = _find(state["extensions"], "ext", req.get("box"), "extension")
        folder, msg = req.get("folder"), str(req.get("msg", ""))
        if folder not in FOLDERS or not MSG_RE.fullmatch(msg):
            raise HelperError("That message does not exist.")
        path = os.path.join(self._mailbox(e["ext"]), folder)
        try:
            info = self._message_info(os.path.join(path, msg + ".txt"))
        except (OSError, ValueError):
            raise HelperError("That message does not exist any more. Reload the page.")
        if str(info["time"]) != str(req.get("time")):
            raise HelperError("The messages have changed meanwhile. Reload the page.")
        return path, msg

    def op_voicemail_audio(self, state, req):
        path, msg = self._message(state, req)
        try:
            with open(os.path.join(path, msg + ".wav"), "rb") as f:
                data = f.read(8_000_000)
        except OSError:
            raise HelperError("The recording of this message is missing.")
        return {"data": base64.b64encode(data).decode()}

    def op_voicemail_delete(self, state, req):
        path, msg = self._message(state, req)
        for name in os.listdir(path):
            if name.startswith(msg + "."):
                os.remove(os.path.join(path, name))
        # Asterisk expects the messages of a folder to be numbered without gaps: move the later ones down
        rest = sorted({n.split(".")[0] for n in os.listdir(path) if MSG_RE.fullmatch(n.split(".")[0])})
        for i, old in enumerate(rest):
            new = f"msg{i:04d}"
            if old != new:
                for name in os.listdir(path):
                    if name.startswith(old + "."):
                        os.replace(os.path.join(path, name), os.path.join(path, new + name[len(old):]))
        return {"deleted": True}

    # ---------------------------------------------------------------- trunks
    def op_trunk_save(self, state, req):
        new = copy.deepcopy(state)
        data = req.get("trunk")
        if not isinstance(data, dict):
            raise HelperError("The line is missing.")
        current = next((t for t in new["trunks"] if t["id"] == data.get("id")), None)
        if not current and len(new["trunks"]) >= R.MAX_TRUNKS:
            raise HelperError(f"At most {R.MAX_TRUNKS} outside lines.")
        # the stored secret is kept only while the trunk still points to the same server: otherwise it would be sent to a different one
        same_server = current and current["host"] == data.get("host") and current["port"] == data.get("port", current["port"])
        trunk = R.check_trunk(data, keep_secret=current["secret"] if same_server else None)
        if current:
            new["trunks"][new["trunks"].index(current)] = trunk
        else:
            new["trunks"].append(trunk)
        return {**self.commit(state, new), "id": trunk["id"]}

    def op_trunk_delete(self, state, req):
        new = copy.deepcopy(state)
        t = _find(new["trunks"], "id", req.get("id"), "trunk")
        used = [r["name"] for r in new["inbound"] + new["outbound"] if r["trunk"] == t["id"]]
        if used:
            raise HelperError("This line is used by the rules: " + ", ".join(used[:5]) + ". Change or delete them first.")
        new["trunks"].remove(t)
        return {**self.commit(state, new), "id": t["id"]}

    # ---------------------------------------------------------------- rules
    def _rule_save(self, state, req, key, check):
        new = copy.deepcopy(state)
        data = req.get("rule")
        _record_flag(data)
        rule = check(data, {t["id"] for t in new["trunks"]})
        if key == "inbound":
            unknown = [x for x in rule["ring"] if x not in {e["ext"] for e in new["extensions"]}]
            if unknown:
                raise HelperError("These extensions do not exist: " + ", ".join(unknown))
        if key == "outbound":
            twin = next((r for r in new[key] if r["id"] != rule["id"] and r["pattern"].lstrip("_") == rule["pattern"].lstrip("_")), None)
            if twin:
                raise HelperError(f"The rule '{twin['name']}' already uses this dial pattern.")
        ids = [r["id"] for r in new[key]]
        if rule["id"] in ids:
            new[key][ids.index(rule["id"])] = rule
        else:
            if len(ids) >= R.MAX_RULES:
                raise HelperError(f"At most {R.MAX_RULES} rules.")
            new[key].append(rule)
        return {**self.commit(state, new), "id": rule["id"]}

    def _rule_delete(self, state, req, key):
        new = copy.deepcopy(state)
        new[key].remove(_find(new[key], "id", req.get("id"), "rule"))
        return {**self.commit(state, new), "id": req["id"]}

    def _rule_order(self, state, req, key):
        new = copy.deepcopy(state)
        ids = req.get("ids")
        by_id = {r["id"]: r for r in new[key]}
        if not isinstance(ids, list) or sorted(map(str, ids)) != sorted(by_id):
            raise HelperError("The new order must list every rule exactly once.")
        new[key] = [by_id[i] for i in ids]
        return self.commit(state, new)

    def op_inbound_save(self, state, req):
        return self._rule_save(state, req, "inbound", R.check_inbound_rule)

    def op_inbound_delete(self, state, req):
        return self._rule_delete(state, req, "inbound")

    def op_inbound_order(self, state, req):
        return self._rule_order(state, req, "inbound")

    def op_outbound_save(self, state, req):
        return self._rule_save(state, req, "outbound", R.check_outbound_rule)

    def op_outbound_delete(self, state, req):
        return self._rule_delete(state, req, "outbound")

    def op_outbound_order(self, state, req):
        return self._rule_order(state, req, "outbound")

    # ---------------------------------------------------------------- ring groups, queues, conferences, office hours
    def _taken_numbers(self, state, kind="", own=""):
        taken = {e["ext"] for e in state["extensions"]}
        for k in ("groups", "queues", "conferences"):
            for item in state[k]:
                if not (k == kind and item["number"] == own):
                    taken.add(item["number"])
        return taken

    def op_group_save(self, state, req):
        new = copy.deepcopy(state)
        group = R.check_group(req.get("group"))
        have = {e["ext"] for e in new["extensions"]}
        if group["number"] in self._taken_numbers(new, "groups", group["number"]):
            raise HelperError("That number is already in use.")
        unknown = [m for m in group["members"] if m not in have]
        if unknown:
            raise HelperError("These extensions do not exist: " + ", ".join(unknown))
        numbers = [g["number"] for g in new["groups"]]
        if group["number"] in numbers:
            new["groups"][numbers.index(group["number"])] = group
        elif len(numbers) >= R.MAX_GROUPS:
            raise HelperError(f"At most {R.MAX_GROUPS} ring groups.")
        else:
            new["groups"].append(group)
        return {**self.commit(state, new), "number": group["number"]}

    def op_group_delete(self, state, req):
        new = copy.deepcopy(state)
        new["groups"].remove(_find(new["groups"], "number", req.get("number"), "ring group"))
        return {**self.commit(state, new), "number": req["number"]}

    def op_queue_save(self, state, req):
        new = copy.deepcopy(state)
        _record_flag(req.get("queue"))
        q = R.check_queue(req.get("queue"))
        have = {e["ext"] for e in new["extensions"]}
        if q["number"] in self._taken_numbers(new, "queues", q["number"]):
            raise HelperError("That number is already in use.")
        unknown = [m for m in q["members"] if m not in have]
        if unknown:
            raise HelperError("These extensions do not exist: " + ", ".join(unknown))
        numbers = [x["number"] for x in new["queues"]]
        if q["number"] in numbers:
            new["queues"][numbers.index(q["number"])] = q
        elif len(numbers) >= R.MAX_QUEUES:
            raise HelperError(f"At most {R.MAX_QUEUES} call queues.")
        else:
            new["queues"].append(q)
        return {**self.commit(state, new), "number": q["number"]}

    def op_queue_delete(self, state, req):
        new = copy.deepcopy(state)
        new["queues"].remove(_find(new["queues"], "number", req.get("number"), "call queue"))
        return {**self.commit(state, new), "number": req["number"]}

    def op_conf_save(self, state, req):
        new = copy.deepcopy(state)
        _record_flag(req.get("conf"))
        cf = R.check_conf(req.get("conf"))
        if cf["number"] in self._taken_numbers(new, "conferences", cf["number"]):
            raise HelperError("That number is already in use.")
        numbers = [x["number"] for x in new["conferences"]]
        if cf["number"] in numbers:
            new["conferences"][numbers.index(cf["number"])] = cf
        elif len(numbers) >= R.MAX_CONFS:
            raise HelperError(f"At most {R.MAX_CONFS} conference rooms.")
        else:
            new["conferences"].append(cf)
        return {**self.commit(state, new), "number": cf["number"]}

    def op_conf_delete(self, state, req):
        new = copy.deepcopy(state)
        new["conferences"].remove(_find(new["conferences"], "number", req.get("number"), "conference room"))
        return {**self.commit(state, new), "number": req["number"]}

    def op_schedule_save(self, state, req):
        new = copy.deepcopy(state)
        entry = R.check_schedule(req.get("schedule"))
        ids = [t["id"] for t in new["schedules"]]
        if entry["id"] in ids:
            new["schedules"][ids.index(entry["id"])] = entry
        elif len(ids) >= R.MAX_SCHEDULES:
            raise HelperError(f"At most {R.MAX_SCHEDULES} office-hours entries.")
        else:
            new["schedules"].append(entry)
        return {**self.commit(state, new), "id": entry["id"]}

    def op_schedule_delete(self, state, req):
        new = copy.deepcopy(state)
        new["schedules"].remove(_find(new["schedules"], "id", req.get("id"), "office-hours entry"))
        return {**self.commit(state, new), "id": req["id"]}

    # ---------------------------------------------------------------- menus (IVR) and greeting audio
    def _sound_path(self, mid):
        return os.path.join(self.sounds_dir, f"ivr-{R.check_id(mid, 'Menu id')}.wav")

    def op_ivr_save(self, state, req):
        new = copy.deepcopy(state)
        menu = R.check_ivr(req.get("ivr"))
        if menu["greeting"] == "custom" and not os.path.isfile(self._sound_path(menu["id"])):
            raise HelperError("Upload a greeting .wav file first, or choose the built-in chime.")
        ids = [m["id"] for m in new["ivrs"]]
        if menu["id"] in ids:
            new["ivrs"][ids.index(menu["id"])] = menu
        elif len(ids) >= R.MAX_IVRS:
            raise HelperError(f"At most {R.MAX_IVRS} menus.")
        else:
            new["ivrs"].append(menu)
        done = self.commit(state, new)
        if menu["greeting"] == "" and os.path.exists(self._sound_path(menu["id"])):
            os.remove(self._sound_path(menu["id"]))
        return {**done, "id": menu["id"]}

    def op_ivr_delete(self, state, req):
        new = copy.deepcopy(state)
        m = _find(new["ivrs"], "id", req.get("id"), "menu")
        new["ivrs"].remove(m)
        done = self.commit(state, new)
        if os.path.exists(self._sound_path(m["id"])):
            os.remove(self._sound_path(m["id"]))
        return {**done, "id": m["id"]}

    def op_ivr_sound(self, state, req):
        src = self._transfer(req.get("name"), ".wav")
        try:
            new = copy.deepcopy(state)
            menu = _find(new["ivrs"], "id", req.get("id"), "menu")
            os.makedirs(self.sounds_dir, mode=0o750, exist_ok=True)
            dst = self._sound_path(menu["id"])
            tmp = dst + ".tmp.wav"
            try:
                sox = shutil.which("sox")
                if sox:
                    p = subprocess.run([sox, "-t", "wav", src, "-r", "8000", "-c", "1", "-b", "16", "-e", "signed-integer", tmp, "trim", "0", "120"],
                                       stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
                    if p.returncode != 0 or not os.path.isfile(tmp) or os.path.getsize(tmp) <= 44:
                        raise HelperError("That file is not a valid WAV audio recording.")
                else:
                    try:
                        with wave.open(src, "rb") as w:
                            if w.getnchannels() != 1 or w.getsampwidth() != 2 or w.getframerate() not in (8000, 16000) or w.getnframes() <= 0:
                                raise HelperError("WAV audio must be 8000 Hz or 16000 Hz, mono, 16-bit PCM.")
                    except (wave.Error, EOFError):
                        raise HelperError("That file is not a valid WAV audio recording.")
                    shutil.copyfile(src, tmp)
                os.chmod(tmp, 0o640)
                if self.owner:
                    shutil.chown(tmp, self.owner, self.owner)
                os.replace(tmp, dst)
            finally:
                if os.path.exists(tmp):
                    os.remove(tmp)
            menu["greeting"] = "custom"
            return {**self.commit(state, new), "id": menu["id"]}
        finally:
            if os.path.exists(src):
                os.remove(src)

    def op_ivr_sound_get(self, state, req):
        menu = _find(state["ivrs"], "id", req.get("id"), "menu")
        if menu["greeting"] != "custom" or not os.path.isfile(self._sound_path(menu["id"])):
            raise HelperError("This menu has no uploaded greeting.")
        with open(self._sound_path(menu["id"]), "rb") as f:
            return {"data": base64.b64encode(f.read(B.MAX_SOUND + 1024)).decode()}

    # ---------------------------------------------------------------- first-time setup wizard
    def op_wizard_apply(self, state, req):
        new = copy.deepcopy(state)
        now = int(time.time())
        phones_in = req.get("phones")
        if not isinstance(phones_in, list) or not 1 <= len(phones_in) <= 5:
            raise HelperError("Add 1 to 5 phones in the setup wizard.")
        created = []
        for p in phones_in:
            if not isinstance(p, dict):
                raise HelperError("A phone entry must be an object.")
            if len(new["extensions"]) >= R.MAX_EXTENSIONS:
                raise HelperError(f"At most {R.MAX_EXTENSIONS} extensions.")
            taken = [{"ext": x["number"]} for x in new["groups"] + new["queues"] + new["conferences"]]
            ext = R.next_free(new["extensions"] + taken)
            pw = R.new_password()
            vm = _flag(p, "voicemail", True)
            pin = R.new_pin() if vm else ""
            row = {"ext": ext, "name": R.check_label(p.get("name"), "Name"), "device": R.check_label(p.get("device", "Zoiper"), "Device"),
                   "enabled": True, "outbound": _flag(p, "outbound", True), "voicemail": vm, "vm_pin": pin,
                   "dnd": False, "fwd_always": "", "fwd_busy": "", "fwd_noanswer": "", "record": False, "email": "", "encrypted": False,
                   "md5": R.md5_cred(ext, pw), "created": now, "updated": now}
            new["extensions"].append(row)
            created.append({"ext": ext, "name": row["name"], "password": pw, **({"pin": pin} if pin else {})})
        new["extensions"].sort(key=lambda x: x["ext"])

        trunk_id = ""
        trunk_in = req.get("trunk")
        if isinstance(trunk_in, dict) and trunk_in.get("kind") in R.TRUNK_KINDS:
            used_trunks = {t["id"] for t in new["trunks"]}
            tid = "line1"
            n = 2
            while tid in used_trunks:
                tid = f"line{n}"; n += 1
            trunk = R.check_trunk({**trunk_in, "id": tid, "enabled": True})
            if len(new["trunks"]) >= R.MAX_TRUNKS:
                raise HelperError(f"At most {R.MAX_TRUNKS} outside lines.")
            new["trunks"].append(trunk)
            trunk_id = trunk["id"]

        ext_list = [c["ext"] for c in created]
        inbound_mode = req.get("inbound", "ring")
        if inbound_mode == "ivr":
            used_ivrs = {m["id"] for m in new["ivrs"]}
            mid = "welcome"
            n = 2
            while mid in used_ivrs:
                mid = f"welcome-{n}"; n += 1
            choices = [{"key": str(i + 1), "label": c["name"], "to": f"ext:{c['ext']}"} for i, c in enumerate(created)]
            ivr = R.check_ivr({"id": mid, "name": "Welcome menu", "choices": choices, "invalid": f"ext:{ext_list[0]}", "timeout_to": f"ext:{ext_list[0]}"})
            if len(new["ivrs"]) >= R.MAX_IVRS:
                raise HelperError(f"At most {R.MAX_IVRS} menus.")
            new["ivrs"].append(ivr)
            to_dest, ring_list = f"ivr:{mid}", []
        else:
            to_dest, ring_list = "", ext_list

        used_in = {r["id"] for r in new["inbound"]}
        rid = "everyone"
        n = 2
        while rid in used_in:
            rid = f"everyone-{n}"; n += 1
        in_rule = R.check_inbound_rule({"id": rid, "name": "Everyone", "enabled": True, "trunk": trunk_id,
                                        "callers": [], "ring": ring_list, "to": to_dest,
                                        "no_answer": f"vm:{ext_list[0]}" if created[0].get("pin") else "hangup"}, {t["id"] for t in new["trunks"]})
        if len(new["inbound"]) >= R.MAX_RULES:
            raise HelperError(f"At most {R.MAX_RULES} rules.")
        new["inbound"].append(in_rule)

        out_in = req.get("outbound")
        if trunk_id and isinstance(out_in, dict) and out_in.get("pattern"):
            used_out = {r["id"] for r in new["outbound"]}
            oid = "outside"
            n = 2
            while oid in used_out:
                oid = f"outside-{n}"; n += 1
            out_rule = R.check_outbound_rule({**out_in, "id": oid, "trunk": trunk_id, "enabled": True}, {t["id"] for t in new["trunks"]})
            twin = next((r for r in new["outbound"] if r["pattern"].lstrip("_") == out_rule["pattern"].lstrip("_")), None)
            if twin:
                raise HelperError(f"The rule '{twin['name']}' already uses this dial pattern.")
            if len(new["outbound"]) >= R.MAX_RULES:
                raise HelperError(f"At most {R.MAX_RULES} rules.")
            new["outbound"].append(out_rule)

        done = self.commit(state, new)
        for c in created:
            self._forget_mailbox(c["ext"])
        return {**done, "phones": created, "trunk": trunk_id}

    # ---------------------------------------------------------------- call recordings
    def _rec_path(self, name):
        name = str(name or "")
        if not REC_RE.fullmatch(name):
            raise HelperError("That recording does not exist.")
        return os.path.join(self.rec_dir, name)

    def op_recordings_list(self, state, req):
        rows = []
        try:
            names = sorted(os.listdir(self.rec_dir), reverse=True)
        except FileNotFoundError:
            names = []
        for name in names:
            m = REC_RE.fullmatch(name)
            if not m:
                continue
            path = os.path.join(self.rec_dir, name)
            try:
                st = os.stat(path)
                if st.st_size <= 44:
                    continue
                secs = 0
                try:
                    with wave.open(path, "rb") as w:
                        rate = w.getframerate()
                        secs = int(round(w.getnframes() / rate)) if rate else 0
                except (wave.Error, EOFError):
                    pass
                stamp, kind, frm, to, _uid, conf_num, conf_ts = m.groups()
                if conf_num:
                    ts, kind, frm, to = int(conf_ts), "conf", "", conf_num
                else:
                    ts = int(time.mktime(time.strptime(stamp, "%Y%m%d-%H%M%S")))
                rows.append({"file": name, "time": ts, "kind": kind, "from": "" if frm == "hidden" else frm, "to": to,
                             "seconds": secs, "bytes": st.st_size})
            except OSError:
                continue
        rows.sort(key=lambda r: r["time"], reverse=True)
        return {"recordings": rows[:500]}

    def op_recordings_audio(self, state, req):
        path = self._rec_path(req.get("file"))
        offset = req.get("offset", 0)
        if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
            raise HelperError("unknown operation")
        try:
            size = os.path.getsize(path)
            with open(path, "rb") as f:
                f.seek(offset)
                data = f.read(4_000_000)                # one piece: the web service asks again until it has them all
        except OSError:
            raise HelperError("That recording does not exist.")
        return {"data": base64.b64encode(data).decode(), "size": size}

    def op_recordings_delete(self, state, req):
        path = self._rec_path(req.get("file"))
        try:
            os.remove(path)
        except FileNotFoundError:
            raise HelperError("That recording does not exist.")
        return {"deleted": True}

    # ---------------------------------------------------------------- system
    def op_settings_save(self, state, req):
        new = copy.deepcopy(state)
        asked = req.get("settings")
        if not isinstance(asked, dict) or not set(asked) <= set(R.DEFAULT_SETTINGS):
            raise HelperError("Unknown setting.")
        new["settings"] = R.check_settings({**state["settings"], **asked})
        refused = [k for k in asked if new["settings"][k] != asked[k]]
        if refused:
            raise HelperError("Value not allowed for: " + ", ".join(refused))
        done = self.commit(state, new)
        if any(state["settings"][k] != new["settings"][k] for k in ("sip_port", "rtp_start", "rtp_end", "provider_nets", "encrypt_all")) and os.path.exists(self.update_status):
            self._ask_updater("network")            # the firewall has to follow, and only the root service may change it
        return {**done, "settings": new["settings"]}

    def op_reload(self, state, req):
        return {"changed": self.apply(state, force=True), "restart_needed": self.restart_needed}

    def op_restart(self, state, req):
        self.ast("core restart now", 60)
        for _ in range(60):
            time.sleep(1)
            if self.running():
                self.restart_needed = False
                return {"restarted": True}
        raise HelperError("Asterisk did not come back within a minute. Look at the log.")

    # ---------------------------------------------------------------- entry point
    READ = ("status", "get", "active", "calls", "log", "voicemail.list", "voicemail.audio", "ivr.sound.get", "recordings.list", "recordings.audio", "update.status")
    WRITE = ("ext.create", "ext.update", "ext.password", "ext.pin", "ext.delete", "voicemail.delete", "recordings.delete", "backup.export", "backup.import",
             "update.source", "update.previous", "factory.reset", "update.check", "update.install", "update.os", "update.reboot", "update.upload", "trunk.save", "trunk.delete", "inbound.save", "inbound.delete",
             "inbound.order", "group.save", "group.delete", "queue.save", "queue.delete", "conf.save", "conf.delete",
             "schedule.save", "schedule.delete", "ivr.save", "ivr.delete", "ivr.sound", "outbound.save", "outbound.delete", "outbound.order", "settings.save", "wizard.apply", "reload", "restart")

    def handle(self, req):
        """-> {"ok": True, ...} or {"ok": False, "error": text}"""
        op = req.get("op") if isinstance(req, dict) else None
        if op not in self.READ and op not in self.WRITE:
            return {"ok": False, "error": "unknown operation"}
        fn = getattr(self, "op_" + op.replace(".", "_"))
        try:
            if op in self.READ:
                return {"ok": True, **fn(self.load(), req)}
            if not self.lock.acquire(timeout=30):
                return {"ok": False, "error": "another change is in progress"}
            try:
                return {"ok": True, **fn(self.load(), req)}
            finally:
                self.lock.release()
        except (HelperError, R.RuleError) as e:
            return {"ok": False, "error": str(e)}
        except (OSError, subprocess.TimeoutExpired, ValueError, TypeError, KeyError) as e:
            return {"ok": False, "error": f"the helper could not finish ({type(e).__name__})"}


def _destinations(state):
    """every place a call is sent to from an extension, a rule, a group, a queue, office hours or a menu"""
    out = [d for e in state["extensions"] for d in (e["fwd_always"], e["fwd_busy"], e["fwd_noanswer"])]
    out += [d for r in state["inbound"] for d in (r["to"], r["no_answer"])]
    out += [g["no_answer"] for g in state["groups"]]
    out += [q["no_answer"] for q in state["queues"]]
    out += [d for t in state["schedules"] for d in (t["open"], t["closed"])]
    out += [d for m in state.get("ivrs", []) for d in ([c["to"] for c in m["choices"]] + [m["invalid"], m["timeout_to"]])]
    return [d for d in out if d]


def _record_flag(data):
    """recording is switched on or off with true or false, nothing that merely looks like it"""
    if isinstance(data, dict):
        _flag(data, "record", False)


def _flag(req, key, default):
    value = req.get(key, default)
    if not isinstance(value, bool):
        raise HelperError(f"'{key}' must be true or false.")
    return value
