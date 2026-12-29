"""Asterisk built from the official source, for systems that ship no Asterisk package (Debian 12 and 13).

The version and its SHA-256 are pinned here. The source archives are kept in SOURCE_DIR (the licence requires offering the source with a device).
A source-built Asterisk is NOT updated by the system's automatic updates: a new version is released by changing VERSION and SHA256 here and running apply.
"""
import hashlib
import os
import shutil
import subprocess
import urllib.request

VERSION = "22.12.0"
SHA256 = "f8b2ba98aac6c4ff3376bc0a2868bea6ed577ca684efb7ec739ae6e8ce6e35e2"
NAME = f"asterisk-{VERSION}.tar.gz"
URL = "https://downloads.asterisk.org/pub/telephony/asterisk/releases/" + NAME
SOURCE_DIR = "/usr/share/fusionvoice/source"
MARKER = "/usr/share/fusionvoice/built-asterisk"
BINARY = "/usr/sbin/asterisk"
BUILD_DIR = "/var/cache/fusionvoice/build"
BUILD_LOG = "/var/log/fusionvoice-build.log"
UNIT_PATH = "/etc/systemd/system/asterisk.service"

BUILD_PACKAGES = ["build-essential", "pkg-config", "bzip2", "patch", "libedit-dev", "libjansson-dev", "libsqlite3-dev", "uuid-dev", "libxml2-dev", "libssl-dev",
                  "libcurl4-openssl-dev", "zlib1g-dev", "libsrtp2-dev", "libgsm1-dev", "libogg-dev", "libvorbis-dev", "libsndfile1-dev", "libspeex-dev",
                  "libspeexdsp-dev", "libsystemd-dev"]
# never built: parts that open network ports by themselves or are not used; BUILD_NATIVE would tie the program to this one processor (bad for device images)
DISABLE = ["BUILD_NATIVE", "CORE-SOUNDS-EN-GSM", "MOH-OPSOUND-WAV", "chan_iax2", "chan_unistim", "pbx_dundi"]

HEAD = "; written by the FusionVoice installer (Asterisk built from source)\n"
BASE_CONFIG = {
    "asterisk.conf": HEAD + "[options]\nrunuser = asterisk\nrungroup = asterisk\n",
    "modules.conf": HEAD + "[modules]\nautoload=yes\n",
    "logger.conf": HEAD + "[general]\n[logfiles]\nconsole => notice,warning,error\nmessages.log => notice,warning,error\n",
    "cdr.conf": HEAD + "[general]\nenable=yes\n[csv]\nusegmtime=yes\nloguniqueid=yes\nloguserfield=yes\n",
    "indications.conf": HEAD + "[general]\ncountry=us\n[us]\ndescription = United States\nringcadence = 2000,4000\ndial = 350+440\n"
                        "busy = 480+620/500,0/500\nring = 440+480/2000,0/4000\ncongestion = 480+620/250,0/250\ncallwaiting = 440/300,0/10000\n",
    "musiconhold.conf": HEAD + "[default]\nmode=files\ndirectory=moh\n",
    "manager.conf": HEAD + "[general]\nenabled=no\n",
    "http.conf": HEAD + "[general]\nenabled=no\n",
    "pjsip.conf": HEAD,
    "extensions.conf": HEAD + "[general]\nstatic=yes\nwriteprotect=yes\n",
    "rtp.conf": HEAD + "[general]\n",
    "voicemail.conf": HEAD + "[general]\n",
}
# Debian's sound packages install here; a source-built Asterisk looks under /var/lib/asterisk
LINKS = {"/var/lib/asterisk/sounds/en": "/usr/share/asterisk/sounds/en_US_f_Allison", "/var/lib/asterisk/moh": "/usr/share/asterisk/moh"}
DIRS = ("/var/lib/asterisk", "/var/spool/asterisk", "/var/log/asterisk", "/var/log/asterisk/cdr-csv", "/var/cache/asterisk", "/etc/asterisk")

UNIT = """[Unit]
Description=Asterisk phone engine (built by FusionVoice)
After=network-online.target
Wants=network-online.target

[Service]
Type=notify
User=asterisk
Group=asterisk
RuntimeDirectory=asterisk
WorkingDirectory=/var/lib/asterisk
Environment=HOME=/var/lib/asterisk
ExecStart=/usr/sbin/asterisk -mqf -C /etc/asterisk/asterisk.conf
ExecReload=/usr/sbin/asterisk -rx 'core reload'
Restart=always
RestartSec=4
NoNewPrivileges=yes
CapabilityBoundingSet=
ProtectSystem=full
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes

[Install]
WantedBy=multi-user.target
"""


class BuildError(Exception):
    pass


def marker():
    try:
        with open(MARKER, encoding="ascii") as f:
            return f.read().strip()
    except FileNotFoundError:
        return ""


def needed():
    """build when there is no Asterisk, or ours is another version or half installed. An Asterisk that somebody else installed is left alone."""
    if marker():
        return marker() != VERSION or not os.path.exists(BINARY)
    return not os.path.exists(BINARY)


def digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def fetch(local=None):
    """-> the path of the verified source archive in SOURCE_DIR. `local` is an archive brought along (no download)."""
    os.makedirs(SOURCE_DIR, mode=0o755, exist_ok=True)
    target = os.path.join(SOURCE_DIR, NAME)
    if os.path.exists(target) and digest(target) == SHA256:
        return target
    part = target + ".part"
    try:
        if local:
            shutil.copyfile(local, part)
        else:
            with urllib.request.urlopen(URL, timeout=120) as r, open(part, "wb") as f:
                shutil.copyfileobj(r, f)
    except OSError as e:
        raise BuildError(f"Could not get the Asterisk source ({type(e).__name__}: {e}). Download {URL} yourself and add --asterisk-tarball FILE")
    if digest(part) != SHA256:
        os.remove(part)
        raise BuildError(f"The Asterisk source does not have the expected checksum: it is not used. Expected SHA-256 {SHA256}")
    os.replace(part, target)
    return target


def jobs():
    """compile jobs: all processors, but not more than the memory can carry (a small board runs out of memory otherwise)"""
    memory_mb = 1024
    with open("/proc/meminfo", encoding="ascii") as f:
        for line in f:
            if line.startswith("MemTotal:"):
                memory_mb = int(line.split()[1]) // 1024
    return max(1, min(os.cpu_count() or 1, memory_mb // 700))


def step(log, *args, cwd=BUILD_DIR, timeout=3 * 3600):
    log.write(f"\n$ {' '.join(args)}\n")
    log.flush()
    p = subprocess.run(list(args), cwd=cwd, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, timeout=timeout)
    if p.returncode:
        raise BuildError(f"Building Asterisk failed at: {' '.join(args[:3])}. The details are in {BUILD_LOG}")


def compile_all(log, say):
    """NOISY_BUILD: without it the compiler's message is hidden.
    The bundled SIP library has been seen to fail now and then when built in parallel (two of about 17 builds here, 2026-12-23), so it is built first,
    one step at a time. Should the parallel build still fail, it carries on one step at a time from where it stopped."""
    step(log, "make", "-j1", "NOISY_BUILD=yes", "third-party")
    try:
        step(log, "make", f"-j{jobs()}", "NOISY_BUILD=yes")
    except BuildError:
        say("      the parallel build stopped; continuing one step at a time (slower)")
        step(log, "make", "-j1", "NOISY_BUILD=yes")


def build(local=None, say=print):
    tarball = fetch(local)
    shutil.rmtree(BUILD_DIR, ignore_errors=True)
    os.makedirs(BUILD_DIR, mode=0o700)
    if os.path.exists(BUILD_LOG):
        os.replace(BUILD_LOG, BUILD_LOG + ".previous")          # a failed build's log survives the next try
    with open(BUILD_LOG, "w", encoding="utf-8") as log:
        say(f"      building Asterisk {VERSION} with {jobs()} jobs: a few minutes on a PC, much longer on a small board")
        step(log, "tar", "-xzf", tarball, "--strip-components=1")
        step(log, "./configure", "--prefix=/usr", "--sysconfdir=/etc", "--localstatedir=/var", "--with-pjproject-bundled", "--with-jansson-bundled=no",
             f"--with-externals-cache={SOURCE_DIR}")
        step(log, "make", "menuselect.makeopts")
        options = [x for name in DISABLE for x in ("--disable", name)]
        step(log, "menuselect/menuselect", *options, "menuselect.makeopts")
        compile_all(log, say)
        os.makedirs(os.path.dirname(MARKER), exist_ok=True)
        with open(MARKER, "w", encoding="ascii") as f:
            f.write("installing\n")
        step(log, "make", "install")
        step(log, "ldconfig", cwd="/")
    with open(MARKER, "w", encoding="ascii") as f:
        f.write(VERSION + "\n")
    shutil.rmtree(BUILD_DIR, ignore_errors=True)


def own_tree(paths, user):
    """give folders and what is in them to `user`, without ever following a link (these folders are writable by that user)"""
    import pwd
    entry = pwd.getpwnam(user)
    for path in paths:
        for _, _, files, fd in os.fwalk(path):                     # does not enter links, not even `path` itself
            os.fchown(fd, entry.pw_uid, entry.pw_gid)
            for name in files:
                os.chown(name, entry.pw_uid, entry.pw_gid, dir_fd=fd, follow_symlinks=False)


def settle():
    """the configuration, sound links, owners and the service for a source-built Asterisk. Existing configuration files are never overwritten."""
    for path in DIRS:
        os.makedirs(path, exist_ok=True)
    for name, text in BASE_CONFIG.items():
        path = os.path.join("/etc/asterisk", name)
        if not os.path.lexists(path):              # a link, even one that leads nowhere, is never written through
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
    for link, target in LINKS.items():
        os.makedirs(os.path.dirname(link), exist_ok=True)
        if os.path.realpath(os.path.dirname(link)) != os.path.dirname(link):
            continue                             # its folder was turned into a link: nothing is removed or made through it
        if os.path.isdir(link) and not os.path.islink(link):
            shutil.rmtree(link)
        if not os.path.islink(link):
            os.symlink(target, link)
    own_tree(DIRS, "asterisk")
