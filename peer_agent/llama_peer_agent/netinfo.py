"""Detect network links (wired vs Wi-Fi) and pick the fastest one.

The farm uses this to prefer the highest-speed interface for a machine
(e.g. 1 Gb Ethernet over Wi-Fi) and fall back when it disappears. Wireless
peers are also much slower/lossier, so callers scale timeouts accordingly.
Dependency-free (stdlib) so it ships in the universal agent wheel.
"""
import json
import os
import re
import shutil
import subprocess
import sys

_VIRTUAL_PREFIXES = ("lo", "docker", "veth", "br-", "tailscale", "tun",
                     "tap", "wg", "virbr", "cni", "flannel", "podman", "zt",
                     "vnet", "dummy")


def _run(args, timeout=5, shell=False):
    try:
        p = subprocess.run(args, capture_output=True, text=True,
                           timeout=timeout, shell=shell)
        return p.returncode, p.stdout or "", p.stderr or ""
    except (OSError, subprocess.SubprocessError):
        return 1, "", ""


def _virtual(iface: str) -> bool:
    return any(iface.startswith(p) for p in _VIRTUAL_PREFIXES)


def _linux_default_iface() -> str:
    try:
        with open("/proc/net/route", encoding="utf-8") as f:
            for line in f.readlines()[1:]:
                parts = line.split()
                if len(parts) >= 2 and parts[1] == "00000000":
                    return parts[0]
    except OSError:
        pass
    return ""


def _linux_wireless_set() -> set:
    names = set()
    try:
        with open("/proc/net/wireless", encoding="utf-8") as f:
            for line in f.readlines()[2:]:
                name = line.split(":")[0].strip()
                if name:
                    names.add(name)
    except OSError:
        pass
    return names


def _linux_links():
    # interface MACs + flags
    macs, ifaces = {}, {}
    code, out, _ = _run(["ip", "-o", "link", "show"])
    if code == 0:
        for line in out.splitlines():
            m = re.match(r"\d+:\s+(\S+?)(?:@\S+)?:\s+<([^>]*)>", line)
            if not m:
                continue
            iface, flags = m.group(1), m.group(2)
            if _virtual(iface):
                continue
            if "UP" not in flags.split(","):
                continue
            ifaces[iface] = {}
            mm = re.search(r"link/\S+\s+([0-9a-fA-F:]{17})", line)
            if mm:
                macs[iface] = mm.group(1).lower()
    # interface IPv4 addresses
    code, out, _ = _run(["ip", "-4", "-o", "addr", "show"])
    if code == 0:
        for line in out.splitlines():
            m = re.match(r"\d+:\s+(\S+?)\s+inet\s+([0-9.]+)/", line)
            if not m:
                continue
            iface, ip = m.group(1), m.group(2)
            if _virtual(iface) or iface not in ifaces:
                continue
            ifaces[iface].setdefault("addresses", []).append(ip)
    default_iface = _linux_default_iface()
    wireless = _linux_wireless_set()
    links = []
    for iface, info in ifaces.items():
        addrs = info.get("addresses") or []
        if not addrs:
            continue
        is_wifi = (os.path.exists(f"/sys/class/net/{iface}/wireless")
                   or os.path.exists(f"/sys/class/net/{iface}/phy80211")
                   or iface in wireless)
        speed = None
        signal = None
        ssid = None
        bitrate = None
        if is_wifi:
            if shutil.which("iw"):
                code, out, _ = _run(["iw", "dev", iface, "link"])
                if code == 0:
                    m = re.search(r"SSID:\s*(.+)", out)
                    if m:
                        ssid = m.group(1).strip()
                    m = re.search(r"signal:\s*(-?\d+)\s*dBm", out)
                    if m:
                        signal = int(m.group(1))
                    m = re.search(r"rx bitrate:\s*([\d.]+)\s*(G|M|K)?Bit/s",
                                  out)
                    if m:
                        val = float(m.group(1))
                        unit = (m.group(2) or "M").upper()
                        bitrate = (val * 1000 if unit == "G"
                                   else val if unit == "M" else val / 1000)
        else:
            try:
                with open(f"/sys/class/net/{iface}/speed",
                          encoding="utf-8") as f:
                    sp = int(f.read().strip())
                if sp > 0:
                    speed = sp
            except (OSError, ValueError):
                pass
        speed = speed if speed is not None else bitrate
        links.append({
            "iface": iface,
            "type": "wifi" if is_wifi else "ethernet",
            "mac": macs.get(iface, ""),
            "ip": addrs[0],
            "addresses": addrs,
            "speed_mbps": round(speed, 1) if speed else None,
            "signal_dbm": signal,
            "ssid": ssid,
            "default": iface == default_iface,
        })
    return links, default_iface


def _macos_links():
    links, default_iface = [], ""
    code, out, _ = _run(["route", "-n", "get", "default"])
    if code == 0:
        m = re.search(r"interface:\s*(\S+)", out)
        if m:
            default_iface = m.group(1)
    wifi_iface = ""
    code, out, _ = _run(["networksetup", "-listallhardwareports"])
    if code == 0:
        for block in out.split("\n\n"):
            if "Wi-Fi" in block or "AirPort" in block:
                m = re.search(r"Device:\s*(\S+)", block)
                if m:
                    wifi_iface = m.group(1)
    code, out, _ = _run(["ifconfig"])
    if code != 0:
        return links, default_iface
    cur, mac = "", ""
    for line in out.splitlines():
        m = re.match(r"^(\w+):.*ether\s+([0-9a-f:]{17})", line, re.I)
        if m:
            cur, mac = m.group(1), m.group(2).lower()
            continue
        m = re.match(r"^\s+inet\s+([0-9.]+)", line)
        if m and cur and not _virtual(cur):
            links.append({
                "iface": cur, "type": "wifi" if cur == wifi_iface else "ethernet",
                "mac": mac, "ip": m.group(1), "addresses": [m.group(1)],
                "speed_mbps": None, "signal_dbm": None, "ssid": None,
                "default": cur == default_iface,
            })
    return links, default_iface


def _windows_links():
    ps = ("Get-NetIPAddress -AddressFamily IPv4 | Where-Object {$_.IPAddress "
          "-notlike '127.*'} | ForEach-Object { $a=Get-NetAdapter "
          "-InterfaceIndex $_.InterfaceIndex -ErrorAction SilentlyContinue; "
          "[pscustomobject]@{iface=$_.InterfaceAlias; ip=$_.IPAddress; "
          "mac=($a.MacAddress -replace '-',':').ToLower(); "
          "desc=$a.InterfaceDescription; media=$a.PhysicalMediaType; "
          "speed=$a.LinkSpeed} } | ConvertTo-Json -Compress")
    code, out, _ = _run(["powershell", "-NoProfile", "-NonInteractive",
                         "-Command", ps], timeout=12)
    links = []
    if code != 0 or not out.strip():
        return links, ""
    try:
        rows = json.loads(out)
        if isinstance(rows, dict):
            rows = [rows]
    except Exception:
        return links, ""
    for d in rows:
        iface = str(d.get("iface") or "")
        if _virtual(iface.lower()):
            continue
        blob = " ".join(str(d.get(k) or "") for k in ("desc", "media")).lower()
        is_wifi = any(k in blob for k in ("wireless", "802.11", "wi-fi", "wifi"))
        speed = None
        m = re.search(r"([\d.]+)\s*(Gbps|Mbps|Kbps)",
                      str(d.get("speed") or ""), re.I)
        if m:
            v, unit = float(m.group(1)), m.group(2).lower()
            speed = v * 1000 if unit == "gbps" else (
                v if unit == "mbps" else v / 1000)
        links.append({
            "iface": iface, "type": "wifi" if is_wifi else "ethernet",
            "mac": str(d.get("mac") or ""), "ip": str(d.get("ip") or ""),
            "addresses": [str(d.get("ip") or "")],
            "speed_mbps": speed, "signal_dbm": None, "ssid": None,
            "default": False,
        })
    return links, ""


def _rank(link):
    return (link.get("speed_mbps") or 0,
            0 if link.get("type") == "wifi" else 1,
            1 if link.get("default") else 0)


def links() -> list:
    try:
        if os.name == "nt":
            out, _default = _windows_links()
        elif sys.platform == "darwin":
            out, _default = _macos_links()
        else:
            out, _default = _linux_links()
    except Exception:
        out = []
    return sorted(out, key=_rank, reverse=True)


def link_info() -> dict:
    """Best link by speed (wired preferred on ties), with all links attached."""
    try:
        all_links = links()
    except Exception:
        all_links = []
    if not all_links:
        return {"iface": "", "type": "unknown", "links": []}
    best = dict(all_links[0])
    best["links"] = all_links
    return best
