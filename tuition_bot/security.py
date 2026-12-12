"""Security helpers: encrypted secrets, where a request comes from, login lockout, safe fetching.

Secrets at rest (Windows DPAPI)
    Your Claude API key, MySQL password and the app's access token are stored
    encrypted with your Windows account ("dpapi:..." in the file). The project folder is on the
    OneDrive-synced Desktop: a copy of data/ in the cloud, on a backup disk or on another PC is useless
    without your Windows login. Old plain-text values are encrypted the first time they are read.

Where a request comes from
    local    this laptop (a browser here, or a local tool)
    tailnet  your Tailscale devices (directly on 100.x, or through `tailscale serve`)
    lan      the same Wi-Fi / network: plain HTTP, NOT encrypted (off unless server: allow_wifi)
    public   the internet (Tailscale Funnel, a tunnel, port forwarding: off unless server: allow_internet)
    Requests proxied by a program on this laptop (tailscale serve / funnel, cloudflared, ngrok...) arrive
    from 127.0.0.1: the proxy headers decide. Funnel traffic is always "public".
"""
import base64
import ctypes
import ipaddress
import os
import socket
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse


def write_atomic(path, text):
    """Write a file so another process never reads it half-written (server and workers share data/)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)

# ---------------- secrets at rest: Windows DPAPI ----------------
PREFIX = "dpapi:"
_ENTROPY = b"TuitionBot secret v1"
JOBBOT_ENTROPY = b"JobBot secret v1"     # to read JobBot's access key (resume link)
DPAPI = sys.platform == "win32"


class SecretError(RuntimeError):
    """A saved secret can't be decrypted (saved by another Windows user or PC)."""


if DPAPI:
    from ctypes import wintypes

    class _Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    _crypt32, _kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _kernel32.LocalFree.restype = ctypes.c_void_p

    def _in(data):
        buf = ctypes.create_string_buffer(data, len(data))
        return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

    def _call(fn, data, *, protect, entropy=None):
        blob, keep = _in(data)
        ent, keep2 = _in(entropy or _ENTROPY)
        out = _Blob()
        flags = 0x1                                   # CRYPTPROTECT_UI_FORBIDDEN: never show a dialog
        args = (ctypes.byref(blob), "TuitionBot" if protect else None, ctypes.byref(ent), None, None, flags,
                ctypes.byref(out))
        if not fn(*args):
            raise ctypes.WinError()
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            _kernel32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))
            del keep, keep2


def is_protected(value):
    return isinstance(value, str) and value.startswith(PREFIX)


def protect(value):
    """Encrypt a secret for this Windows user. Empty and already-encrypted values are returned as they are."""
    if not value or is_protected(value) or not DPAPI:
        return value
    raw = _call(_crypt32.CryptProtectData, value.encode("utf-8"), protect=True)
    return PREFIX + base64.b64encode(raw).decode("ascii")


def unprotect(value, entropy=None):
    """Decrypt a value written by protect(). Plain (old) values are returned unchanged."""
    if not is_protected(value):
        return value or ""
    if not DPAPI:
        raise SecretError("This secret was encrypted on Windows and can't be read here.")
    try:
        raw = _call(_crypt32.CryptUnprotectData, base64.b64decode(value[len(PREFIX):]), protect=False,
                    entropy=entropy)
    except (OSError, ValueError) as e:
        raise SecretError("A saved password can't be decrypted: it was saved by another Windows user or "
                          "another PC. Enter it again in the app.") from e
    return raw.decode("utf-8")


# ---------------- where a request comes from ----------------
TAILNET = [ipaddress.ip_network(n) for n in ("100.64.0.0/10", "fd7a:115c:a1e0::/48")]
PROXY_HEADERS = ("x-forwarded-for", "forwarded", "x-real-ip", "cf-connecting-ip", "true-client-ip")


def classify_ip(ip):
    try:
        a = ipaddress.ip_address((ip or "").strip().strip("[]").split("%")[0])
    except ValueError:
        return "public"
    if a.version == 6 and a.ipv4_mapped:
        a = a.ipv4_mapped
    if a.is_loopback:
        return "local"
    if any(a in n for n in TAILNET):
        return "tailnet"
    if a.is_private or a.is_link_local:
        return "lan"
    return "public"


def _forwarded_ip(headers):
    xff = headers.get("x-forwarded-for")
    if xff:                                           # the right-most entry is the one our proxy added
        return xff.split(",")[-1].strip()
    for h in ("x-real-ip", "cf-connecting-ip", "true-client-ip"):
        if headers.get(h):
            return headers[h].strip()
    fwd = headers.get("forwarded") or ""               # RFC 7239: for=1.2.3.4:5678 / for="[2001:db8::1]:80"
    for part in reversed(fwd.split(",")):
        for kv in part.split(";"):
            k, _, v = kv.strip().partition("=")
            if k.lower() == "for":
                v = v.strip().strip('"')
                if v.startswith("["):
                    return v[1:].split("]")[0]
                return v.rsplit(":", 1)[0] if v.count(":") == 1 else v
    return ""


def client_info(headers, peer):
    """{'net': local|tailnet|lan|public, 'ip': the real client address, 'proxied': bool, 'user': login}.
    headers: a case-insensitive mapping (Starlette Headers) or a dict with lower-case keys."""
    net = classify_ip(peer)
    info = {"net": net, "ip": peer or "", "proxied": False, "user": ""}
    if net != "local":
        return info
    if headers.get("tailscale-funnel-request"):       # Tailscale Funnel: anyone on the internet
        info.update(net="public", proxied=True, ip=_forwarded_ip(headers) or "internet (funnel)")
        return info
    if any(headers.get(h) for h in PROXY_HEADERS):    # a program on this laptop forwarded the request
        ip = _forwarded_ip(headers)
        info.update(proxied=True, ip=ip or "unknown", net=classify_ip(ip) if ip else "public")
        info["user"] = headers.get("tailscale-user-login") or ""
    return info


NET_LABEL = {"local": "this laptop", "tailnet": "Tailscale (encrypted)", "lan": "plain Wi-Fi (not encrypted)",
             "public": "the internet"}


def allowed(net, server_cfg):
    if net in ("local", "tailnet"):
        return True
    if net == "lan":
        return bool((server_cfg or {}).get("allow_wifi", False))
    return bool((server_cfg or {}).get("allow_internet", False))


def refusal(net):
    if net == "lan":
        return ("AI Tuition refuses plain Wi-Fi connections: they are not encrypted, so your access key and data "
                "could be read by others on the network. Open AI Tuition through Tailscale (the https://…ts.net "
                "address), or set 'allow_wifi': true in data/settings.json and restart.")
    return ("AI Tuition refuses connections from the internet. Use Tailscale (the https://…ts.net address). "
            "To allow it anyway: 'allow_internet': true in data/settings.json.")


# ---------------- login lockout ----------------
class Lockout:
    """After too many wrong access keys from one address, refuse it for a while."""

    def __init__(self, limit=20, window=600, block=900):
        self.limit, self.window, self.block = limit, window, block
        self.fails, self.blocked_until, self.total = {}, {}, 0
        self.lock = threading.Lock()

    def is_blocked(self, key):
        with self.lock:
            until = self.blocked_until.get(key, 0)
            if until and until < time.time():
                self.blocked_until.pop(key, None)
                return False
            return bool(until)

    def failed(self, key):
        now = time.time()
        with self.lock:
            self.total += 1
            hits = [t for t in self.fails.get(key, []) if now - t < self.window] + [now]
            self.fails[key] = hits
            if len(hits) >= self.limit:
                self.blocked_until[key] = now + self.block
                self.fails.pop(key, None)

    def succeeded(self, key):
        with self.lock:
            self.fails.pop(key, None)

    def status(self):
        with self.lock:
            now = time.time()
            return {"failed_total": self.total,
                    "blocked": [k for k, u in self.blocked_until.items() if u > now]}


# ---------------- devices that used the app (since the server started) ----------------
class Devices:
    def __init__(self):
        self.seen, self.lock = {}, threading.Lock()

    def touch(self, label, net):
        with self.lock:
            d = self.seen.setdefault(label, {"device": label, "net": net, "first": time.strftime("%Y-%m-%d %H:%M"),
                                             "requests": 0})
            d.update(net=net, last=time.strftime("%Y-%m-%d %H:%M"))
            d["requests"] += 1
            if len(self.seen) > 50:
                oldest = sorted(self.seen.values(), key=lambda x: x["last"])[0]["device"]
                self.seen.pop(oldest, None)

    def list(self):
        with self.lock:
            return sorted(self.seen.values(), key=lambda x: x["last"], reverse=True)


# ---------------- fetching pages for scraped links (never this laptop or your network) ----------------
class UnsafeURL(ValueError):
    pass


def check_public_url(url):
    """Refuse http(s) URLs whose host is (or resolves to) this laptop, your network or Tailscale."""
    u = urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise UnsafeURL(f"Not a web address: {url[:80]}")
    try:
        addrs = {i[4][0] for i in socket.getaddrinfo(u.hostname, u.port or (443 if u.scheme == "https" else 80),
                                                     proto=socket.IPPROTO_TCP)}
    except socket.gaierror as e:
        raise UnsafeURL(f"Unknown host {u.hostname}") from e
    bad = [a for a in addrs if classify_ip(a) != "public"]
    if bad:
        raise UnsafeURL(f"{u.hostname} points to a private address ({bad[0]}): not fetched")


def safe_get(url, max_redirects=4, **kw):
    """requests.get that refuses private / local addresses, also after each redirect."""
    import requests
    kw.setdefault("timeout", 15)
    for _ in range(max_redirects + 1):
        check_public_url(url)
        r = requests.get(url, allow_redirects=False, **kw)
        if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
            url = urljoin(url, r.headers["location"])
            continue
        return r
    raise UnsafeURL("Too many redirects")


def safe_url(url):
    """Only http(s) links are shown or opened (a 'javascript:' link from a scraped page could run code)."""
    u = (url or "").strip()
    return u if urlparse(u).scheme in ("http", "https") else ""


# ---------------- HTTP security headers ----------------
CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob: https://i.ytimg.com; "
       "frame-src https://www.youtube-nocookie.com; connect-src 'self'; font-src 'self'; manifest-src 'self'; worker-src 'self'; object-src 'none'; "
       "base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
HEADERS = [(b"x-content-type-options", b"nosniff"), (b"referrer-policy", b"no-referrer"),
           (b"x-frame-options", b"DENY"), (b"cross-origin-opener-policy", b"same-origin"),
           (b"permissions-policy", b"camera=(), microphone=(self), geolocation=(), payment=(), usb=()")]
