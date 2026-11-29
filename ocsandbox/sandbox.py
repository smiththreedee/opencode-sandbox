"""Build the bwrap command line. Edit this file to change what is mounted."""

import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .capture import RESOLV_CONF, Capture, pasta_command
from .errors import SandboxError

BLUETOOTH_SOCKET = "/run/dbus/system_bus_socket"
BRIDGE_SCRIPT = Path(__file__).resolve().with_name("bridge.py")
HOST_OPENCODE = Path.home() / ".opencode/bin/opencode"

# Paths inside the sandbox
SANDBOX_PATH = "/usr/local/bin:/usr/bin:/bin"
SANDBOX_BRIDGE = "/run/oc-bridge.py"
SANDBOX_SOCKETS = "/run/oc-proxy"
SANDBOX_CA = "/run/oc-ca.pem"
SANDBOX_OPENCODE_DIR = "/home/sandbox/.opencode/bin"
SANDBOX_OPENCODE = f"{SANDBOX_OPENCODE_DIR}/opencode"


@dataclass
class SandboxSettings:
    project: Path
    home: Path                 # host directory used as the sandbox home
    ca_cert: Path
    proxy_port: int
    ports: list                # all proxy ports the sandbox must reach
    socket_dir: Path           # unix sockets leading to the proxy
    capture: Optional[Capture] = None  # set for --network
    bluetooth: bool = False


def environment(settings):
    proxy_url = f"http://127.0.0.1:{settings.proxy_port}"
    no_proxy = "localhost,127.0.0.1,::1"
    return {
        "HOME": "/home/sandbox",
        "USER": "sandbox",
        "PATH": f"{SANDBOX_OPENCODE_DIR}:{SANDBOX_PATH}",
        "TERM": os.environ.get("TERM") or "xterm-256color",
        "XDG_RUNTIME_DIR": "/run/user/1000",
        "http_proxy": proxy_url,
        "https_proxy": proxy_url,
        "HTTP_PROXY": proxy_url,
        "HTTPS_PROXY": proxy_url,
        "no_proxy": no_proxy,
        "NO_PROXY": no_proxy,
        "NODE_USE_ENV_PROXY": "1",
        "SSL_CERT_FILE": SANDBOX_CA,
        "NODE_EXTRA_CA_CERTS": SANDBOX_CA,
        "CURL_CA_BUNDLE": SANDBOX_CA,
        "GIT_SSL_CAINFO": SANDBOX_CA,
        "OPENCODE_DISABLE_AUTOUPDATE": "1",  # the binary is read-only
    }


def bwrap_command(settings):
    env = environment(settings)
    command = [
        "bwrap",
        "--die-with-parent",
        "--new-session",
        "--unshare-user",
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
    ]
    for path in ("/usr", "/bin", "/lib", "/lib64", "/etc", "/usr/local"):
        command += ["--ro-bind", path, path]
    command += [
        "--proc", "/proc",
        "--dev", "/dev",
        "--tmpfs", "/tmp",
        "--dir", "/home",
        "--dir", "/home/sandbox",
        "--bind", str(settings.home), "/home/sandbox",
        # Must come after the home mount. Resolved in case it is a symlink.
        "--ro-bind", str(HOST_OPENCODE.resolve()), SANDBOX_OPENCODE,
        "--bind", str(settings.project), "/workspace",
        "--perms", "0700", "--tmpfs", "/run/user/1000",
        "--ro-bind", str(settings.ca_cert), SANDBOX_CA,
        "--chdir", "/workspace",
    ]

    if settings.bluetooth:
        command += ["--ro-bind", BLUETOOTH_SOCKET, BLUETOOTH_SOCKET]
        env["DBUS_SYSTEM_BUS_ADDRESS"] = f"unix:path={BLUETOOTH_SOCKET}"

    python = shutil.which("python3", path=SANDBOX_PATH)
    if not python:
        raise SandboxError(f"the sandbox needs python3 in {SANDBOX_PATH}")
    command += [
        "--ro-bind", str(settings.socket_dir), SANDBOX_SOCKETS,
        "--ro-bind", str(BRIDGE_SCRIPT), SANDBOX_BRIDGE,
    ]
    inner = [python, "-I", SANDBOX_BRIDGE, SANDBOX_SOCKETS,
             *map(str, settings.ports)]

    if settings.capture is None:
        command.append("--unshare-net")  # no network apart from the proxy
    else:
        # The network comes from pasta, which runs us as root in its own user
        # namespace: switch back to your normal user and group
        command += [
            "--uid", str(os.getuid()),
            "--gid", str(os.getgid()),
            "--ro-bind", str(settings.capture.resolv_conf),
            os.path.realpath(RESOLV_CONF),
        ]

    command.append("--clearenv")
    for key, value in env.items():
        command += ["--setenv", key, value]
    command += inner
    if settings.capture is None:
        return command
    return pasta_command(command, settings.capture)
