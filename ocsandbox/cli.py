"""Command line handling and the overall startup sequence."""

import argparse
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import termios
from pathlib import Path

from .allowlist import load_rules, server_allowed
from .bridge import start_host_bridge
from .capture import Capture, check_capture_requirements, write_resolv_conf
from .config import split_url, warn
from .configsync import sync_config
from .datadir import DataDir, resolve_project
from .errors import SandboxError
from .gui import (READY_FILE, SOCKET_NAME, Attach, browser_folders,
                  check_gui_requirements, server_command, write_wrappers)
from .mounts import parse_mounts, parse_path
from .net import find_free_port, port_open, unused_port
from .proxy import Proxy
from .sandbox import (BLUETOOTH_SOCKET, HOST_OPENCODE, SandboxSettings,
                      bwrap_command)


def port_number(text):
    if not text.isdigit() or not 0 < int(text) < 65536:
        raise argparse.ArgumentTypeError(f"invalid port '{text}'")
    return int(text)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Start mitmproxy on the host, point every opencode provider "
                    "baseURL at it, and open a bwrap shell. All data is kept "
                    "in a sandbox_data folder next to PROJECT_DIR.",
        epilog="By default the network is isolated and the proxy is the only way out.")
    parser.add_argument("project", nargs="?", default=".", metavar="PROJECT_DIR")
    ui = parser.add_mutually_exclusive_group()
    ui.add_argument("--web", dest="ui", action="store_const", const="web",
                    default="web", help="run mitmweb, with a browser UI (default)")
    ui.add_argument("--no-ui", dest="ui", action="store_const", const="none",
                    help="run mitmdump: log and flow file only")
    parser.add_argument("--network", action="store_true",
                        help="allow direct internet and LAN access, and record all "
                             "of it in a pcap file (needs pasta)")
    parser.add_argument("--allow", metavar="FILE",
                        help="block everything except the URLs listed in FILE "
                             "(not with --network)")
    parser.add_argument("--port", type=port_number, default=8085,
                        help="forward proxy port (default: %(default)s)")
    parser.add_argument("--web-port", type=port_number, default=8081,
                        help="mitmweb UI port (default: %(default)s)")
    parser.add_argument("--config", metavar="FILE",
                        help="extra opencode config, merged into the sandbox config")
    parser.add_argument("--bluetooth", action="store_true",
                        help="expose the system D-Bus so BlueZ works")
    parser.add_argument("--ro-mount", action="append", default=[],
                        metavar="SRC[:DEST]",
                        help="make a host folder or file visible, read-only, inside "
                             "the sandbox (at the same path unless DEST is given). "
                             "Can be repeated")
    parser.add_argument("--start", metavar="COMMAND",
                        help="run COMMAND in the sandbox instead of a shell, for a "
                             "program that something else controls, for example "
                             "'t3 serve --port 3773' with --expose 3773. The "
                             "sandbox ends when COMMAND ends")
    parser.add_argument("--agents", action="store_true",
                        help="make your ~/.agents folder visible, read-only, as "
                             "~/.agents inside the sandbox")
    parser.add_argument("--path", action="append", default=[], metavar="DIR",
                        help="add DIR, a path inside the sandbox, to PATH. "
                             "Can be repeated")
    parser.add_argument("--expose", action="append", default=[], type=port_number,
                        metavar="PORT",
                        help="make a server listening on PORT inside the sandbox "
                             "reachable from this machine, on 127.0.0.1. "
                             "Can be repeated")
    parser.add_argument("--expose-raw", action="append", default=[], type=port_number,
                        metavar="PORT",
                        help="like --expose, but not recorded, and not limited to "
                             "HTTP. For other protocols. Can be repeated")
    parser.add_argument("--gui", action="store_true",
                        help="show the windows of programs run in the sandbox "
                             "(such as google-chrome) on your desktop, using Xpra")
    return parser.parse_args(argv)


def check_requirements(args):
    mitm = "mitmweb" if args.ui == "web" else "mitmdump"
    for program in ("bwrap", mitm):
        if not shutil.which(program):
            raise SandboxError(f"'{program}' not found in PATH")
    if not (HOST_OPENCODE.is_file() and os.access(HOST_OPENCODE, os.X_OK)):
        raise SandboxError(f"opencode not found or not executable: {HOST_OPENCODE}")
    if not os.environ.get("XDG_RUNTIME_DIR"):
        raise SandboxError("XDG_RUNTIME_DIR is not set")
    if args.network and args.allow:
        raise SandboxError("--allow cannot be used with --network: direct traffic "
                           "cannot be filtered by URL")
    if args.network:
        check_capture_requirements()
    if args.gui:
        check_gui_requirements()
    ports = [*args.expose, *args.expose_raw]
    if len(set(ports)) != len(ports):
        raise SandboxError("--expose: a port was given twice")
    if args.bluetooth and not Path(BLUETOOTH_SOCKET).is_socket():
        raise SandboxError(f"system D-Bus socket not found at {BLUETOOTH_SOCKET}")

    if port_open(args.port):
        raise SandboxError(f"port {args.port} is already in use "
                           "(old proxy still running? try --port)")
    if args.ui == "web":
        if args.web_port == args.port:
            raise SandboxError("--port and --web-port must differ")
        if port_open(args.web_port):
            raise SandboxError(f"port {args.web_port} is already in use "
                               "(try --web-port)")


def resolve_extra_config(args):
    """Return the --config file as an absolute path, or None."""
    if not args.config:
        return None
    config = Path(args.config).resolve()
    if not config.is_file():
        raise SandboxError(f"config file '{config}' not found")
    return config


def resolve_allow_file(args, project, data):
    """Return (the --allow file, its rules), or (None, None)."""
    if not args.allow:
        return None, None
    path = Path(args.allow).resolve()
    for writable in (project, data.home.resolve()):
        if path == writable or writable in path.parents:
            raise SandboxError(f"the allow list '{path}' is inside '{writable}', "
                               "where the sandbox could change it")
    try:
        rules = load_rules(path)
    except (OSError, ValueError) as error:
        raise SandboxError(f"cannot read allow list {path}: {error}") from error
    return path, rules


def warn_about_blocked_providers(rules, reverse):
    if not rules:
        warn("the allow list is empty: everything will be blocked")
    for origin in reverse:
        parts = split_url(origin)
        port = parts.port or (443 if parts.scheme == "https" else 80)
        if not server_allowed(rules, parts.hostname, port):
            warn(f"provider server {origin} is not in the allow list "
                 "and will be blocked")


def print_summary(proxy, data, capture, exposed=None, gui_socket=None, raw=()):
    print(f"\nProxy:  {proxy.program} on 127.0.0.1:{proxy.port}")
    if proxy.web:
        print(f"Web UI: {proxy.web_url()}")
    print(f"Data:   {data.root}")
    print(f"Log:    {proxy.log_file}\nFlows:  {proxy.flow_file}")
    if capture:
        print(f"Pcap:   {capture.pcap_file}")
    if proxy.allow_file:
        print(f"Allow:  only the URLs in {proxy.allow_file}")
    for port, host_port in (exposed or {}).items():
        kind = "not recorded" if port in raw else "recorded"
        print(f"Expose: http://127.0.0.1:{host_port} -> port {port} in the sandbox "
              f"({kind}, open to every user of this machine)")
    if gui_socket:
        print("GUI:    windows appear on your desktop. Reconnect with: "
              f"xpra attach socket:{gui_socket}")
    print(flush=True)


def run(args):
    check_requirements(args)
    project = resolve_project(args.project)
    extra_config = resolve_extra_config(args)
    data = DataDir(project)
    data.create()
    allow_file, rules = resolve_allow_file(args, project, data)
    mounts = parse_mounts(args.ro_mount, data.root, Path.home(),
                          os.environ["XDG_RUNTIME_DIR"])
    if args.agents:
        agents = Path.home() / ".agents"
        if not agents.is_dir():
            raise SandboxError(f"--agents: '{agents}' is not a folder")
        # Shadows a .agents folder in the sandbox home while it runs
        mounts += parse_mounts([f"{agents}:/home/sandbox/.agents"], data.root,
                               Path.home(), os.environ["XDG_RUNTIME_DIR"])
    extra_path = [parse_path(directory) for directory in args.path]
    if args.gui:
        # The browser's own folder, if it is outside /usr
        mounts += parse_mounts(
            browser_folders([destination for _, destination in mounts]),
            data.root, Path.home(), os.environ["XDG_RUNTIME_DIR"])

    with data.lock():
        # 1. Copy the opencode config into the sandbox home and edit its URLs
        reverse = sync_config(data, Path.home(), project, extra_config,
                              {args.port, args.web_port})
        if allow_file:
            warn_about_blocked_providers(rules, reverse)
            if args.bluetooth:
                warn("--bluetooth reaches system services that the allow list "
                     "does not cover")

        user_umask = os.umask(0o077)  # keeps logs, flows and sockets private
        log_file, flow_file, pcap_file = data.new_run_files()

        # Exposed ports. The recorded ones go through mitmproxy, to an
        # internal port of the bridge. The raw ones go straight to the bridge
        taken = {args.port, args.web_port, *reverse.values()}
        exposed, inbound = {}, {}
        for port in [*args.expose, *args.expose_raw]:
            host_port = find_free_port(port, taken)
            taken.add(host_port)
            exposed[port] = host_port
            if port in args.expose:
                inbound[host_port] = unused_port()
        proxy = Proxy(args.ui == "web", args.port, args.web_port, reverse,
                      data.mitmproxy, log_file, flow_file, allow_file, inbound)

        # 2. Start mitmproxy, and the bridge if the network is isolated
        with tempfile.TemporaryDirectory(
                prefix="oc-sandbox.", dir=os.environ["XDG_RUNTIME_DIR"]) as run_dir:
            with proxy.running():
                socket_dir = Path(run_dir) / "sockets"
                socket_dir.mkdir()
                out_dir = gui_socket = bin_dir = None
                forwards = []
                if args.expose or args.expose_raw or args.gui:
                    # The one place the sandbox can write to, for its sockets
                    out_dir = Path(run_dir) / "out"
                    out_dir.mkdir()
                for port, host_port in exposed.items():
                    listen = inbound.get(host_port, host_port)
                    forwards.append((("tcp", listen), f"expose-{port}"))
                if args.gui:
                    # You connect through a socket only you can reach
                    gui_socket = Path(run_dir) / "gui" / f"{SOCKET_NAME}.sock"
                    gui_socket.parent.mkdir()
                    forwards.append((("unix", str(gui_socket)), SOCKET_NAME))
                    bin_dir = Path(run_dir) / "bin"
                    write_wrappers(bin_dir)
                start_host_bridge(socket_dir, proxy.ports, forwards, out_dir)
                capture = None
                if args.network:
                    capture = Capture(pcap_file, write_resolv_conf(Path(run_dir)))

                command = bwrap_command(SandboxSettings(
                    project=project,
                    home=data.home,
                    ca_cert=proxy.ca_cert,
                    proxy_port=args.port,
                    ports=proxy.ports,
                    socket_dir=socket_dir,
                    capture=capture,
                    bluetooth=args.bluetooth,
                    mounts=mounts,
                    extra_path=extra_path,
                    exposed=[*args.expose, *args.expose_raw],
                    out_dir=out_dir,
                    gui_command=server_command() if args.gui else None,
                    start_command=args.start,
                    bin_dir=bin_dir,
                ))
                print_summary(proxy, data, capture, exposed, gui_socket, args.expose_raw)
                attach = None
                if args.gui:
                    attach = Attach(
                        str(gui_socket), str(out_dir / READY_FILE),
                        log_file.with_name(
                            log_file.name.replace("proxy-", "xpra-client-")))

                # 3. Launch the sandbox and wait for it
                os.umask(user_umask)
                if attach:
                    attach.start()
                # The sandbox puts your terminal in raw mode while it runs. It
                # puts it back, but not if it is killed
                saved_terminal = (termios.tcgetattr(0) if os.isatty(0) else None)
                try:
                    code = subprocess.run(command).returncode
                finally:
                    if saved_terminal:
                        termios.tcsetattr(0, termios.TCSANOW, saved_terminal)
                    if attach:
                        attach.close()
                return code if code >= 0 else 128 - code


def _terminate(signum, _frame):
    raise SystemExit(128 + signum)


def main(argv=None):
    args = parse_args(argv)
    # Turn termination signals into exceptions so that cleanup runs
    signal.signal(signal.SIGTERM, _terminate)
    signal.signal(signal.SIGHUP, _terminate)
    try:
        return run(args)
    except (SandboxError, RuntimeError, OSError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
