"""Where everything persistent is stored: a folder next to the project.

    environment_data/
    ├── my_project/          the project
    └── sandbox_data/
        ├── home/            home directory inside the sandbox
        ├── flows/           captured traffic
        ├── logs/            mitmproxy and pasta output
    ├── captures/        packet captures (--network only)
    ├── config-state.json  real URLs behind the proxy URLs in the sandbox config
    ├── config-backup/   sandbox config files that were about to be overwritten
        └── mitmproxy/       certificates, including the CA private key

Only home/ is mounted into the sandbox, plus (read-only) the public CA
certificate.
"""

import fcntl
import os
import time
from contextlib import contextmanager
from pathlib import Path

from .errors import SandboxError

DATA_DIR_NAME = "sandbox_data"


class DataDir:
    def __init__(self, project):
        """project must be an absolute, resolved path."""
        # The sandbox can read its project, so no data folder may be inside it
        if DATA_DIR_NAME in project.parts:
            raise SandboxError(f"'{project}' is inside a {DATA_DIR_NAME} folder")
        for pattern in (DATA_DIR_NAME, f"*/{DATA_DIR_NAME}"):
            found = next(project.glob(pattern), None)
            if found:
                raise SandboxError(
                    f"'{project}' contains '{found}', which the sandbox must not "
                    "see. Pass the project folder itself, not a folder above it")

        self.root = project.parent / DATA_DIR_NAME
        self.home = self.root / "home"
        self.flows = self.root / "flows"
        self.logs = self.root / "logs"
        self.captures = self.root / "captures"
        self.mitmproxy = self.root / "mitmproxy"
        self.config_state = self.root / "config-state.json"
        self.config_backups = self.root / "config-backup"

    def create(self):
        """Create any missing folders."""
        self.root.mkdir(mode=0o700, exist_ok=True)
        for directory in (self.home, self.flows, self.logs, self.captures,
                          self.mitmproxy):
            directory.mkdir(mode=0o700, exist_ok=True)
        # Keep secrets out of git if a folder above is a repository
        gitignore = self.root / ".gitignore"
        if not gitignore.exists():
            gitignore.write_text("*\n")

    @contextmanager
    def lock(self):
        """Allow one sandbox at a time, as they would share the config files."""
        with open(self.root / ".lock", "w") as file:
            try:
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise SandboxError(
                    f"another sandbox is already running with {self.root}") from error
            yield

    def new_run_files(self):
        """Return (proxy log, flows, pcap, pasta log) paths for this run."""
        stamp = f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
        return (self.logs / f"proxy-{stamp}.log",
                self.flows / f"flows-{stamp}.mitm",
                self.captures / f"capture-{stamp}.pcap",
                self.logs / f"pasta-{stamp}.log")


def resolve_project(text):
    project = Path(text).resolve()
    if not project.is_dir():
        raise SandboxError(f"project directory '{project}' not found")
    return project
