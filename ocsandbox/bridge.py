"""TCP <-> unix socket bridge, used when the sandbox network is isolated:

    sandbox TCP port -> unix socket -> host TCP port (mitmproxy)

It also goes the other way, for --expose and --gui:

    host TCP port or unix socket -> unix socket -> sandbox TCP port or Xpra

This file is used on both sides. The host imports start_host_bridge().
Inside the sandbox it is mounted alone and run as a script, so it must only
import the standard library.
"""

import asyncio
import fcntl
import json
import os
import pty
import select
import signal
import socket
import struct
import sys
import termios
import threading
import time
import tty

# The one folder the sandbox may write to. It holds sockets made inside the sandbox.
SANDBOX_OUT = "/run/oc-out"
GUI_DISPLAY = ":100"
GUI_COMMAND_VARIABLE = "OC_GUI_COMMAND"
START_COMMAND_VARIABLE = "OC_START_COMMAND"  # --start: runs instead of the shell


async def pipe(reader, writer):
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
        if writer.can_write_eof():
            writer.write_eof()
    except OSError:
        writer.close()


def forward_to(connect):
    """Build a connection handler that forwards to whatever connect() opens."""
    async def handle(reader, writer):
        try:
            up_reader, up_writer = await connect()
        except OSError:
            writer.close()
            return
        try:
            await asyncio.gather(pipe(reader, up_writer), pipe(up_reader, writer))
        finally:
            writer.close()
            up_writer.close()
    return handle


def out_socket(name):
    """Path of a socket in the writable folder, as seen from inside the sandbox."""
    return f"{SANDBOX_OUT}/{name}.sock"


# --- Host side -------------------------------------------------------------

def forward_into_sandbox(out_dir, name):
    """Connection handler that forwards to a socket the sandbox created.

    The sandbox can replace that socket with a link to any socket you can
    reach, such as your desktop session bus. A server reports the name it
    was bound to, and only the real one is trusted: nothing is sent to
    anything else.
    """
    path = os.path.join(out_dir, name + ".sock")

    async def connect():
        reader, writer = await asyncio.open_unix_connection(path)
        if writer.get_extra_info("peername") != out_socket(name):
            writer.close()
            raise OSError(f"{path} is not the sandbox's socket")
        return reader, writer

    return forward_to(connect)


def start_host_bridge(socket_dir, ports, forwards=(), out_dir=None):
    """Listen on one unix socket per port, in a background thread.

    forwards is a list of (listen, name) for connections into the sandbox.
    listen is ("tcp", port) or ("unix", path), and name is the sandbox's
    socket, made by sandbox_main, inside out_dir.

    Raises RuntimeError if the sockets cannot be created.
    """
    ready = threading.Event()
    errors = []

    async def serve():
        servers = []
        for port in ports:
            path = os.path.join(socket_dir, f"{port}.sock")
            handler = forward_to(
                lambda port=port: asyncio.open_connection("127.0.0.1", port))
            servers.append(await asyncio.start_unix_server(handler, path))
            os.chmod(path, 0o600)
        for (kind, where), name in forwards:
            handler = forward_into_sandbox(out_dir, name)
            if kind == "tcp":
                servers.append(
                    await asyncio.start_server(handler, "127.0.0.1", where))
            else:
                servers.append(await asyncio.start_unix_server(handler, where))
                os.chmod(where, 0o600)
        ready.set()
        await asyncio.gather(*(s.serve_forever() for s in servers))

    def run():
        try:
            asyncio.run(serve())
        except Exception as error:
            errors.append(error)
            ready.set()

    threading.Thread(target=run, daemon=True).start()
    if not ready.wait(5) or errors:
        reason = errors[0] if errors else "timed out"
        raise RuntimeError(f"cannot create the proxy sockets: {reason}")


# --- Sandbox side ----------------------------------------------------------

def serve_sandbox_side(socket_dir, listeners, exposed=()):
    """Forward each listening TCP socket to its unix socket. Never returns.

    Each exposed port is also made reachable from the host, through a unix
    socket in the writable folder.
    """
    async def serve():
        servers = []
        for port in exposed:
            path = out_socket(f"expose-{port}")
            handler = forward_to(
                lambda port=port: asyncio.open_connection("127.0.0.1", port))
            servers.append(await asyncio.start_unix_server(handler, path))
            os.chmod(path, 0o600)
        for port, listener in listeners:
            path = os.path.join(socket_dir, f"{port}.sock")
            handler = forward_to(
                lambda path=path: asyncio.open_unix_connection(path))
            servers.append(await asyncio.start_server(handler, sock=listener))
        await asyncio.gather(*(s.serve_forever() for s in servers))

    asyncio.run(serve())


MESA_EGL = "/usr/share/glvnd/egl_vendor.d/50_mesa.json"


def without_glx(command):
    """The same Xpra command, with Xvfb started without its GLX extension."""
    return [argument + " -extension GLX" if argument.startswith("--xvfb=")
            else argument for argument in command]


def start_gui(command):
    """Start the Xpra server and wait for its display and socket.

    Xvfb loads the host's OpenGL libraries, and the NVIDIA ones crash when
    there is no GPU device in the sandbox. So the first try uses only Mesa
    and the second one has no GLX in Xvfb at all.

    Returns the display name, or None if it did not start.
    """
    log_path = os.path.join(os.environ["HOME"], ".xpra-server.log")
    open(log_path, "w").close()  # both tries write to it, and it starts empty
    for attempt in (command, without_glx(command)):
        if run_gui_server(attempt, log_path):
            return GUI_DISPLAY
    print(f"oc-sandbox: the display did not start, see {log_path}", file=sys.stderr)
    return None


def run_gui_server(command, log_path):
    """Start the server once. Is the display ready?"""
    pid = os.fork()
    if pid == 0:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        # The distribution's defaults start a session program, which fails
        # here and shows an error window
        os.environ["XPRA_SYSTEM_CONF_DIRS"] = "/nonexistent"
        if os.path.exists(MESA_EGL):
            os.environ["__EGL_VENDOR_LIBRARY_FILENAMES"] = MESA_EGL
        try:
            # Appended, so that the log of the first try is kept
            log = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            devnull = os.open(os.devnull, os.O_RDONLY)
            os.dup2(devnull, 0)
            os.dup2(log, 1)
            os.dup2(log, 2)
            os.execvp(command[0], command)
        finally:
            os._exit(127)

    display_socket = f"/tmp/.X11-unix/X{GUI_DISPLAY.lstrip(':')}"
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if os.waitpid(pid, os.WNOHANG)[0]:
            break
        if os.path.exists(display_socket) and os.path.exists(out_socket("xpra")):
            time.sleep(1)  # the socket is made before the server is ready
            # Tells the host it can attach
            open(os.path.join(SANDBOX_OUT, "gui-ready"), "w").close()
            return True
        time.sleep(0.2)
    return False


def write_all(fd, data):
    while data:
        data = data[os.write(fd, data):]


def copy_terminal_size(source, target):
    """Give target the window size of source. Returns the size."""
    size = fcntl.ioctl(source, termios.TIOCGWINSZ, struct.pack("HHHH", 0, 0, 0, 0))
    fcntl.ioctl(target, termios.TIOCSWINSZ, size)
    return size


def relay(master, shell_pid):
    """Copy between your terminal (stdin and stdout) and the shell's terminal.

    Ends when the shell has exited. Returns its exit status.
    """
    reading = True
    size = None
    status = None
    while True:
        if status is None:
            done, exit_status = os.waitpid(shell_pid, os.WNOHANG)
            if done:
                status = exit_status
        watched = [master, *([0] if reading else [])]
        ready = select.select(watched, [], [], 0.0 if status is not None else 0.3)[0]
        # The kernel tells a program when its terminal is resized, but not
        # this one: it is in another session. So look every so often.
        new_size = fcntl.ioctl(1, termios.TIOCGWINSZ, b"\0" * 8)
        if new_size != size:
            size = new_size
            fcntl.ioctl(master, termios.TIOCSWINSZ, size)
        try:
            if master in ready:
                data = os.read(master, 65536)
                if data:
                    write_all(1, data)
                    continue
            if 0 in ready:
                data = os.read(0, 65536)
                if data:
                    write_all(master, data)
                else:
                    reading = False  # your terminal closed
        except OSError:
            time.sleep(0.05)  # the shell closed its terminal
        if status is not None:
            return status


def run_shell():
    """Run bash on a terminal of its own, and wait for it.

    The sandbox has no controlling terminal (bwrap --new-session), so that
    nothing inside can type into yours with TIOCSTI. But then /dev/tty does
    not exist, and installers, ssh and sudo ask their questions there. So
    bash gets a new terminal, and this process copies between it and yours.
    """
    if not (os.isatty(0) and os.isatty(1)):
        os.execv("/bin/bash", ["/bin/bash"])
    master, slave = pty.openpty()
    copy_terminal_size(1, slave)
    pid = os.fork()
    if pid == 0:
        os.close(master)
        os.setsid()
        fcntl.ioctl(slave, termios.TIOCSCTTY, 0)
        for fd in (0, 1, 2):
            os.dup2(slave, fd)
        if slave > 2:
            os.close(slave)
        os.execv("/bin/bash", ["/bin/bash"])
    os.close(slave)
    saved = termios.tcgetattr(0)
    tty.setraw(0)
    try:
        status = relay(master, pid)
    finally:
        termios.tcsetattr(0, termios.TCSAFLUSH, saved)
    # Ends this process, which is the sandbox's first, and so the sandbox
    os._exit(os.WEXITSTATUS(status) if os.WIFEXITED(status)
             else 128 + os.WTERMSIG(status))


def run_command(command):
    """Run a command with bash, without a terminal, and end with its status.

    Used by --start, for a program that runs unattended, such as a server
    that something else on the host controls. Its input is empty. Its output
    goes to the launcher's output. The sandbox ends when the command ends.
    """
    pid = os.fork()
    if pid == 0:
        devnull = os.open(os.devnull, os.O_RDONLY)
        os.dup2(devnull, 0)
        os.execv("/bin/bash", ["/bin/bash", "-c", command])
    # Pass a stop request on, so that the program can shut down cleanly
    for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(number, lambda n, _frame: os.kill(pid, n))
    while True:
        try:
            _, status = os.waitpid(pid, 0)
            break
        except InterruptedError:
            continue
    os._exit(os.WEXITSTATUS(status) if os.WIFEXITED(status)
             else 128 + os.WTERMSIG(status))


def sandbox_main(socket_dir, ports, exposed=()):
    """Start the bridge in a child process, then run a bash shell."""
    # Listen before forking, so the ports are ready when the shell starts
    listeners = []
    for port in ports:
        listener = socket.socket()
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", port))
        listener.listen(128)
        listeners.append((port, listener))

    if os.fork() == 0:
        # Child: forward connections, without ever writing over the terminal
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        devnull = os.open(os.devnull, os.O_RDWR)
        for fd in (0, 1, 2):
            os.dup2(devnull, fd)
        try:
            serve_sandbox_side(socket_dir, listeners, exposed)
        finally:
            os._exit(1)

    for _, listener in listeners:
        listener.close()
    gui_command = os.environ.pop(GUI_COMMAND_VARIABLE, None)
    if gui_command:
        display = start_gui(json.loads(gui_command))
        if display:
            os.environ["DISPLAY"] = display
    # Python ignores these signals and the shell would inherit that
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    signal.signal(signal.SIGXFSZ, signal.SIG_DFL)
    os.environ.pop("LC_CTYPE", None)  # added by Python's C locale coercion
    start_command = os.environ.pop(START_COMMAND_VARIABLE, None)
    if start_command:
        run_command(start_command)
    run_shell()


if __name__ == "__main__":
    # Usage: bridge.py SOCKET_DIR PORT... [--expose PORT...]
    # With OC_GUI_COMMAND set, it is the command that starts the Xpra server
    arguments = sys.argv[2:]
    split = arguments.index("--expose") if "--expose" in arguments else len(arguments)
    sandbox_main(sys.argv[1], [int(p) for p in arguments[:split]],
                 [int(p) for p in arguments[split + 1:]])
