"""Start two "devices" from one finished image (one BIOS, one UEFI) on a bigger disk and check them from inside and outside.
Needs Linux with KVM, qemu, ovmf, xz, dosfstools, mtools. The inside checks are injected by the hypervisor (systemd credentials over SMBIOS): the image holds no test code.
Usage (as root):  python3 -B image_test.py IMAGE.img.xz SCREENSHOT-FOLDER
"""
import base64
import hashlib
import hmac
import http.client
import json
import os
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import time
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from sipphone import Phone      # noqa: E402

OVMF = "/usr/share/OVMF/OVMF_CODE_4M.fd", "/usr/share/OVMF/OVMF_VARS_4M.fd"
INSIDE = r"""exec >/dev/ttyS0 2>&1
sleep 30
echo; echo "FVT screenshot"; sleep 8
r() { echo "FVT $1=$2"; }
r machine "$(cat /etc/machine-id)"
r ca "$(openssl x509 -in /etc/fusionvoice/tls/ca.crt -noout -fingerprint -sha256 | cut -d= -f2)"
r ssh "$(dpkg-query -W -f '${db:Status-Status}' openssh-server 2>/dev/null)"
r cloudinit "$(dpkg-query -W -f '${db:Status-Status}' cloud-init 2>/dev/null)"
r sshkeys "$(ls /etc/ssh/ssh_host_* 2>/dev/null | wc -l)"
r root "$(passwd -S root | awk '{print $2}')"
r users "$(awk -F: '$3>=1000 && $3<60000' /etc/passwd | wc -l)"
r passwords "$(awk -F: '$2 !~ /^[!*]/' /etc/shadow | wc -l)"
r listening "$(ss -lntuH | awk '{print $1"/"$5}' | grep -vE '127\.|\[::1\]|%lo' | sort -u | tr '\n' ' ')"
r connected "$(ss -tnpH state established | grep -vE '127\.|\[::1\]' | awk '{print $4">"$5}' | tr '\n' ' ')"
r remote "$(dpkg -l | awk '/^ii/{print $2}' | grep -E 'wireguard|openvpn|tailscale|zerotier|strongswan|openssh-server|tinc|ngrok|frpc|x11vnc|xrdp' | tr '\n' ' ')"
r disk "$(df -BG --output=size / | tail -1 | tr -d ' G')"
r apps "$(for m in app_queue app_confbridge app_mixmonitor app_voicemail; do asterisk -rx "module show like $m" | grep -q "$m.so.*Running" && echo -n "$m "; done)"
r music "$(ls /var/lib/asterisk/moh/ 2>/dev/null | wc -l)"
r sox "$(command -v sox)"
r nolib "$(ldd /usr/sbin/asterisk /usr/lib/asterisk/modules/*.so 2>/dev/null | grep 'not found' | awk '{print $1}' | sort -u | tr '\n' ' ')"
r provider "$(ufw status | grep -c 203.0.113.0/24)"
r failed "$(systemctl --failed --no-legend --plain | awk '{print $1}' | tr '\n' ' ')"
fusionvoice doctor | grep -E "FAIL|warn|checks" | sed 's/^/FVT doctor=/'
lsblk -dno TRAN | grep -qx usb || r link "$(fusionvoice setup-link | grep -o 'https://[^ ]*#setup=[A-Za-z0-9_-]*')"
echo "FVT END"
"""
results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail != "" and not ok else ""), flush=True)


def b64(text):
    return base64.b64encode(text.encode()).decode()


class Device:
    def __init__(self, work, name, uefi, stick=""):
        self.name, self.work, self.uefi, self.stick = name, work, uefi, stick
        self.disk = os.path.join(work, name + ".qcow2")
        subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", "-b", os.path.join(work, "image.raw"), "-F", "raw", self.disk, "16G"], check=True)
        if uefi:
            self.vars = os.path.join(work, name + ".vars")
            shutil.copy(OVMF[1], self.vars)
        self.qemu = self.mon = None
        self.boots = 0

    def start(self):
        self.boots += 1
        self.log = os.path.join(self.work, f"{self.name}-{self.boots}.serial")
        monitor = os.path.join(self.work, self.name + ".mon")
        if os.path.exists(monitor):
            os.remove(monitor)
        unit = ("[Unit]\nAfter=fusionvoice-boot.service fusionvoice-web.service fusionvoice-screen.service\n[Service]\n"
                f"ExecStart=/bin/sh -c 'echo {b64(INSIDE)} | base64 -d | sh'\n")
        args = ["qemu-system-x86_64", "-enable-kvm", "-m", "2048", "-smp", "2", "-drive", f"file={self.disk},if=virtio", "-vga", "std", "-display", "none",
                "-nic", "user,model=virtio-net-pci,hostfwd=tcp:127.0.0.1:18443-:8443,hostfwd=tcp:127.0.0.1:18022-:22,hostfwd=udp:127.0.0.1:15060-:5060,hostfwd=tcp:127.0.0.1:15061-:5061",
                "-serial", "file:" + self.log, "-monitor", f"unix:{monitor},server,nowait",
                "-smbios", "type=11,value=io.systemd.credential.binary:systemd.extra-unit.fvt.service=" + b64(unit),
                "-smbios", "type=11,value=io.systemd.credential.binary:systemd.unit-dropin.multi-user.target=" + b64("[Unit]\nWants=fvt.service\n")]
        if self.stick:                       # a USB stick in the box, for setting it up without a screen
            args += ["-device", "qemu-xhci,id=xhci", "-drive", f"if=none,id=stick0,format=raw,cache=writethrough,file={self.stick}",
                     "-device", "usb-storage,bus=xhci.0,drive=stick0,removable=on,id=usbstick"]
        if self.uefi:
            args += ["-drive", f"if=pflash,format=raw,readonly=on,file={OVMF[0]}", "-drive", f"if=pflash,format=raw,file={self.vars}"]
        self.qemu = subprocess.Popen(args)
        for _ in range(100):
            if os.path.exists(monitor):
                break
            time.sleep(0.1)
        self.mon = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.mon.connect(monitor)
        self.mon.settimeout(0.5)

    def monitor(self, command):
        self.mon.sendall((command + "\n").encode())
        try:
            while self.mon.recv(4096):
                pass
        except socket.timeout:
            pass

    def serial(self):
        with open(self.log, encoding="utf-8", errors="replace") as f:
            return f.read()

    def wait_for(self, marker, seconds=400):
        end = time.time() + seconds
        while time.time() < end and self.qemu.poll() is None:
            if os.path.exists(self.log) and marker in self.serial():
                return True
            time.sleep(1)
        return False

    def report(self):
        out, doctor = {}, []
        for line in self.serial().splitlines():
            if "FVT " in line and "=" in line:
                key, value = line.split("FVT ", 1)[1].split("=", 1)
                if key == "doctor":
                    doctor.append(value.strip())
                else:
                    out[key] = value.strip()
        out["doctor"] = doctor
        return out

    def picture(self, path):
        ppm = os.path.join(self.work, "screen.ppm")
        self.monitor("screendump " + ppm)
        time.sleep(1)
        with open(ppm, "rb") as f:
            _, size, _, pixels = f.read().split(b"\n", 3)
        w, h = map(int, size.split())
        raw = b"".join(b"\0" + pixels[y * w * 3:(y + 1) * w * 3] for y in range(h))

        def chunk(t, d):
            return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))

        with open(path, "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))

    def stop(self):
        if self.qemu and self.qemu.poll() is None:
            self.monitor("system_powerdown")
            try:
                self.qemu.wait(90)
            except subprocess.TimeoutExpired:
                self.qemu.kill()                 # the virtual machine this test started


class Web:
    def __init__(self):
        self.cookie, self.csrf = "", ""

    def call(self, path, body=None):
        c = http.client.HTTPSConnection("127.0.0.1", 18443, timeout=60, context=ssl._create_unverified_context())
        headers = {"Cookie": self.cookie, "X-FV-CSRF": self.csrf, "Content-Type": "application/json"}
        c.request("POST" if body is not None else "GET", path, None if body is None else json.dumps(body), headers)
        r = c.getresponse()
        data = json.loads(r.read())
        if r.getheader("Set-Cookie"):
            self.cookie = r.getheader("Set-Cookie").split(";")[0]
        c.close()
        return r.status, data


def totp(secret, step):
    key = base64.b32decode(secret + "=" * (-len(secret) % 8))
    mac = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    off = mac[-1] & 0x0F
    return str((struct.unpack(">I", mac[off:off + 4])[0] & 0x7FFFFFFF) % 1_000_000).zfill(6)


def fresh_code(secret, used):
    """a two-factor code of a 30-second step that was not used yet -> (code, step)"""
    while int(time.time() // 30) <= used:
        time.sleep(2)
    step = int(time.time() // 30)
    return totp(secret, step), step


def make_stick(path):
    """a FAT stick with the empty file that asks the box for a set-up link"""
    subprocess.run(["mkfs.vfat", "-C", path, "16384"], check=True, capture_output=True)
    put_on_stick(path, "fusionvoice-setup.txt", "")
    return path


def put_on_stick(stick, name, text):
    with tempfile.NamedTemporaryFile("w", delete=False) as f:
        f.write(text)
    subprocess.run(["mcopy", "-o", "-i", stick, f.name, "::" + name], check=True)
    os.remove(f.name)


def on_stick(stick, name, wanted="", seconds=0, but_not=""):
    """the text of a file on the stick ("" when absent), waiting until it holds `wanted` and not `but_not`"""
    end = time.time() + seconds
    while True:
        p = subprocess.run(["mcopy", "-n", "-i", stick, "::" + name, "-"], capture_output=True)
        text = p.stdout.decode("utf-8", "replace") if p.returncode == 0 else ""
        if (wanted in text and text and not (but_not and but_not in text)) or time.time() >= end:
            return text if wanted in text else ""
        time.sleep(3)


def headless(box, stick):
    """no screen used at all: the stick gives the set-up link, and later resets the box"""
    note = on_stick(stick, "fusionvoice-setup.txt", "#setup=", 150)
    token = note.split("#setup=")[-1].split()[0] if "#setup=" in note else ""
    check("headless: the box writes its address and a set-up link onto the USB stick", token and "https://10." in note, note[-300:])
    web = Web()
    status, out = web.call("/api/setup", {"token": token, "user": "owner", "password": "image-test-password"})
    check("headless: the link from the stick sets the box up", status == 200, out)
    web.csrf = web.call("/api/me")[1].get("csrf", "")
    secret = web.call("/api/account/totp-begin", {})[1].get("secret", "")
    step = int(time.time() // 30)
    web.call("/api/account/totp-confirm", {"code": totp(secret, step)})
    code, _ = fresh_code(secret, step)
    out = web.call("/api/watch", {"section": "backup", "values": {"every": "daily", "hour": 2, "passphrase": "image test backup"}, "code": code})
    check("headless: a backup schedule is saved", out[0] == 200, out)
    out = web.call("/api/watch/run", {})
    check("headless: a backup can be made at once", out[0] == 200, out)
    box.monitor("device_del usbstick")          # a stick that asks for copies of the backups
    time.sleep(3)
    put_on_stick(stick, "fusionvoice-backups.txt", "")
    box.monitor(f"drive_add 0 if=none,id=stick2,format=raw,cache=writethrough,file={stick}")
    box.monitor("device_add usb-storage,bus=xhci.0,drive=stick2,removable=on,id=usbstick2")
    told = on_stick(stick, "fusionvoice-backups.txt", "backup file(s)", 90)
    listing = subprocess.run(["mdir", "-b", "-i", stick, "::fusionvoice-backups-files"], capture_output=True).stdout.decode("utf-8", "replace")
    check("headless: the backup is copied onto the stick", told and ".fvbk" in listing, [told, listing])
    reports = box.serial().count("FVT END")
    box.monitor("device_del usbstick2")         # pull the stick, put the reset request on it, plug it in again
    time.sleep(3)
    put_on_stick(stick, "fusionvoice-reset.txt", "ERASE")
    box.monitor(f"drive_add 0 if=none,id=stick1,format=raw,cache=writethrough,file={stick}")
    box.monitor("device_add usb-storage,bus=xhci.0,drive=stick1,removable=on,id=usbstick1")
    end = time.time() + 400
    while time.time() < end and box.serial().count("FVT END") <= reports:
        time.sleep(3)
    check("headless: a reset file on the stick erases the box and restarts it", box.serial().count("FVT END") > reports, box.serial()[-600:])
    check("headless: after it nobody has an account", Web().call("/api/me")[1].get("first_run") is True)
    check("headless: the request is used up, so the stick cannot erase the box twice",
          on_stick(stick, "fusionvoice-reset.done.txt", "ERASE") and not on_stick(stick, "fusionvoice-reset.txt", "ERASE"))
    again = on_stick(stick, "fusionvoice-setup.txt", "#setup=", 90, but_not=token)
    check("headless: the stick left in the box gets the new set-up link", again and token not in again)


def tls_with_the_boxes_certificate(cookie):
    """download the certificate authority as a signed-in user would, then make a verified TLS connection to the phone port"""
    c = http.client.HTTPSConnection("127.0.0.1", 18443, timeout=30, context=ssl._create_unverified_context())
    c.request("GET", "/api/ca.crt", headers={"Cookie": cookie})
    ca = c.getresponse().read().decode("ascii", "replace")
    c.close()
    try:
        context = ssl.create_default_context(cadata=ca)
        with socket.create_connection(("127.0.0.1", 15061), timeout=15) as raw, context.wrap_socket(raw, server_hostname="127.0.0.1") as s:
            return s.version()
    except (OSError, ssl.SSLError, ValueError) as e:
        return f"no: {e}"


def ssh_answers():
    try:
        with socket.create_connection(("127.0.0.1", 18022), timeout=5) as s:
            s.settimeout(5)
            return s.recv(64).startswith(b"SSH-")
    except OSError:
        return False


def inspect(device, shots):
    print(f"--- {device.name} ({'UEFI' if device.uefi else 'BIOS'})", flush=True)
    device.start()
    if device.wait_for("FVT screenshot"):
        device.picture(os.path.join(shots, f"9-{device.name}-screen.png"))
    check(f"{device.name} starts and reports", device.wait_for("FVT END", 240), device.serial()[-800:])
    r = device.report()
    check("no SSH server, no cloud set-up, no host keys", r.get("ssh") != "installed" and r.get("cloudinit") != "installed" and r.get("sshkeys") == "0",
          [r.get("ssh"), r.get("cloudinit"), r.get("sshkeys")])
    check("no user accounts and no password anywhere", r.get("users") == "0" and r.get("passwords") == "0" and r.get("root") == "L",
          [r.get("users"), r.get("passwords"), r.get("root")])
    check("no VPN or remote-control program is installed", r.get("remote") == "", r.get("remote"))
    check("the device uses the whole (bigger) disk", int(r.get("disk", "0") or 0) >= 14, r.get("disk"))
    check("nothing failed at start, doctor passes", r.get("failed") == "" and r["doctor"] and not any(x.startswith("FAIL") for x in r["doctor"]), [r.get("failed"), r["doctor"]])
    check("queues, rooms, recording and voicemail are loaded, with hold music and sox",
          r.get("apps", "").split() == ["app_queue", "app_confbridge", "app_mixmonitor", "app_voicemail"] and int(r.get("music") or 0) > 0 and r.get("sox"),
          [r.get("apps"), r.get("music"), r.get("sox")])
    check("the phone engine has every library it needs (encryption included)", r.get("nolib") == "", r.get("nolib"))
    print("      listens on:", r.get("listening"))
    print("      connections it has open by itself:", r.get("connected") or "none")
    check("no local name lookup service (port 5355)", bool(r.get("listening")) and ":5355" not in r.get("listening"), r.get("listening"))
    check("from outside: the web page answers, SSH does not", Web().call("/api/me")[1].get("first_run") is True and not ssh_answers())
    return r


def use(link):
    """set the box up the way its owner would, and log a phone in"""
    web, token = Web(), link.split("#setup=")[-1]
    status, out = web.call("/api/setup", {"token": token, "user": "owner", "password": "image-test-password"})
    check("the set-up link from the device works", status == 200, out)
    stale = []
    for name in ("app.css", "app.js", "pages.js", "calls.js"):
        c = http.client.HTTPSConnection("127.0.0.1", 18443, timeout=60, context=ssl._create_unverified_context())
        c.request("GET", "/" + name)
        served = c.getresponse().read()
        c.close()
        with open(os.path.join(HERE, "..", "..", "engine", "fusionvoice", "static", name), "rb") as f:
            if served.replace(b"\r\n", b"\n") != f.read().replace(b"\r\n", b"\n"):
                stale.append(name)
    check("the device serves the same web page as this source", not stale, stale)
    web.csrf = web.call("/api/me")[1].get("csrf", "")
    secret = web.call("/api/account/totp-begin", {})[1].get("secret", "")
    step = int(time.time() // 30)
    check("two-factor is set up", web.call("/api/account/totp-confirm", {"code": totp(secret, step)})[0] == 200)
    status, ext = web.call("/api/op", {"op": "ext.create", "name": "Desk", "voicemail": True, "code": totp(secret, step + 1)})
    check("a phone is added", status == 200, ext)
    phone = Phone("127.0.0.1", ("127.0.0.1", 15060), ext.get("ext", "1001"), ext.get("password", ""))
    check("a phone registers from the network", phone.register() == 200)
    phone.close()
    version = tls_with_the_boxes_certificate(web.cookie)
    check("encrypted phones can connect: TLS on the phone port, verified with the box's certificate", version.startswith("TLSv1."), version)
    queue = web.call("/api/op", {"op": "queue.save", "queue": {"number": "3001", "name": "Support", "members": ["1001"]}})
    room = web.call("/api/op", {"op": "conf.save", "conf": {"number": "4001", "name": "Team"}})
    check("a call queue and a conference room are added", queue[0] == 200 and room[0] == 200, [queue, room])
    code, used = fresh_code(secret, step + 1)
    out = web.call("/api/op", {"op": "settings.save", "settings": {"provider_nets": ["203.0.113.0/24"]}, "code": code})
    check("a provider address is let through from the web page", out[0] == 200, out)
    time.sleep(5)                            # the root service takes one request at a time
    code, used = fresh_code(secret, used)
    out = web.call("/api/op", {"op": "update.source", "url": "https://updates.example.com/fv/", "auto": False, "code": code})
    url, end = "", time.time() + 40
    while time.time() < end and url != "https://updates.example.com/fv/":
        time.sleep(3)
        url = web.call("/api/update")[1].get("update", {}).get("url", "")
    check("the update address is set from the web page", out[0] == 200 and url == "https://updates.example.com/fv/", [out, url])
    return ext.get("ext", "1001"), ext.get("password", "")


def main():
    if len(sys.argv) != 3 or os.geteuid() != 0:
        sys.exit(__doc__)
    image, shots = sys.argv[1], sys.argv[2]
    os.makedirs(shots, exist_ok=True)
    work = tempfile.mkdtemp(prefix="fv-imgtest-", dir="/var/tmp")
    devices = []
    try:
        with open(os.path.join(work, "image.raw"), "wb") as f:
            subprocess.run(["xz", "-dkc", image], stdout=f, check=True)
        first = Device(work, "device1", uefi=False)
        devices.append(first)
        one = inspect(first, shots)
        number, password = use(one.get("link", ""))
        first.stop()
        first.start()
        check("after a restart the account is still there", first.wait_for("FVT END", 300) and Web().call("/api/me")[1].get("first_run") is False)
        again = first.report()
        check("and the box keeps its identity", (again.get("machine"), again.get("ca")) == (one.get("machine"), one.get("ca")))
        check("the firewall lets the provider address in, also after a restart", int(again.get("provider") or 0) > 0, again.get("provider"))
        first.picture(os.path.join(shots, "9-device1-after-setup.png"))
        reports = first.serial().count("FVT END")
        for word in ("reset", "erase"):          # typed on the box's own keyboard
            for key in [*word, "ret"]:
                first.monitor("sendkey " + key)
                time.sleep(0.2)
            time.sleep(2)
        first.picture(os.path.join(shots, "9-device1-resetting.png"))
        end = time.time() + 400
        while time.time() < end and first.serial().count("FVT END") <= reports:
            time.sleep(3)
        check("factory reset from the keyboard: the box restarts", first.serial().count("FVT END") > reports, first.serial()[-600:])
        fresh = first.report()
        check("after the reset nobody has an account and there is a new set-up link",
              Web().call("/api/me")[1].get("first_run") is True and "#setup=" in fresh.get("link", "") and fresh.get("link") != one.get("link"))
        check("after the reset the provider address is closed again", fresh.get("provider") == "0", fresh.get("provider"))
        check("after the reset the box has new certificates", fresh.get("ca") and fresh.get("ca") != one.get("ca"))
        old = Phone("127.0.0.1", ("127.0.0.1", 15060), number, password)
        check("after the reset the old phone cannot sign in", old.register() != 200)
        old.close()
        web = Web()                              # set it up again, then reset it from the web page
        web.call("/api/setup", {"token": fresh.get("link", "").split("#setup=")[-1], "user": "owner", "password": "image-test-password"})
        web.csrf = web.call("/api/me")[1].get("csrf", "")
        secret = web.call("/api/account/totp-begin", {})[1].get("secret", "")
        step = int(time.time() // 30)
        web.call("/api/account/totp-confirm", {"code": totp(secret, step)})
        out = web.call("/api/op", {"op": "factory.reset", "confirm": "ERASE"})
        check("the web page refuses a factory reset without a six-digit code", out[0] == 403 and out[1].get("need_code"), out)
        reports = first.serial().count("FVT END")
        code, _ = fresh_code(secret, step)
        out = web.call("/api/op", {"op": "factory.reset", "confirm": "ERASE", "code": code})
        check("a factory reset with a code is accepted on the web page", out[0] == 200, out)
        end = time.time() + 400
        while time.time() < end and first.serial().count("FVT END") <= reports:
            time.sleep(3)
        check("and the box erases itself and restarts with no account",
              first.serial().count("FVT END") > reports and Web().call("/api/me")[1].get("first_run") is True, first.serial()[-600:])
        first.stop()
        stick = make_stick(os.path.join(work, "stick.img"))
        second = Device(work, "device2", uefi=os.path.exists(OVMF[0]), stick=stick)
        devices.append(second)
        two = inspect(second, shots)
        check("two devices from one image share no identity", one.get("machine") and two.get("machine") and one["machine"] != two["machine"] and one["ca"] != two["ca"],
              [one.get("machine"), two.get("machine")])
        headless(second, stick)
        second.stop()
    finally:
        for d in devices:
            d.stop()
        shutil.rmtree(work, ignore_errors=True)
    print(f"== {sum(results)}/{len(results)} passed")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
