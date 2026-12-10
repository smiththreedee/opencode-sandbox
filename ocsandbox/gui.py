"""--gui: the sandbox runs an Xpra server, and its windows appear on your desktop.

    app in the sandbox -> Xpra server (own X display, in the sandbox)
        -> unix socket in the writable folder -> bridge on the host
        -> a socket only you can reach -> `xpra attach` on your desktop

Xpra is used instead of sharing your X session, because with X any program
can read your keyboard and screen. The sandbox only has its own display.
"""

import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

from .bridge import GUI_DISPLAY, out_socket
from .errors import SandboxError
from .mounts import STANDARD_MOUNTS, inside

SOCKET_NAME = "xpra"
READY_FILE = "gui-ready"
WRAPPER = Path(__file__).resolve().with_name("chrome_wrapper.sh")
WRAPPER_NAMES = ("google-chrome", "google-chrome-stable", "chromium",
                 "chromium-browser")

# Options that cut the sandbox off from your desktop. Ones this version of
# Xpra does not know are left out (see supported()).
SERVER_OPTIONS = [
    ("--daemon", "no"),
    ("--bind", out_socket(SOCKET_NAME)),
    ("--clipboard", "no"),
    ("--file-transfer", "no"),
    ("--printing", "no"),
    ("--open-files", "no"),
    ("--open-url", "no"),
    ("--notifications", "no"),
    ("--pulseaudio", "no"),
    ("--speaker", "off"),
    ("--microphone", "off"),
    ("--webcam", "no"),
    ("--mdns", "no"),
    ("--dbus-launch", ""),
    ("--systemd-run", "no"),
    ("--html", "off"),
    ("--xvfb", "Xvfb +extension Composite -screen 0 1920x1080x24+32 "
               "-nolisten tcp -noreset"),
]
CLIENT_OPTIONS = [
    ("--clipboard", "no"),
    ("--file-transfer", "no"),
    ("--printing", "no"),
    ("--open-files", "no"),
    ("--open-url", "no"),
    ("--notifications", "no"),
    ("--speaker", "off"),
    ("--microphone", "off"),
    ("--webcam", "no"),
    ("--mdns", "no"),
]


def check_gui_requirements():
    for program in ("xpra", "Xvfb"):
        if not shutil.which(program):
            raise SandboxError(f"--gui needs '{program}' (the xpra package, "
                               "and xvfb)")
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        raise SandboxError("--gui needs a graphical session "
                           "(DISPLAY or WAYLAND_DISPLAY is not set)")


def supported(help_text, flag):
    return re.search(rf"(?<![\w-]){re.escape(flag)}(?![\w-])", help_text) is not None


def _help(*arguments):
    result = subprocess.run(["xpra", *arguments, "--help"], capture_output=True,
                            text=True, timeout=60, stdin=subprocess.DEVNULL)
    return result.stdout + result.stderr


def _options(options, help_text):
    return [f"{flag}={value}" for flag, value in options
            if supported(help_text, flag)]


def server_command():
    """The command that starts the Xpra server inside the sandbox."""
    help_text = _help("start")
    if not supported(help_text, "--bind"):
        raise SandboxError("this version of xpra cannot start a server "
                           "(is the X11 part of xpra installed?)")
    return ["xpra", "start", GUI_DISPLAY, *_options(SERVER_OPTIONS, help_text)]


def client_command(socket_path):
    help_text = _help("attach")
    return ["xpra", "attach", f"socket:{socket_path}",
            *_options(CLIENT_OPTIONS, help_text)]


def browser_folders(already_mounted):
    """Folders holding the real browser, when it is not under /usr.

    The Google Chrome package installs to /opt/google/chrome, and
    /usr/bin/google-chrome only links there. Without that folder the link
    would lead nowhere inside the sandbox.
    """
    folders = []
    for name in WRAPPER_NAMES:
        found = shutil.which(name)
        if not found:
            continue
        folder = os.path.dirname(os.path.realpath(found))
        covered = [*STANDARD_MOUNTS, *already_mounted, *folders]
        if not any(inside(folder, mounted) for mounted in covered):
            folders.append(folder)
    return folders


def write_wrappers(directory):
    """Make google-chrome and chromium in directory run the wrapper."""
    directory.mkdir(mode=0o755, exist_ok=True)
    for name in WRAPPER_NAMES:
        target = directory / name
        shutil.copyfile(WRAPPER, target)
        target.chmod(0o755)


class Attach:
    """Runs `xpra attach` on the host once the sandbox's display is ready."""

    def __init__(self, socket_path, ready_file, log_file, timeout=60):
        self.socket_path = socket_path
        self.ready_file = ready_file
        self.log_file = log_file
        self.timeout = timeout
        self.process = None
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self.thread.start()

    def _run(self):
        deadline = time.monotonic() + self.timeout
        while not os.path.exists(self.ready_file):
            if self.stop.wait(0.2) or time.monotonic() > deadline:
                return
        if self.stop.is_set():
            return
        with open(self.log_file, "wb") as log:
            self.process = subprocess.Popen(
                client_command(self.socket_path), stdin=subprocess.DEVNULL,
                stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
            self.process.wait()

    def close(self):
        self.stop.set()
        process = self.process
        if process and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
