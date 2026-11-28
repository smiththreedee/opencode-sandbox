"""Start, watch and stop mitmproxy on the host."""

import os
import re
import signal
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

from .errors import SandboxError
from .net import port_open

STREAM_ADDON = Path(__file__).resolve().with_name("stream_addon.py")


class Proxy:
    def __init__(self, web, port, web_port, reverse, confdir, log_file, flow_file):
        """reverse is {upstream origin: local port}."""
        self.confdir = confdir
        self.web = web
        self.port = port
        self.web_port = web_port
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
        command += [
            "--set", f"confdir={self.confdir}",
            "-s", str(STREAM_ADDON),
            "-w", str(self.flow_file),
            "--set", "store_streamed_bodies=true",
            "--set", "connection_strategy=lazy",
        ]
        if self.web:
            command += [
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
                env={**os.environ, "PYTHONUNBUFFERED": "1",
                     "PYTHONDONTWRITEBYTECODE": "1"})
        try:
            self._wait_until_ready(process)
            yield self
        finally:
            # A second signal must not interrupt the cleanup
            for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
                signal.signal(signum, signal.SIG_IGN)
            _stop(process)

    def web_url(self):
        # Newer mitmweb versions log a URL that includes the access token
        match = re.search(rf"https?://\S*:{self.web_port}/\S*", self._log_text())
        return match.group() if match else f"http://127.0.0.1:{self.web_port}/"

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
        for port in self.ports + ([self.web_port] if self.web else []):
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


def _stop(process):
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
