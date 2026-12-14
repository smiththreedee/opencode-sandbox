"""Local TCP port helpers."""

import socket

from .errors import SandboxError


def port_open(port):
    """Is something already listening on this local port?"""
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


def unused_port():
    """A port the system picks, which nothing is listening on."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def find_free_port(start, reserved):
    for port in range(start, 65536):
        if port in reserved:
            continue
        with socket.socket() as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                continue
        return port
    raise SandboxError("no free port for the reverse proxy")
