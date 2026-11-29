"""--network mode: give the sandbox its own network and record what leaves it.

pasta (package "passt") connects a private network namespace to the outside
without root, and writes every packet that crosses it to a pcap file. Programs
cannot get around this by ignoring the proxy settings.

    sandbox ──► proxy bridge ──► mitmproxy      decrypted, in the flow file
    sandbox ──► anything else ──► pasta         every packet, in the pcap file
"""

import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from .errors import SandboxError

TUN_DEVICE = "/dev/net/tun"
RESOLV_CONF = "/etc/resolv.conf"
# pasta forwards DNS queries sent here to the host's resolver
DNS_ADDRESS = "169.254.1.1"


@dataclass
class Capture:
    pcap_file: Path
    resolv_conf: Path    # replaces /etc/resolv.conf inside the sandbox


def check_capture_requirements():
    if not shutil.which("pasta"):
        raise SandboxError("--network needs 'pasta' (package 'passt')")
    if os.getuid() == 0:
        raise SandboxError("--network cannot run as root; use your normal user")
    if not os.access(TUN_DEVICE, os.R_OK | os.W_OK):
        raise SandboxError(f"--network needs read and write access to {TUN_DEVICE}")


def write_resolv_conf(directory):
    """Write a resolv.conf that sends DNS through the captured network."""
    try:
        host_lines = Path(RESOLV_CONF).read_text(errors="replace").splitlines()
    except OSError:
        host_lines = []
    # The host's server may be a local one the sandbox cannot reach
    kept = [line for line in host_lines
            if line.split()[:1] and line.split()[0] in ("search", "domain", "options")]
    path = directory / "resolv.conf"
    path.write_text("\n".join([f"nameserver {DNS_ADDRESS}", *kept]) + "\n")
    return path


def pasta_command(command, capture):
    """Wrap `command` so that it runs in a captured network namespace."""
    return [
        "pasta",
        "--foreground",
        "--quiet",
        "--config-net",
        # No port forwarding in either direction: the host's local services stay
        # out of reach, and nothing in the sandbox is exposed on the host
        "--tcp-ports", "none",
        "--udp-ports", "none",
        "--tcp-ns", "none",
        "--udp-ns", "none",
        "--no-map-gw",
        "--dns-forward", DNS_ADDRESS,
        # The only file pasta writes. No --log-file: pasta opens its log for
        # reading too, which its AppArmor profile does not allow. Its warnings
        # and errors go to the terminal instead
        "--pcap", str(capture.pcap_file),
        "--",
        *command,
    ]
