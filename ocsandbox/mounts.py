"""Check the --ro-mount and --path options."""

import os
from pathlib import Path

from .errors import SandboxError

# Folders the sandbox gets from the host without being asked
STANDARD_MOUNTS = ("/usr", "/bin", "/lib", "/lib64", "/etc")

# Places inside the sandbox that must not be replaced
FORBIDDEN_DESTINATIONS = ("/", "/workspace", "/home/sandbox")
FORBIDDEN_PREFIXES = ("/proc", "/dev", "/run")


def inside(path, folder):
    """Is path the same as folder, or below it?"""
    try:
        Path(path).relative_to(folder)
    except ValueError:
        return False
    return True


def parse_mount(spec, data_root, user_home, runtime_dir):
    """'SOURCE' or 'SOURCE:DESTINATION' to (source, destination).

    The source is resolved, the destination is where it appears in the
    sandbox. Without a destination, the path is the same as on the host.
    """
    source_text, _, destination = spec.partition(":")
    source = Path(source_text).expanduser().absolute()
    real = Path(os.path.realpath(source))
    if not real.exists():
        raise SandboxError(f"--ro-mount: '{source}' does not exist")
    destination = destination or str(source)
    if not destination.startswith("/"):
        raise SandboxError(f"--ro-mount: '{destination}' is not an absolute path")
    destination = os.path.normpath(destination)
    if destination in FORBIDDEN_DESTINATIONS or any(
            inside(destination, prefix) for prefix in FORBIDDEN_PREFIXES):
        raise SandboxError(f"--ro-mount: '{destination}' cannot be replaced "
                           "inside the sandbox")

    # Never expose what the sandbox is kept away from
    for secret, reason in ((data_root, "the sandbox data folder, which holds the "
                            "proxy's CA private key"),
                           (runtime_dir, "your runtime folder, which holds your "
                            "desktop's sockets")):
        secret = Path(os.path.realpath(secret))
        if inside(real, secret) or inside(secret, real):
            raise SandboxError(f"--ro-mount: '{source}' would expose {reason}")
    if inside(Path(os.path.realpath(user_home)), real):
        raise SandboxError(f"--ro-mount: '{source}' is your home folder or "
                           "contains it. Mount the folders you need instead")
    return real, destination


def parse_mounts(specs, data_root, user_home, runtime_dir):
    mounts = [parse_mount(s, data_root, user_home, runtime_dir) for s in specs]
    destinations = [destination for _, destination in mounts]
    for destination in destinations:
        if destinations.count(destination) > 1:
            raise SandboxError(f"--ro-mount: two mounts at '{destination}'")
    return mounts


def parse_path(directory):
    if not directory.startswith("/"):
        raise SandboxError(f"--path: '{directory}' is not an absolute path "
                           "(it is a path inside the sandbox)")
    return os.path.normpath(directory)
