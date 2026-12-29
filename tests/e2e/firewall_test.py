"""Test the installer's firewall rules in ISOLATED network namespaces, so the machine's own network is never touched:
  box (10.77.1.1 / 10.77.2.1)  <->  lan client (10.77.1.2, allowed)  and  outsider (10.77.2.2, not allowed)
Needs FusionVoice's packages (ufw) installed. Run as root on a throwaway machine:  python3 -B firewall_test.py --yes-this-is-a-test-machine
"""
import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
INSTALLER = os.path.abspath(os.path.join(HERE, "..", "..", "installer"))
NS = ("fvbox", "fvlan", "fvout")
results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail != "" and not ok else ""), flush=True)


def sh(*args, check_rc=False):
    p = subprocess.run(list(args), capture_output=True, timeout=120, stdin=subprocess.DEVNULL)
    if check_rc and p.returncode:
        raise SystemExit(f"{' '.join(args)}: {p.stderr.decode()[-300:]}")
    return p.returncode, (p.stdout + p.stderr).decode("utf-8", "replace")


def inside(ns, *args):
    return sh("ip", "netns", "exec", ns, *args)


def box_firewall(code):
    return inside("fvbox", "python3", "-B", "-I", "-c", f"import sys; sys.path.insert(0, {INSTALLER!r}); import installer as I; {code}")


def reaches(ns, address, port, proto):
    """does a packet from `ns` arrive at a listener in the box?"""
    server = ("import socket,sys; s=socket.socket(socket.AF_INET, socket.SOCK_%s); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind(('0.0.0.0', %d)); s.settimeout(5); "
              % ("STREAM" if proto == "tcp" else "DGRAM", port))
    server += ("s.listen(); c,_=s.accept(); print('got')" if proto == "tcp" else "s.recvfrom(100); print('got')")
    p = subprocess.Popen(["ip", "netns", "exec", "fvbox", "python3", "-c", server], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    time.sleep(0.7)
    client = ("import socket; s=socket.socket(socket.AF_INET, socket.SOCK_STREAM); s.settimeout(3); s.connect((%r, %d))" % (address, port)) if proto == "tcp" else \
             ("import socket; s=socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.sendto(b'x', (%r, %d))" % (address, port))
    inside(ns, "python3", "-c", client)
    out, _ = p.communicate(timeout=15)
    return b"got" in out


def cleanup():
    inside("fvbox", "ufw", "--force", "disable")                  # also writes ENABLED=no, so nothing comes on at the next boot
    for ns in NS:
        sh("ip", "netns", "del", ns)


def main():
    if "--yes-this-is-a-test-machine" not in sys.argv or os.geteuid() != 0:
        sys.exit(__doc__)
    if "Status: active" in sh("ufw", "status")[1]:
        sys.exit("this machine's own firewall is on: not running")
    outside_before = sh("iptables", "-S")[1]
    saved = tempfile.mkdtemp(prefix="fv-ufw-")        # ufw keeps its rules in /etc/ufw, which the namespaces share with the machine
    shutil.copytree("/etc/ufw", saved, dirs_exist_ok=True)
    rules_before = sh("ufw", "show", "added")[1]
    try:
        for ns in NS:
            sh("ip", "netns", "add", ns, check_rc=True)
            inside(ns, "ip", "link", "set", "lo", "up")
        for i, peer in ((1, "fvlan"), (2, "fvout")):
            sh("ip", "link", "add", f"fvb{i}", "netns", "fvbox", "type", "veth", "peer", "name", "eth0", "netns", peer, check_rc=True)
            for ns, dev, addr in (("fvbox", f"fvb{i}", f"10.77.{i}.1/24"), (peer, "eth0", f"10.77.{i}.2/24")):
                inside(ns, "ip", "addr", "add", addr, "dev", dev)
                inside(ns, "ip", "link", "set", dev, "up")
        inside("fvbox", "ufw", "--force", "reset")        # start with no rules at all
        check("before the firewall the outsider gets through", reaches("fvout", "10.77.2.1", 8443, "tcp"))
        code, out = box_firewall("m = {}; I.firewall(m, ['10.77.1.0/24'], [], 8443, phones=(5060, 10000, 20000)); print(m)")
        check("the firewall step runs", code == 0, out[-500:])
        for port, proto in ((8443, "tcp"), (5060, "udp"), (15000, "udp")):
            check(f"local network reaches {port}/{proto}", reaches("fvlan", "10.77.1.1", port, proto))
            check(f"outsider is blocked on {port}/{proto}", not reaches("fvout", "10.77.2.1", port, proto))
        check("another port is closed even for the local network", not reaches("fvlan", "10.77.1.1", 9999, "tcp"))
        status = inside("fvbox", "ufw", "status")[1]
        check("SSH is not opened on a machine without an SSH server", "22/tcp" not in status, status)
        code, out = box_firewall("m = {}; I.firewall(m, ['10.77.1.0/24'], ['10.77.2.0/24'], 8443, phones=(5060, 10000, 20000))")
        check("a provider network may send SIP and audio", code == 0 and reaches("fvout", "10.77.2.1", 5060, "udp") and reaches("fvout", "10.77.2.1", 15000, "udp"), out[-300:])
        check("but not reach the web page", not reaches("fvout", "10.77.2.1", 8443, "tcp"))
        rules = [["10.77.1.0/24", "8443", "tcp"], ["10.77.1.0/24", "5060", "udp"]]
        code, out = box_firewall(f"m = {{'ufw_rules': {rules + [['10.77.2.0/24', '5060', 'udp']]}}}; I.firewall(m, ['10.77.1.0/24'], [], 8443, phones=(5060, 10000, 20000))")
        check("a removed provider loses its rule", not reaches("fvout", "10.77.2.1", 5060, "udp"), out[-300:])
        code, out = box_firewall(f"m = {{'ufw_rules': {rules}}}; I.firewall(m, ['10.77.1.0/24'], [], 8443, phones=(5080, 30000, 30100))")
        check("another SIP port is opened and the old one closed", reaches("fvlan", "10.77.1.1", 5080, "udp") and not reaches("fvlan", "10.77.1.1", 5060, "udp"), out[-300:])
    finally:
        cleanup()
        shutil.copytree(saved, "/etc/ufw", dirs_exist_ok=True)
        for name in set(os.listdir("/etc/ufw")) - set(os.listdir(saved)):
            path = os.path.join("/etc/ufw", name)
            shutil.rmtree(path) if os.path.isdir(path) else os.remove(path)
        shutil.rmtree(saved, ignore_errors=True)
    check("the machine's own network rules were never touched", sh("iptables", "-S")[1] == outside_before)
    check("the machine's stored firewall rules are as before", sh("ufw", "show", "added")[1] == rules_before)
    check("the firewall is off again", "ENABLED=no" in open("/etc/ufw/ufw.conf").read())
    print(f"== {sum(results)}/{len(results)} passed")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
