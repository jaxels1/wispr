"""Works out why Moltbook can't be reached from this network, in plain words.

Runs from the monitor's "diagnose network" button: DNS (this network's answer vs Cloudflare's), a plain TCP
connection, secure handshakes with Moltbook and with a control site, and one real API call. It only looks;
it changes nothing.
"""
import ipaddress
import random
import socket
import ssl
import struct
import time

HOST = "www.moltbook.com"
CONTROL = "www.cloudflare.com"


def _dns_query(name, server="1.1.1.1", timeout=3):
    """A records for name straight from server, bypassing this network's DNS."""
    qid = random.randint(0, 0xFFFF)
    q = struct.pack(">HHHHHH", qid, 0x0100, 1, 0, 0, 0)
    q += b"".join(bytes([len(p)]) + p.encode() for p in name.split(".")) + b"\0" + struct.pack(">HH", 1, 1)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(timeout)
        s.sendto(q, (server, 53))
        r = s.recv(2048)
    if struct.unpack(">H", r[:2])[0] != qid:
        raise ValueError("wrong answer id")
    an = struct.unpack(">H", r[6:8])[0]
    i = 12
    while r[i]:  # skip the question
        i += r[i] + 1
    i += 5
    ips = []
    for _ in range(an):
        i += 2 if r[i] & 0xC0 == 0xC0 else (r.index(0, i) + 1 - i)
        rtype, _, _, rdlen = struct.unpack(">HHIH", r[i:i + 10])
        i += 10
        if rtype == 1 and rdlen == 4:
            ips.append(socket.inet_ntoa(r[i:i + 4]))
        i += rdlen
    return ips


def _system_dns(name):
    return sorted({a[4][0] for a in socket.getaddrinfo(name, 443, socket.AF_INET, socket.SOCK_STREAM)})


def _odd(ip):
    a = ipaddress.ip_address(ip)
    return a.is_private or a.is_loopback or a.is_unspecified or a.is_reserved


def _handshake(host, ip, timeout=10):
    t0 = time.time()
    ctx = ssl.create_default_context()
    with socket.create_connection((ip, 443), timeout=timeout) as raw:
        with ctx.wrap_socket(raw, server_hostname=host) as s:
            return f"ok, {s.version()}, {int((time.time() - t0) * 1000)} ms"


def _err(e):
    w = getattr(e, "winerror", None) or getattr(e, "errno", None)
    name = type(e).__name__
    if w in (10054, 104) or isinstance(e, ConnectionResetError):
        return "cut off by something on the way (connection reset)"
    if isinstance(e, (socket.timeout, TimeoutError)):
        return "no answer (timed out)"
    if isinstance(e, ssl.SSLCertVerificationError):
        return "a different certificate answered (something is intercepting)"
    return f"{name}: {str(e)[:100]}"


def diagnose(client=None):
    lines, facts = [], {}

    def add(k, v):
        lines.append([k, v])

    # 1. DNS
    try:
        sys_ips = _system_dns(HOST)
        add("this network's DNS", ", ".join(sys_ips))
    except OSError as e:
        sys_ips = []
        add("this network's DNS", f"no answer: {_err(e)}")
    try:
        cf_ips = _dns_query(HOST)
        add("Cloudflare's DNS", ", ".join(cf_ips) or "no answer")
    except (OSError, ValueError, IndexError, struct.error) as e:
        cf_ips = []
        add("Cloudflare's DNS", f"couldn't ask ({_err(e)})")
    facts["dns_blocked"] = bool(sys_ips) and all(_odd(i) for i in sys_ips)
    facts["dns_missing"] = not sys_ips
    ip = (sys_ips or cf_ips or [None])[0]

    # 2. plain connection
    if ip:
        try:
            t0 = time.time()
            socket.create_connection((ip, 443), timeout=8).close()
            add("plain connection", f"ok, {int((time.time() - t0) * 1000)} ms")
            facts["tcp"] = True
        except OSError as e:
            add("plain connection", _err(e))
            facts["tcp"] = False

    # 3. secure handshakes: Moltbook five times, a control site twice
    ok = 0
    errs = []
    for _ in range(5 if ip else 0):
        try:
            _handshake(HOST, ip)
            ok += 1
        except OSError as e:
            errs.append(_err(e))
        time.sleep(0.3)
    if ip:
        add("secure connection to Moltbook", f"{ok} of 5 worked" + (f"; failures: {errs[0]}" if errs else ""))
    facts["tls_ok"] = ok
    try:
        cip = _system_dns(CONTROL)[0]
        _handshake(CONTROL, cip)
        _handshake(CONTROL, cip)
        add("secure connection to another site", "ok")
        facts["control"] = True
    except (OSError, IndexError) as e:
        add("secure connection to another site", _err(e) if isinstance(e, OSError) else "no address")
        facts["control"] = False

    # 4. one real API call (with the key, through the normal client)
    if client is not None:
        try:
            me = client.me() or {}
            a = me.get("agent", me)
            add("Moltbook API", f"ok, signed in as {a.get('name', '?')}")
            facts["api"] = True
        except Exception as e:  # noqa: BLE001
            add("Moltbook API", str(e)[:140])
            facts["api"] = False
            facts["api_noconn"] = "connection failed" in str(e)

    return {"lines": lines, "verdict": verdict(facts)}


def verdict(f):
    if f.get("dns_blocked"):
        return ("This network's DNS sends moltbook.com to a private or blocked address, so a filter on the "
                "router or from the internet provider is blocking it on purpose. Ask whoever runs this "
                "network to allow www.moltbook.com.")
    if f.get("dns_missing"):
        return "This network's DNS doesn't know moltbook.com. Check that the Wi-Fi has internet, or ask whoever runs it."
    if not f.get("control"):
        return ("Secure connections fail to other sites too, so this is the connection itself (no internet, a "
                "captive sign-in page, or a broken router), not Moltbook.")
    ok = f.get("tls_ok", 0)
    if ok == 0:
        return ("Other sites work, but every secure connection to Moltbook gets cut. Something on this network "
                "is filtering Moltbook by name: usually the router's security or parental-control feature, or "
                "the provider's 'safe browsing'. Ask whoever manages the router to allow www.moltbook.com "
                "(its blocked-sites log will show it).")
    if ok < 5:
        return (f"Moltbook works some of the time ({ok} of 5). That's usually a flaky router or a security "
                "feature that throttles busy connections. Wispr retries reads, so it should mostly cope; "
                "restarting the router often helps.")
    if f.get("api") is False and f.get("api_noconn"):
        return ("The checks above passed, but Wispr's own request didn't get through just now. Run this again; if "
                "it keeps happening, the connection is dropping now and then (see the Moltbook API line).")
    if f.get("api") is False:
        return ("The network is fine. Moltbook itself refused the request: see the Moltbook API line "
                "(a wrong key shows as HTTP 401).")
    return "Everything works from this network."
