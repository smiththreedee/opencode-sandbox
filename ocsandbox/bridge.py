"""TCP <-> unix socket bridge, used when the sandbox network is isolated:

    sandbox TCP port -> unix socket -> host TCP port (mitmproxy)

This file is used on both sides. The host imports start_host_bridge().
Inside the sandbox it is mounted alone and run as a script, so it must only
import the standard library.
"""

import asyncio
import os
import signal
import socket
import sys
import threading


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


# --- Host side -------------------------------------------------------------

def start_host_bridge(socket_dir, ports):
    """Listen on one unix socket per port, in a background thread.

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

def serve_sandbox_side(socket_dir, listeners):
    """Forward each listening TCP socket to its unix socket. Never returns."""
    async def serve():
        servers = []
        for port, listener in listeners:
            path = os.path.join(socket_dir, f"{port}.sock")
            handler = forward_to(
                lambda path=path: asyncio.open_unix_connection(path))
            servers.append(await asyncio.start_server(handler, sock=listener))
        await asyncio.gather(*(s.serve_forever() for s in servers))

    asyncio.run(serve())


def sandbox_main(socket_dir, ports):
    """Start the bridge in a child process, then become a bash shell."""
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
            serve_sandbox_side(socket_dir, listeners)
        finally:
            os._exit(1)

    for _, listener in listeners:
        listener.close()
    # Python ignores these signals and the shell would inherit that
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    signal.signal(signal.SIGXFSZ, signal.SIG_DFL)
    os.environ.pop("LC_CTYPE", None)  # added by Python's C locale coercion
    os.execv("/bin/bash", ["/bin/bash"])


if __name__ == "__main__":
    # Usage: bridge.py SOCKET_DIR PORT...
    sandbox_main(sys.argv[1], [int(p) for p in sys.argv[2:]])
