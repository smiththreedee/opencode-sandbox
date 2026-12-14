"""Start, watch and stop mitmproxy on the host."""

import http.client
import os
import secrets
import signal
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

from .allowlist import BLOCKED_HEADER, ENV_VARIABLE, INBOUND_VARIABLE
from .errors import SandboxError
from .net import port_open
from .token_addon import ENV_VARIABLE as TOKEN_VARIABLE

STREAM_ADDON = Path(__file__).resolve().with_name("stream_addon.py")
ALLOW_ADDON = Path(__file__).resolve().with_name("allowlist.py")
TOKEN_ADDON = Path(__file__).resolve().with_name("token_addon.py")
INBOUND_ADDON = Path(__file__).resolve().with_name("inbound_addon.py")


class Proxy:
    def __init__(self, web, port, web_port, reverse, confdir, log_file, flow_file,
                 allow_file=None, inbound=None):
        """reverse is {upstream origin: local port}.

        inbound is {port you connect to: internal port of the bridge}, for
        --expose. Those connections are recorded like everything else.
        """
        self.inbound = inbound or {}
        self.allow_file = allow_file
        self.confdir = confdir
        self.web = web
        self.port = port
        self.web_port = web_port
        self.web_token = secrets.token_hex(16)  # new for every run
        self.reverse = reverse
        self.log_file = log_file
        self.flow_file = flow_file
        self.program = "mitmweb" if web else "mitmdump"

    @property
    def ports(self):
        """The ports the sandbox needs to reach."""
        return [self.port, *self.reverse.values()]

    @property
    def ca_cert(self):
        """The public CA certificate, created by mitmproxy on first run."""
        return self.confdir / "mitmproxy-ca-cert.pem"

    def command(self):
        command = [self.program, "--mode", f"regular@127.0.0.1:{self.port}"]
        for origin, port in self.reverse.items():
            command += ["--mode", f"reverse:{origin}@127.0.0.1:{port}"]
        for port, internal in self.inbound.items():
            command += ["--mode",
                        f"reverse:http://127.0.0.1:{internal}@127.0.0.1:{port}"]
        if self.inbound:
            command += ["-s", str(INBOUND_ADDON)]
        command += [
            "--set", f"confdir={self.confdir}",
            "-s", str(STREAM_ADDON),
            "-w", str(self.flow_file),
            "--set", "store_streamed_bodies=true",
            "--set", "connection_strategy=lazy",
        ]
        if self.allow_file:
            # rawtcp off: only HTTP gets through, because only HTTP can be checked
            command += ["-s", str(ALLOW_ADDON), "--set", "rawtcp=false"]
        if self.web:
            command += [
                "-s", str(TOKEN_ADDON),
                "--set", "web_host=127.0.0.1",
                "--set", f"web_port={self.web_port}",
                "--set", "web_open_browser=false",
            ]
        return command

    @contextmanager
    def running(self):
        """Run mitmproxy for the duration of a `with` block."""
        with open(self.log_file, "wb") as log:
            # New session: Ctrl-C must not stop the proxy under a running sandbox
            process = subprocess.Popen(
                self.command(), stdin=subprocess.DEVNULL, stdout=log,
                stderr=subprocess.STDOUT, start_new_session=True,
                env=self._environment())
        try:
            self._wait_until_ready(process)
            yield self
        finally:
            # A second signal must not interrupt the cleanup
            for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
                signal.signal(signum, signal.SIG_IGN)
            _stop(process)

    def _environment(self):
        env = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONDONTWRITEBYTECODE": "1"}
        env.pop(ENV_VARIABLE, None)
        if self.allow_file:
            env[ENV_VARIABLE] = str(self.allow_file)
        env.pop(INBOUND_VARIABLE, None)
        if self.inbound:
            env[INBOUND_VARIABLE] = ",".join(map(str, self.inbound))
        env.pop(TOKEN_VARIABLE, None)
        if self.web:
            env[TOKEN_VARIABLE] = self.web_token
        return env

    def web_url(self):
        return f"http://127.0.0.1:{self.web_port}/?token={self.web_token}"

    def _blocks_unlisted(self):
        """mitmproxy keeps running if an addon fails to load, so check it works."""
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            connection.request("GET", "http://allow-list-check.invalid/")
            response = connection.getresponse()
            return (response.status == 403
                    and response.getheader(BLOCKED_HEADER) == "1")
        except (OSError, http.client.HTTPException):
            return False
        finally:
            connection.close()

    def _log_text(self):
        try:
            return self.log_file.read_text(errors="replace")
        except OSError:
            return ""

    def _wait_until_ready(self, process, timeout=15):
        def fail(reason):
            tail = "\n".join(self._log_text().splitlines()[-20:])
            raise SandboxError(f"{reason}. Log ({self.log_file}):\n{tail}")

        deadline = time.monotonic() + timeout
        for port in [*self.ports, *self.inbound,
                     *([self.web_port] if self.web else [])]:
            while not port_open(port):
                if process.poll() is not None:
                    fail("mitmproxy exited")
                if time.monotonic() > deadline:
                    fail(f"timed out waiting for port {port}")
                time.sleep(0.1)
        time.sleep(0.2)
        if process.poll() is not None:
            fail("mitmproxy exited")
        if not self.ca_cert.is_file():
            fail(f"CA certificate not found at {self.ca_cert}")
        if self.allow_file and not self._blocks_unlisted():
            fail("the allow list is not being enforced")


def _stop(process):
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
