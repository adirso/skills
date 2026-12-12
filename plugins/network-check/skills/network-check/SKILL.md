---
name: network-check
description: Use when the user asks about their internet connection or Wi-Fi on a Mac - "is my internet slow", "check my wifi signal", "am I online", "why is everything lagging", "is it my network or the site", pages or API calls timing out, Claude Code failing with connection/ETIMEDOUT/ECONNRESET errors, or a hotel/café network that "connects but nothing loads".
---

# Network Check (macOS)

**Core principle: find the first broken layer, don't just say online/offline.**
Weak Wi-Fi, a bad router, an ISP outage, broken DNS, a captive portal and a bad
proxy all feel identical to the user ("internet is slow"), but each has a
different fix. The bundled script tests every hop from the Mac outward and
returns a verdict for the first layer that fails.

## Run it

```bash
python3 scripts/netcheck.py                 # ~8s, read-only, no sudo
python3 scripts/netcheck.py --speed         # + download/upload/responsiveness (~25s more)
python3 scripts/netcheck.py --target host   # + an extra HTTPS host (repeatable)
```

Paths are relative to this skill's directory. Add `--speed` when the complaint
is about speed, video calls, downloads or lag under load. Add `--target` with
the site or API host the user is having trouble with, so `site_specific`
can tell them it is that service, not their network.

## Layers the script tests

| Layer | How | Key fields |
|---|---|---|
| Route | `route -n get default`, `networksetup` | `route.gateway`, `route.kind` (Wi-Fi/Ethernet/VPN) |
| Wi-Fi radio | `system_profiler SPAirPortDataType` | `rssi_dbm`, `snr_db`, `channel`, `tx_rate_mbps` |
| Router | ping gateway ×10 | `loss_pct`, `avg_ms`, `jitter_ms` |
| Internet | ping 1.1.1.1 and 8.8.8.8 | same, `best` host |
| DNS | `dig` system resolver vs 1.1.1.1, plus an uncached name | `rcode`, `ms` |
| Captive portal | HTTP to captive.apple.com expects "Success" | `captive_portal` |
| HTTPS | `curl` timings to api.anthropic.com, google, github | `dns_ms`, `connect_ms`, `tls_done_ms`, `total_ms` |
| Throughput | `networkQuality -c` (opt-in) | `download_mbps`, `upload_mbps`, `responsiveness_rpm` |

Thresholds: RSSI ≥ -50 excellent, -60 good, -67 fair, ≤ -75 poor. SNR > 25 dB
good, < 15 dB bad. Loss above 1% matters. Responsiveness below 200 RPM means
the connection lags under load (bufferbloat), even when the speed looks fine.

## Verdicts and what to tell the user

| `verdict` | Fix to suggest |
|---|---|
| `healthy` | Network is fine. If something still fails, it is the app or site, so re-run with `--target <host>` |
| `offline` | Not connected: turn Wi-Fi on, join a network, check the cable |
| `captive_portal` | Open any `http://` page in a browser to get the login page |
| `local_link` | Restart the router; move closer; switch to 5 GHz; try a cable |
| `isp_down` | Router is fine and the outage is upstream: restart the modem, check the ISP's status page |
| `isp_degraded` | Loss or latency beyond the router: ISP congestion; re-test later, contact the ISP if it persists |
| `dns` | Set DNS to 1.1.1.1 / 8.8.8.8 (System Settings → Network → Details → DNS) or restart the router |
| `weak_wifi` | Move closer, remove obstructions, use 5 GHz, add a mesh node/extender |
| `ok_fair_wifi` | Works, but the signal is marginal: same fixes as `weak_wifi`, less urgent |
| `proxy` | The proxy in `proxy` env vars is broken: unset it or fix it |
| `https_blocked` | VPN, firewall or corporate TLS inspection: try with the VPN off |
| `site_specific` | User's network is fine; the named host is down or blocked |
| `slow` | Connected but slow: look at which number is high (DNS ms, TLS ms, RPM) |

## Report format

Your reply is, in order:
1. **One verdict line** in plain words, with the deciding number ("Weak Wi-Fi: signal -74 dBm. Router and ISP look fine.").
2. **A short table of the layers**, one row per layer: status plus its key number.
3. **The fix**, from the table above, specific to the numbers you saw.

## Reading the output correctly

- `"status": "unknown"` means the check couldn't run. It does not mean it failed. Many routers block ping (the gateway shows `unknown`), and that alone is not a problem when the internet checks pass.
- `ssid: null` is normal: macOS hides the network name without Location permission. Don't report it as an error.
- `route.kind` = `VPN` means traffic goes through a tunnel. Router/Wi-Fi numbers then describe the VPN path, so mention it.
- Wi-Fi fields only count when `route.kind` is `Wi-Fi`. On Ethernet, ignore a weak Wi-Fi reading.
- The HTTP code for `api.anthropic.com` is usually `404` on `/`. Any HTTP code means it was reachable. Only `"status": "fail"` means unreachable.
- A single run is a snapshot. If the result is borderline or the problem comes and goes, run it 2–3 times before concluding.

## Requirements

macOS with `python3` (Xcode Command Line Tools). Everything else (`ping`, `dig`,
`curl`, `system_profiler`, `networkQuality`) ships with macOS. On Linux or
Windows, the script won't work: say so instead of guessing.
