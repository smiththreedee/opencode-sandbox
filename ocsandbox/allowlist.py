"""Allow only listed URLs through the proxy (--allow FILE).

This file is used twice: the launcher imports it to check your list, and
mitmproxy loads it as an addon (-s) to enforce it. It must only import the
standard library at module level.

One rule per line, "#" starts a comment:

    example.com                   http and https, any path
    *.example.com                 subdomains of example.com (not itself)
    192.168.0.103:8080            only that port
    https://github.com/my-org     only https, only that path and below
"""

import logging
import os
from typing import NamedTuple, Optional
from urllib.parse import unquote, urlsplit

ENV_VARIABLE = "OC_ALLOWLIST"     # tells the addon where the list is
INBOUND_VARIABLE = "OC_INBOUND"   # the exposed ports, separated by commas
BLOCKED_HEADER = "x-oc-blocked"   # marks the replies made by this addon
DEFAULT_PORTS = {"http": 80, "https": 443}


class Rule(NamedTuple):
    scheme: Optional[str]  # None: http and https
    host: str              # may start with "*."
    port: Optional[int]    # None: the default port of the scheme
    path: str              # "" means any path


# --- Rules -----------------------------------------------------------------

def normalise_host(host):
    return (host or "").lower().rstrip(".")


def parse_rule(text):
    has_scheme = "://" in text
    parts = urlsplit(text if has_scheme else f"//{text}")
    scheme = parts.scheme.lower() if has_scheme else None
    host = normalise_host(parts.hostname)
    if scheme not in (None, "http", "https"):
        raise ValueError("only http and https are supported")
    name = host[2:] if host.startswith("*.") else host
    if not name or "*" in name or "@" in parts.netloc:
        raise ValueError("expected a host name, optionally starting with '*.'")
    if parts.query or parts.fragment:
        raise ValueError("a query or fragment cannot be part of a rule")
    return Rule(scheme, host, parts.port, parts.path.rstrip("/"))


def load_rules(path):
    rules = []
    with open(path, encoding="utf-8-sig") as file:
        for number, line in enumerate(file, 1):
            words = line.split("#", 1)[0].split()
            if not words:
                continue
            try:
                if len(words) > 1:
                    raise ValueError("one rule per line")
                rules.append(parse_rule(words[0]))
            except ValueError as error:
                raise ValueError(f"line {number} '{words[0]}': {error}") from error
    return rules


def host_matches(rule, host):
    if rule.host.startswith("*."):
        return host.endswith(rule.host[1:])
    return host == rule.host


def port_matches(rule, scheme, port):
    if rule.port is not None:
        return port == rule.port
    schemes = [scheme] if scheme else [rule.scheme] if rule.scheme else DEFAULT_PORTS
    return any(port == DEFAULT_PORTS.get(s) for s in schemes)


def server_allowed(rules, host, port):
    """May a connection to this server be opened at all?"""
    host = normalise_host(host)
    return any(host_matches(r, host) and port_matches(r, None, port) for r in rules)


def path_matches(rule, path):
    if not rule.path:
        return True
    path = path.split("?", 1)[0].split("#", 1)[0]
    decoded = path
    while unquote(decoded) != decoded:
        decoded = unquote(decoded)
    # "/allowed/../secret" would otherwise escape the allowed path
    segments = [s.split(";", 1)[0] for s in decoded.split("/")]
    if "\\" in decoded or "." in segments or ".." in segments:
        return False
    return path == rule.path or path.startswith(rule.path + "/")


def url_allowed(rules, scheme, host, port, path):
    host = normalise_host(host)
    return any(rule.scheme in (None, scheme)
               and host_matches(rule, host)
               and port_matches(rule, scheme, port)
               and path_matches(rule, path)
               for rule in rules)


def host_header_matches(value, host, port):
    """A different Host header could reach another site on the same server."""
    parts = urlsplit(f"//{value}")
    return (normalise_host(parts.hostname) == normalise_host(host)
            and parts.port in (None, port))


# --- mitmproxy addon -------------------------------------------------------

class AllowList:
    def __init__(self, path, inbound=()):
        self.rules = load_rules(path)
        # Ports of --expose. The list limits where the sandbox goes, and
        # these are connections from you to it. The sandbox cannot connect to
        # them: it has no route to those ports, and through the forward proxy
        # the connection arrives on the proxy's own port.
        self.inbound = set(inbound)

    def _is_inbound(self, client):
        try:
            return client.sockname[1] in self.inbound
        except Exception:
            return False

    def http_connect(self, flow):
        """A client asks for a tunnel (used for https)."""
        try:
            allowed = server_allowed(self.rules, flow.request.host, flow.request.port)
        except Exception:  # when in doubt, block
            allowed = False
        if not allowed:
            self._block(flow, f"{flow.request.host}:{flow.request.port}")

    def requestheaders(self, flow):
        """Every request, before anything is sent to the server."""
        if self._is_inbound(flow.client_conn):
            return
        try:
            request = flow.request
            hosts = request.headers.get_all("host")
            if request.authority:
                hosts.append(request.authority)
            allowed = url_allowed(
                self.rules, request.scheme, request.host, request.port, request.path
            ) and all(host_header_matches(h, request.host, request.port)
                      for h in hosts)
        except Exception:
            allowed = False
        if not allowed:
            self._block(flow, flow.request.url)

    def server_connect(self, data):
        """Last line of defence: no connection to an unlisted server."""
        if self._is_inbound(data.client):
            return
        try:
            allowed = server_allowed(self.rules, *data.server.address[:2])
        except Exception:
            allowed = False
        if not allowed:
            data.server.error = "blocked by the sandbox allow list"
            logging.warning("BLOCKED connection to %s", data.server.address)

    def _block(self, flow, what):
        from mitmproxy import http  # only available inside mitmproxy

        logging.warning("BLOCKED %s", what)
        flow.response = http.Response.make(
            403, f"Blocked by the sandbox allow list: {what}\n",
            {BLOCKED_HEADER: "1", "content-type": "text/plain"})


# Empty when the launcher imports this file
_inbound = [int(p) for p in os.environ.get(INBOUND_VARIABLE, "").split(",") if p]
addons = []
if ENV_VARIABLE in os.environ:
    addons = [AllowList(os.environ[ENV_VARIABLE], _inbound)]
