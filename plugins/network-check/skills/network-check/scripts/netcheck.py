#!/usr/bin/env python3
"""Layered internet diagnosis for macOS. Read-only, no sudo, stdlib only.

Tests each hop from the Mac outward (Wi-Fi radio -> router -> internet -> DNS ->
HTTP/captive portal -> HTTPS targets -> optional throughput) and prints one JSON
object. Every external command has a hard timeout so a dead network cannot hang it.

Usage: python3 netcheck.py [--speed] [--target HOST ...]
"""
import argparse
import concurrent.futures as cf
import json
import os
import re
import shutil
import subprocess
import sys
import time

DEFAULT_TARGETS = ["api.anthropic.com", "www.google.com", "github.com"]


def run(cmd, timeout):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return None, "", "timeout"
    except FileNotFoundError:
        return None, "", "missing:" + cmd[0]


# ---------- layer 0: default route / interface ----------
def default_route():
    rc, out, _ = run(["route", "-n", "get", "default"], 3)
    gw = re.search(r"gateway:\s*(\S+)", out or "")
    iface = re.search(r"interface:\s*(\S+)", out or "")
    return (gw.group(1) if gw else None), (iface.group(1) if iface else None)


def iface_kind(iface):
    """Map a BSD device (en0) to its hardware port name (Wi-Fi, Ethernet, ...)."""
    if not iface:
        return None
    if iface.startswith("utun") or iface.startswith("ipsec") or iface.startswith("ppp"):
        return "VPN"
    _, out, _ = run(["networksetup", "-listallhardwareports"], 5)
    port = None
    for line in (out or "").splitlines():
        if line.startswith("Hardware Port:"):
            port = line.split(":", 1)[1].strip()
        elif line.startswith("Device:") and line.split(":", 1)[1].strip() == iface:
            return port
    return "unknown"


# ---------- layer 1: Wi-Fi radio ----------
def wifi():
    rc, out, err = run(["system_profiler", "SPAirPortDataType", "-json"], 15)
    if rc is None or not out:
        return {"status": "unknown", "note": "system_profiler failed: " + err}
    try:
        ifaces = json.loads(out)["SPAirPortDataType"][0]["spairport_airport_interfaces"]
    except (KeyError, IndexError, ValueError):
        return {"status": "unknown", "note": "could not parse Wi-Fi data"}
    for i in ifaces:
        cur = i.get("spairport_current_network_information")
        if not cur or "spairport_signal_noise" not in cur:
            continue
        m = re.match(r"(-?\d+) dBm / (-?\d+) dBm", cur["spairport_signal_noise"])
        rssi, noise = (int(m.group(1)), int(m.group(2))) if m else (None, None)
        snr = rssi - noise if m else None
        if rssi is None:
            status = "unknown"
        elif rssi <= -75 or snr < 15:
            status = "fail"
        elif rssi <= -67 or snr < 25:
            status = "warn"
        else:
            status = "ok"
        ssid = cur.get("_name")
        return {
            "status": status,
            "interface": i.get("_name"),
            "ssid": None if ssid in (None, "<redacted>") else ssid,
            "rssi_dbm": rssi,
            "noise_dbm": noise,
            "snr_db": snr,
            "channel": cur.get("spairport_network_channel"),
            "phy_mode": cur.get("spairport_network_phymode"),
            "tx_rate_mbps": cur.get("spairport_network_rate"),
        }
    return {"status": "unknown", "note": "Wi-Fi not associated to a network"}


# ---------- layers 2-3: ping ----------
def ping(host, count=10, max_avg=150, max_jitter=50):
    rc, out, err = run(["ping", "-c", str(count), "-i", "0.2", "-t", "6", host], 9)
    loss = re.search(r"([\d.]+)% packet loss", out or "")
    rtt = re.search(r"= ([\d.]+)/([\d.]+)/([\d.]+)/([\d.]+) ms", out or "")
    res = {"host": host, "loss_pct": float(loss.group(1)) if loss else None}
    if rtt:
        res.update(min_ms=float(rtt.group(1)), avg_ms=float(rtt.group(2)),
                   max_ms=float(rtt.group(3)), jitter_ms=float(rtt.group(4)))
    if res["loss_pct"] is None:
        res["status"], res["note"] = "unknown", (err or "no ping output").strip()[:120]
    elif res["loss_pct"] >= 100:
        res["status"] = "fail"
    elif (res["loss_pct"] > 1 or res.get("avg_ms", 0) > max_avg
          or res.get("jitter_ms", 0) > max_jitter):
        res["status"] = "warn"
    else:
        res["status"] = "ok"
    return res


def gateway_check(gw):
    if not gw:
        return {"status": "fail", "note": "no default route (not connected to any network)"}
    # Router RTT should be small. Mac Wi-Fi power-save/AWDL causes occasional
    # 50-100 ms spikes even on a good link, so judge on avg and loss, not max.
    r = ping(gw, max_avg=50, max_jitter=60)
    if r["status"] == "fail":
        r["note"] = "router does not answer ping (some routers block ICMP; judge with the internet checks)"
        r["status"] = "unknown"
    return r


def internet_check():
    rs = [ping("1.1.1.1"), ping("8.8.8.8")]
    best = min(rs, key=lambda r: (r["loss_pct"] if r["loss_pct"] is not None else 999,
                                  r.get("avg_ms", 9999)))
    return {"status": best["status"], "best": best["host"], "results": rs}


# ---------- layer 4: DNS ----------
def dig(name, server=None):
    cmd = ["dig", "+time=2", "+tries=1", name]
    if server:
        cmd.insert(1, "@" + server)
    rc, out, err = run(cmd, 5)
    st = re.search(r"status: (\w+)", out or "")
    qt = re.search(r"Query time: (\d+) msec", out or "")
    sv = re.search(r"SERVER: ([^#\s]+)", out or "")
    return {
        "server": sv.group(1) if sv else server,
        "rcode": st.group(1) if st else ("TIMEOUT" if "timed out" in (out + err) else None),
        "ms": int(qt.group(1)) if qt else None,
    }


def dns_check():
    if not shutil.which("dig"):
        return {"status": "unknown", "note": "dig not installed"}
    # A unique-ish name per run defeats resolver caches so the timing is real.
    probe = "netcheck-%d.example.com" % int(time.time())
    sysr, pub = dig("apple.com"), dig("apple.com", "1.1.1.1")
    cold = dig(probe)
    ok = lambda r: r["rcode"] == "NOERROR"
    if not ok(sysr) and ok(pub):
        status, note = "fail", "system DNS resolver is broken but public DNS works"
    elif not ok(sysr) and not ok(pub):
        status, note = "fail", "no DNS answers at all"
    elif (sysr["ms"] or 0) > 200 or (cold["ms"] or 0) > 500:
        status, note = "warn", "DNS answers but slowly"
    else:
        status, note = "ok", None
    return {"status": status, "note": note, "system": sysr, "public_1.1.1.1": pub,
            "uncached_lookup": cold}


# ---------- layer 5: captive portal / plain HTTP ----------
def captive_check():
    rc, out, err = run(["curl", "-s", "--max-time", "6", "-w", "\n%{http_code}",
                        "http://captive.apple.com/hotspot-detect.html"], 8)
    if rc is None or rc != 0:
        return {"status": "fail", "note": "plain HTTP request failed (curl rc=%s)" % rc}
    body, _, code = out.rpartition("\n")
    if "Success" in body:
        return {"status": "ok", "http_code": code}
    return {"status": "fail", "captive_portal": True, "http_code": code,
            "note": "a login/portal page intercepted the request"}


# ---------- layer 6: HTTPS targets ----------
def https_check(host):
    fmt = "%{http_code} %{time_namelookup} %{time_connect} %{time_appconnect} %{time_total}"
    rc, out, err = run(["curl", "-s", "-o", "/dev/null", "--max-time", "8", "-w", fmt,
                        "https://" + host], 10)
    parts = (out or "").split()
    if rc != 0 or len(parts) != 5:
        return {"host": host, "status": "fail", "curl_rc": rc}
    code, dns, conn, tls, total = parts[0], *(round(float(x) * 1000) for x in parts[1:])
    status = "warn" if total > 1500 else "ok"
    return {"host": host, "status": status, "http_code": code, "dns_ms": dns,
            "connect_ms": conn, "tls_done_ms": tls, "total_ms": total}


# ---------- layer 7: throughput ----------
def speed_check():
    if not shutil.which("networkQuality"):
        return {"status": "unknown", "note": "networkQuality not available"}
    rc, out, err = run(["networkQuality", "-c", "-M", "25"], 40)
    try:
        d = json.loads(out)
    except ValueError:
        return {"status": "unknown", "note": "networkQuality failed: " + (err or "")[:120]}
    down = round(d.get("dl_throughput", 0) / 1e6, 1)
    up = round(d.get("ul_throughput", 0) / 1e6, 1)
    rpm = d.get("responsiveness") or d.get("dl_responsiveness")
    rpm = round(rpm) if rpm else None
    if down < 5 or (rpm is not None and rpm < 200):
        status = "warn"
    else:
        status = "ok"
    return {"status": status, "download_mbps": down, "upload_mbps": up,
            "responsiveness_rpm": rpm}


# ---------- verdict ----------
def verdict(r):
    w, gw, inet, dns, cap, https = (r.get(k, {}) for k in
                                    ("wifi", "gateway", "internet", "dns", "captive_portal", "https"))
    on_wifi = r["route"]["kind"] == "Wi-Fi"
    if not r["route"]["gateway"]:
        return "offline", "No network connection (no default route)."
    if cap.get("captive_portal"):
        return "captive_portal", "Network wants a browser login (hotel/café portal)."
    if inet["status"] == "fail" and cap["status"] == "fail" and all(h["status"] == "fail" for h in https):
        if gw["status"] in ("ok", "warn"):
            return "isp_down", "Router reachable but nothing beyond it: ISP/modem outage."
        return "local_link", "Cannot reach the router or the internet: Wi-Fi/cable/router problem."
    if dns["status"] == "fail":
        return "dns", "Internet works by IP but name lookups fail: DNS problem."
    # Hard HTTPS failures outrank soft latency warnings.
    failed = [h["host"] for h in https if h["status"] == "fail"]
    if failed and len(failed) == len(https):
        if r["proxy"]:
            return "proxy", "Ping works but every HTTPS request fails while a proxy is set: check the proxy."
        return "https_blocked", "Ping works but HTTPS fails everywhere: firewall, VPN or TLS interception."
    if failed:
        return "site_specific", "Internet works; only these are unreachable: " + ", ".join(failed)
    if on_wifi and w.get("status") == "fail":
        return "weak_wifi", "Weak Wi-Fi signal is the bottleneck."
    if gw["status"] == "warn":
        return "local_link", "Slow or lossy link to the router (Wi-Fi interference or router)."
    if inet["status"] == "warn":
        return "isp_degraded", "Local link fine but loss/latency beyond the router: ISP side."
    if dns["status"] == "warn" or any(h["status"] == "warn" for h in https):
        return "slow", "Connected but slow responses (DNS or HTTPS)."
    if on_wifi and w.get("status") == "warn":
        return "ok_fair_wifi", "Working, but Wi-Fi signal is only fair."
    if r.get("speed", {}).get("status") == "warn":
        return "slow", "Connected but low throughput or poor responsiveness under load."
    return "healthy", "Connection looks healthy."


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--speed", action="store_true", help="also run networkQuality (~25s)")
    ap.add_argument("--target", action="append", help="extra HTTPS host to test")
    a = ap.parse_args()
    if sys.platform != "darwin":
        print(json.dumps({"verdict": "unsupported", "summary": "netcheck.py is macOS-only."}))
        sys.exit(2)

    t0 = time.time()
    gw, iface = default_route()
    targets = DEFAULT_TARGETS + (a.target or [])
    # Phase 1: latency probes alone, so our own HTTP traffic doesn't inflate them.
    with cf.ThreadPoolExecutor(max_workers=4) as ex:
        f1 = {"kind": ex.submit(iface_kind, iface), "wifi": ex.submit(wifi),
              "gateway": ex.submit(gateway_check, gw), "internet": ex.submit(internet_check)}
        res = {k: f.result() for k, f in f1.items()}
    # Phase 2: DNS, captive portal and HTTPS in parallel.
    with cf.ThreadPoolExecutor(max_workers=8) as ex:
        dns_f, cap_f = ex.submit(dns_check), ex.submit(captive_check)
        https_f = [ex.submit(https_check, h) for h in targets]
        res.update(dns=dns_f.result(), captive_portal=cap_f.result(),
                   https=[f.result() for f in https_f])
    # Phase 3 (opt-in): throughput saturates the link, so it runs last and alone.
    if a.speed:
        res["speed"] = speed_check()

    out = {"route": {"gateway": gw, "interface": iface, "kind": res.pop("kind")}}
    out.update(res)
    out["proxy"] = {k: v for k, v in os.environ.items()
                    if k.lower() in ("http_proxy", "https_proxy", "all_proxy", "no_proxy")}
    code, text = verdict(out)
    out = {"verdict": code, "summary": text, "elapsed_s": round(time.time() - t0, 1), **out}
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
