"""End-to-end call test against a REAL Asterisk on THIS machine. It REPLACES the Asterisk configuration (originals are kept as *.fusionvoice-orig):
run it only on a throwaway test machine.  Usage (as root):  python3 -B tests/e2e/call_test.py --yes-this-is-a-test-machine
"""
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "..", "engine"))
from sipphone import Phone, talk            # noqa: E402
from fusionvoice import rules as R, wiring    # noqa: E402

LISTED = "+910000012345"       # made-up test numbers
OTHER = "+910000099999"
TRUNK_PORT = 5099
results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""), flush=True)


def ast(cmd):
    return subprocess.run(["asterisk", "-rx", cmd], capture_output=True, timeout=30).stdout.decode("utf-8", "replace")


def lan_ip():
    return subprocess.run(["hostname", "-I"], capture_output=True).stdout.decode().split()[0]


def main():
    if "--yes-this-is-a-test-machine" not in sys.argv or os.geteuid() != 0:
        sys.exit(__doc__)
    ip = lan_ip()
    pw = {e: R.new_password() for e in ("1001", "1002", "1003")}
    state = R.clean_state({
        "extensions": [{"ext": e, "name": f"Test {e}", "md5": R.md5_cred(e, pw[e]), "outbound": e != "1003"} for e in pw],
        "trunks": [{"id": "testline", "kind": "bridge", "host": "127.0.0.1", "port": TRUNK_PORT, "caller_header": "X-Caller"}],
        "inbound": [{"id": "listed", "callers": [LISTED], "ring": ["1002", "1003"], "seconds": 10},
                    {"id": "default", "ring": ["1001"], "seconds": 10, "no_answer": "busy"}],
        "outbound": [{"id": "test", "pattern": "_0X.", "trunk": "testline"}],
        "settings": {"rtp_start": 10000, "rtp_end": 10200}})
    print("wiring changed:", ", ".join(wiring.apply(state, owner="asterisk")) or "nothing")
    subprocess.run(["systemctl", "restart", "asterisk"], check=True, timeout=90)
    for _ in range(40):
        if "Endpoint:  1001" in ast("pjsip show endpoints"):
            break
        time.sleep(1)

    eps = ast("pjsip show endpoints")
    check("Asterisk loaded the three extensions and the trunk", all(f"Endpoint:  {x}" in eps for x in ("1001", "1002", "1003", "testline")), eps[-300:])
    check("the old chan_sip driver is not loaded", "0 modules loaded" in ast("module show like chan_sip"))
    for ctx in ("fusionvoice-local", "fusionvoice-phone", "fusionvoice-in-testline", "fusionvoice-inbound"):
        check(f"dialplan context {ctx} exists", f"'{ctx}'" in ast(f"dialplan show {ctx}"))

    open_ports = subprocess.run(["ss", "-lntupH"], capture_output=True).stdout.decode()
    check("the old IAX2 port 4569 is closed", not any(":4569 " in x for x in open_ports.splitlines()))
    server = (ip, 5060)
    phones = {e: Phone(ip, server, e, pw[e]) for e in pw}
    trunk = Phone("127.0.0.1", ("127.0.0.1", 5060), port=TRUNK_PORT)
    bad = Phone(ip, server, "1001", pw["1001"] + "x")
    try:
        for e, p in phones.items():
            code = p.register()
            check(f"{e} registers with its password", code == 200, code)
        code = bad.register()
        check("a wrong password is refused", code in (401, 403), code)
        one, two, three = phones["1001"], phones["1002"], phones["1003"]

        c = one.call("600")
        got = talk([c], 4.0)[0] if c.code == 200 else 0
        check("echo test 600: own audio comes back", got > 40, f"code {c.code}, {got} packets")
        if c.code == 200:
            c.hangup()

        def answered(caller_thread_result, callee, label):
            """answer the ringing phone, check audio both ways, hang up"""
            inc = callee.incoming(10)
            check(f"{label}: the right phone rings", inc is not None)
            if not inc:
                return None
            inc.ring()
            return inc

        def two_party(dialer, number, callee, label, headers=(), also=(), silent=()):
            import threading
            box = {}
            t = threading.Thread(target=lambda: box.update(c=dialer.call(number, headers=headers)))
            t.start()
            inc = answered(box, callee, label)
            others = [(p, p.incoming(3)) for p in also]
            for p, o in others:
                check(f"{label}: {p.user} rings too", o is not None)
            for p in silent:
                check(f"{label}: {p.user} does not ring", p.incoming(1) is None)
            ok = bool(inc and inc.answer())
            t.join(30)
            out = box.get("c")
            check(f"{label}: the call is answered", ok and out is not None and out.code == 200, getattr(out, "code", None))
            for p, o in others:
                check(f"{label}: {p.user} stops ringing when the other answers", o is not None and o.cancelled.wait(5))
            if ok and out and out.code == 200:
                a, b = talk([out, inc], 3.0)
                check(f"{label}: audio in both directions", a > 40 and b > 40, f"caller got {a}, called got {b}")
                out.hangup()
                check(f"{label}: hang-up reaches the other side", inc.ended.wait(5))

        two_party(one, "1002", two, "1001 calls 1002")
        two_party(one, "0123456789", trunk, "outgoing through the trunk")
        c = three.call("0123456789", timeout=8)
        check("an extension without outbound cannot call out", c.code >= 400 and trunk.incoming(1) is None, c.code)
        two_party(trunk, "s", two, "incoming from a listed number", headers=[f"X-Caller: {LISTED}"], also=[three], silent=[one])
        two_party(trunk, "s", one, "incoming from another number", headers=[f"X-Caller: {OTHER}"], silent=[two, three])
        two_party(trunk, "s", one, "incoming with a hidden number", silent=[two, three])

        import threading
        box = {}
        t = threading.Thread(target=lambda: box.update(c=trunk.call("s", timeout=25, headers=[f"X-Caller: {OTHER}"])))
        t.start()
        inc = one.incoming(10)
        if inc:
            inc.ring()
        t.join(30)
        check("nobody answers: the caller gets busy and the phone stops ringing",
              getattr(box.get("c"), "code", None) == 486 and inc is not None and inc.cancelled.wait(5), getattr(box.get("c"), "code", None))
    finally:
        for p in [*phones.values(), trunk, bad]:
            p.close()

    conf = "".join(open(f"/etc/asterisk/fusionvoice/{n}", encoding="utf-8").read() for n in ("pjsip.conf", "extensions.conf"))
    check("no extension password is stored in the generated files", not any(x in conf for x in pw.values()))
    print(f"== {sum(results)}/{len(results)} passed")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
