"""Best-effort UPnP IGD port mapping. Failure is not fatal; the caller explains the manual forward."""
from __future__ import annotations

import re
import socket
import urllib.error
import urllib.request
from xml.etree import ElementTree as ET

SSDP = """M-SEARCH * HTTP/1.1\r
HOST: 239.255.255.250:1900\r
MAN: "ssdp:discover"\r
MX: 2\r
ST: {st}\r
\r
"""
ST_TYPES = (
    "urn:schemas-upnp-org:device:InternetGatewayDevice:1",
    "urn:schemas-upnp-org:service:WANIPConnection:1",
    "urn:schemas-upnp-org:service:WANPPPConnection:1",
    "upnp:rootdevice",
)


def _local_ipv4() -> str | None:
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("1.1.1.1", 80))
        address = probe.getsockname()[0]
        return address if not address.startswith("127.") else None
    except OSError:
        return None
    finally:
        probe.close()


def _ssdp_locations(timeout=1.5) -> list[str]:
    found: list[str] = []
    for st in ST_TYPES:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        try:
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
            sock.settimeout(timeout)
            sock.sendto(SSDP.format(st=st).encode("ascii"), ("239.255.255.250", 1900))
            while True:
                try:
                    data, _ = sock.recvfrom(4096)
                except TimeoutError:
                    break
                match = re.search(br"(?im)^location:\s*(\S+)", data)
                if match:
                    location = match.group(1).decode("ascii", "replace")
                    if location not in found:
                        found.append(location)
        except OSError:
            pass
        finally:
            sock.close()
    return found


def _service_urls(description_url: str) -> list[tuple[str, str]]:
    try:
        with urllib.request.urlopen(description_url, timeout=4) as response:
            xml = ET.fromstring(response.read())
    except (OSError, urllib.error.URLError, ET.ParseError):
        return []
    base = description_url.rsplit("/", 1)[0]
    ns = {"u": "urn:schemas-upnp-org:device-1-0"}
    found = []
    for service in xml.findall(".//u:service", ns) or xml.findall(".//{urn:schemas-upnp-org:device-1-0}service"):
        typ = (service.findtext("{urn:schemas-upnp-org:device-1-0}serviceType")
               or service.findtext("serviceType") or "")
        control = (service.findtext("{urn:schemas-upnp-org:device-1-0}controlURL")
                   or service.findtext("controlURL") or "")
        if "WANIPConnection" in typ or "WANPPPConnection" in typ:
            if control.startswith("http"):
                found.append((typ, control))
            else:
                found.append((typ, base + ("" if control.startswith("/") else "/") + control))
    return found


def _soap(url: str, service: str, action: str, body: str) -> str | None:
    envelope = (
        '<?xml version="1.0"?>'
        '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"'
        ' s:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">'
        f"<s:Body><u:{action} xmlns:u=\"{service}\">{body}</u:{action}></s:Body></s:Envelope>"
    )
    request = urllib.request.Request(
        url,
        data=envelope.encode("utf-8"),
        method="POST",
        headers={
            "content-type": 'text/xml; charset="utf-8"',
            "soapaction": f'"{service}#{action}"',
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.read().decode("utf-8", "replace")
    except (OSError, urllib.error.URLError):
        return None


def add_mapping(port: int) -> dict:
    """Try to map WAN TCP `port` to this machine. Returns a status dict, never raises."""
    lan = _local_ipv4()
    result = {"ok": False, "lan": lan, "port": port, "reason": "No UPnP gateway was found."}
    if not lan:
        result["reason"] = "This PC's LAN address could not be determined."
        return result
    for location in _ssdp_locations():
        for service, control in _service_urls(location):
            body = (
                f"<NewRemoteHost></NewRemoteHost>"
                f"<NewExternalPort>{port}</NewExternalPort>"
                f"<NewProtocol>TCP</NewProtocol>"
                f"<NewInternalPort>{port}</NewInternalPort>"
                f"<NewInternalClient>{lan}</NewInternalClient>"
                f"<NewEnabled>1</NewEnabled>"
                f"<NewPortMappingDescription>RemoteDesktop</NewPortMappingDescription>"
                f"<NewLeaseDuration>0</NewLeaseDuration>"
            )
            reply = _soap(control, service, "AddPortMapping", body)
            if reply is not None and "Fault" not in reply:
                result.update(ok=True, reason="UPnP mapped the port.", gateway=location)
                return result
            result["reason"] = "The UPnP gateway refused a TCP port mapping."
    return result
