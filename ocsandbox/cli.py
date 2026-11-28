"""Command line handling and the overall startup sequence."""

import argparse
import os
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

from .bridge import start_host_bridge
from .configsync import sync_config
from .datadir import DataDir, resolve_project
from .errors import SandboxError
from .net import port_open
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
                        help="use the host network (programs may ignore the proxy "
                             "environment variables)")
    parser.add_argument("--port", type=port_number, default=8085,
                        help="forward proxy port (default: %(default)s)")
    parser.add_argument("--web-port", type=port_number, default=8081,
                        help="mitmweb UI port (default: %(default)s)")
    parser.add_argument("--config", metavar="FILE",
                        help="extra opencode config, merged into the sandbox config")
    parser.add_argument("--bluetooth", action="store_true",
                        help="expose the system D-Bus so BlueZ works")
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


def print_summary(proxy, data):
    print(f"\nProxy:  {proxy.program} on 127.0.0.1:{proxy.port}")
    if proxy.web:
        print(f"Web UI: {proxy.web_url()}")
    print(f"Data:   {data.root}")
    print(f"Log:    {proxy.log_file}\nFlows:  {proxy.flow_file}\n", flush=True)


def run(args):
    check_requirements(args)
    project = resolve_project(args.project)
    extra_config = resolve_extra_config(args)
    data = DataDir(project)
    data.create()

    with data.lock():
        # 1. Copy the opencode config into the sandbox home and edit its URLs
        reverse = sync_config(data, Path.home(), project, extra_config,
                              {args.port, args.web_port})

        user_umask = os.umask(0o077)  # keeps logs, flows and sockets private
        log_file, flow_file = data.new_log_files()
        proxy = Proxy(args.ui == "web", args.port, args.web_port, reverse,
                      data.mitmproxy, log_file, flow_file)

        # 2. Start mitmproxy, and the bridge if the network is isolated
        with tempfile.TemporaryDirectory(
                prefix="oc-sandbox.", dir=os.environ["XDG_RUNTIME_DIR"]) as run_dir:
            with proxy.running():
                socket_dir = None
                if not args.network:
                    socket_dir = Path(run_dir)
                    start_host_bridge(socket_dir, proxy.ports)

                command = bwrap_command(SandboxSettings(
                    project=project,
                    home=data.home,
                    ca_cert=proxy.ca_cert,
                    proxy_port=args.port,
                    ports=proxy.ports,
                    socket_dir=socket_dir,
                    bluetooth=args.bluetooth,
                ))
                print_summary(proxy, data)

                # 3. Launch the sandbox and wait for it
                os.umask(user_umask)
                code = subprocess.run(command).returncode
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
