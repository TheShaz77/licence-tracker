"""Read public publisher HTML without sending tracker credentials to candidate websites."""
from __future__ import annotations

import ipaddress
import re
import socket
from time import monotonic, sleep
from urllib.parse import quote, urljoin, urlsplit

from requests.certs import where
from urllib3 import HTTPSConnectionPool
from urllib3.exceptions import HTTPError

from ..http import ROBOTS_AGENT, USER_AGENT, rules_allow
from .national import decode_bytes

MAX_BYTES = 1_500_000


def _origin(url: str) -> str:
    parsed = urlsplit(url)
    host = (parsed.hostname or "").encode("idna").decode("ascii")
    if (parsed.scheme != "https" or parsed.username is not None or parsed.password is not None
            or parsed.port not in (None, 443) or not re.fullmatch(r"[a-z0-9.-]+\.[a-z][a-z0-9-]+", host)):
        raise ValueError("not a public HTTPS publisher URL")
    return host


def _public_ip(host: str) -> str:
    addresses = {ipaddress.ip_address(result[4][0]) for result in socket.getaddrinfo(
        host, 443, type=socket.SOCK_STREAM)}
    if not addresses or any(not ip.is_global or ip.is_multicast or ip.is_reserved
                            or getattr(ip, "ipv4_mapped", None)
                            or getattr(ip, "sixtofour", None) or getattr(ip, "teredo", None)
                            for ip in addresses):
        raise ValueError("publisher did not resolve exclusively to public addresses")
    return str(min(addresses, key=lambda ip: (ip.version, int(ip))))


class PublicPublisherClient:
    def __init__(self, publisher_url: str):
        self.domain = _origin(publisher_url).removeprefix("www.")
        self.robots = {}
        self.last_request = {}
        self.ips = {}

    def _request(self, url: str, delay: float) -> tuple[int, str, str, bytes]:
        host = _origin(url)
        if host.removeprefix("www.") != self.domain:
            raise ValueError("off-site publisher link")
        if host not in self.ips:
            self.ips[host] = _public_ip(host)
        sleep(max(0.0, self.last_request.get(host, 0) + delay - monotonic()))
        self.last_request[host] = monotonic()
        parsed = urlsplit(url)
        resource = quote(parsed.path or "/", safe="/%:@!$&'()*+,;=-._~")
        if parsed.query:
            resource += "?" + quote(parsed.query, safe="/%:@!$&'()*+,;=?-._~")
        # Connect to the checked address while validating the certificate for the original host.
        with HTTPSConnectionPool(self.ips[host], port=443, assert_hostname=host,
                                 server_hostname=host, cert_reqs="CERT_REQUIRED", ca_certs=where()) as pool:
            response = pool.urlopen(
                "GET", resource, headers={"Host": host, "User-Agent": USER_AGENT, "Accept-Encoding": "identity"},
                timeout=4, retries=False, redirect=False, preload_content=False,
            )
            try:
                location = response.headers.get("Location", "")
                kind = response.headers.get("Content-Type", "").lower()
                encoding = response.headers.get("Content-Encoding", "identity").lower()
                body = bytearray()
                can_read = (response.status == 200 and encoding == "identity"
                            and ("text/" in kind or not kind))
                if can_read:
                    deadline = monotonic() + 7
                    while len(body) < MAX_BYTES:
                        if monotonic() > deadline:
                            raise ValueError("publisher response exceeded the time budget")
                        chunk = response.read1(min(32_768, MAX_BYTES - len(body)), decode_content=False)
                        if not chunk:
                            break
                        body.extend(chunk)
                return response.status, location, kind, bytes(body)
            finally:
                response.close()

    def _allowed(self, url: str) -> tuple[bool, float]:
        host = _origin(url)
        if host not in self.robots:
            robots_url = f"https://{host}/robots.txt"
            for _ in range(3):
                status, location, kind, body = self._request(robots_url, 1)
                if status not in {301, 302, 303, 307, 308} or not location:
                    break
                robots_url = urljoin(robots_url, location)
            if status not in (200, 404, 410):
                raise ValueError(f"publisher robots file returned HTTP {status}")
            if status == 200 and (not body or "html" in kind):
                raise ValueError("publisher robots file could not be read")
            text = decode_bytes(body)
            active = False
            delay = 1.0
            for line in text.splitlines():
                directive, _, value = line.split("#", 1)[0].partition(":")
                directive, value = directive.strip().lower(), value.strip().lower()
                if directive == "user-agent":
                    active = value in {"*", ROBOTS_AGENT.split("/")[0]}
                elif active and directive == "crawl-delay":
                    try:
                        delay = max(delay, float(value))
                    except ValueError:
                        continue
            self.robots[host] = text, delay
        text, delay = self.robots[host]
        return delay <= 5 and rules_allow(text, url), delay

    def read(self, url: str) -> tuple[str, str] | None:
        try:
            for _ in range(4):
                allowed, delay = self._allowed(url)
                if not allowed:
                    return None
                status, location, kind, body = self._request(url, delay)
                if status in {301, 302, 303, 307, 308} and location:
                    url = urljoin(url, location)
                    continue
                if status == 200 and body and ("html" in kind or not kind):
                    return url, decode_bytes(body)
                return None
        except (ValueError, UnicodeError, OSError, HTTPError):
            return None
        return None
