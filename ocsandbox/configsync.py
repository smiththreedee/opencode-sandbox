"""Put the opencode config into the sandbox home and point it at the proxy.

On every start:

1. Your own config (and --config) is copied to the sandbox's
   .config/opencode/, replacing files of the same name. An earlier copy whose
   original is gone is removed.
2. Every provider baseURL in that folder is changed to a local proxy URL.

The sandbox can write to that folder, so nothing in it is trusted: symlinks are
never followed, otherwise the sandbox could make this program read or overwrite
your files.
"""

import hashlib
import json
import os
import stat
import sys
import time
from contextlib import contextmanager
from pathlib import Path

from .config import (CONFIG_NAMES, GLOBAL_NAMES, ReverseProxies, add_schema,
                     base_urls, merge, parse_jsonc, read_text, replace_base_urls,
                     warn)
from .errors import SandboxError


# --- Safe file access inside the sandbox home ------------------------------

@contextmanager
def open_config_dir(home):
    """Open <home>/.config/opencode, creating it, without following symlinks."""
    path = home
    fd = os.open(home, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in (".config", "opencode"):
            path = path / part
            try:
                os.mkdir(part, 0o700, dir_fd=fd)
            except FileExistsError:
                pass
            try:
                child = os.open(
                    part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            except OSError as error:
                raise SandboxError(f"'{path}' is not a real folder (a symlink?). "
                                   "Remove it and try again") from error
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def read_file(dir_fd, name):
    """Return the text of a regular file, or None if there is no such file."""
    problem = (f"sandbox config '{name}' is not a regular file (a symlink?). "
               "Remove it and try again")
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                     dir_fd=dir_fd)
    except FileNotFoundError:
        return None
    except OSError as error:
        raise SandboxError(problem) from error
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise SandboxError(problem)
        with open(fd, "rb", closefd=False) as file:
            return file.read().decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise SandboxError(f"sandbox config '{name}' is not UTF-8") from error
    finally:
        os.close(fd)


def write_file(dir_fd, name, text):
    """Replace a file in one step. A symlink is replaced, not followed."""
    temporary = f".{name}.{os.getpid()}.tmp"
    try:
        os.unlink(temporary, dir_fd=dir_fd)
    except FileNotFoundError:
        pass
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600,
                 dir_fd=dir_fd)
    with open(fd, "w", encoding="utf-8") as file:
        file.write(text)
    os.replace(temporary, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)


# --- State kept on the host, outside the sandbox ---------------------------

def load_state(path):
    """originals: {provider: {local URL: real URL}}; written: {copied file: hash}."""
    state = {"originals": {}, "written": {}}
    if path.exists():
        try:
            state.update(json.loads(path.read_text(encoding="utf-8")))
        except ValueError as error:
            raise SandboxError(f"cannot parse {path}: {error}") from error
    return state


def save_state(path, state):
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(temporary, path)


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def back_up(directory, name, text):
    directory.mkdir(mode=0o700, exist_ok=True)
    path = directory / f"{name}.{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
    with open(path, "x", encoding="utf-8",
              opener=lambda p, flags: os.open(p, flags, 0o600)) as file:
        file.write(text)
    print(f"  previous sandbox {name} saved as {path}", file=sys.stderr)


# --- Sources ---------------------------------------------------------------

def host_sources(user_home, extra=None):
    """Return {file name: [your files that go into it, lowest first]}."""
    config_home = Path(os.environ.get("XDG_CONFIG_HOME") or user_home / ".config")
    sources = {}
    for name in GLOBAL_NAMES:
        paths = [config_home / "opencode" / name]
        if name in CONFIG_NAMES:
            paths.append(user_home / ".opencode" / name)
        sources[name] = [path for path in paths if path.is_file()]
    if extra:
        sources["opencode.jsonc"].append(extra)  # loaded last, so it wins
    return sources


def render(paths):
    """The content for one sandbox file, made from one or more of your files."""
    combined = {}
    for path in paths:
        text = read_text(path)
        # Parsing each one reports errors against the original file
        combined = merge(combined, parse_jsonc(text, path))
        if "{env:" in text or "{file:" in text:
            warn(f"{path} uses {{env:...}} or {{file:...}}, which refer to things "
                 "that may not exist inside the sandbox")
    if len(paths) == 1:
        return text  # an exact copy keeps your comments
    return json.dumps(combined, indent=2) + "\n"


def warn_about_overrides(sandbox_home, project):
    """Configs that outrank the global one are left alone, so point them out."""
    for directory in (project, sandbox_home / ".opencode", project / ".opencode"):
        for name in CONFIG_NAMES:
            path = directory / name
            if not path.is_file():
                continue
            try:
                urls = base_urls(parse_jsonc(read_text(path), path), path)
            except SandboxError as error:
                warn(str(error))
                continue
            for provider, url in urls.items():
                warn(f"{path} sets baseURL '{url}' for '{provider}'. It overrides "
                     "the sandbox config and is NOT changed to a proxy URL")


# --- Main entry ------------------------------------------------------------

def sync_config(data, user_home, project, extra, reserved_ports):
    """Write the sandbox config. Returns {upstream origin: local port}."""
    state = load_state(data.config_state)
    proxies = ReverseProxies(reserved_ports)
    sources = host_sources(user_home, extra)
    found_url = False

    with open_config_dir(data.home) as config_dir:
        changes = []  # (name, current text, new text, copied from your files)
        for name in GLOBAL_NAMES:
            current = read_file(config_dir, name)
            paths = sources[name]
            if paths:
                label = ", ".join(map(str, paths))
                text = add_schema(render(paths), label)
                print(f"  config: {label} -> {name}", file=sys.stderr)
            elif current is not None and name in state["written"]:
                # A copy of a file you no longer have
                if digest(current) != state["written"].pop(name):
                    back_up(data.config_backups, name, current)
                os.unlink(name, dir_fd=config_dir)
                print(f"  config: removed old copy {name}", file=sys.stderr)
                continue
            elif current is not None:
                text, label = current, f"sandbox {name}"
                print(f"  config: editing {label}", file=sys.stderr)
            else:
                continue

            replacements, expected = {}, {}
            for provider, url in base_urls(parse_jsonc(text, label), label).items():
                real = url
                if not paths and isinstance(url, str):
                    # Edited on an earlier start: look up the real URL
                    real = state["originals"].get(provider, {}).get(url, url)
                local = proxies.local_url(real)
                if local is None:
                    warn(f"provider '{provider}': cannot proxy baseURL '{real}'")
                    continue
                state["originals"].setdefault(provider, {})[local] = real
                replacements[url], expected[provider] = local, local
                found_url = True
                print(f"  {provider}: {real} -> {local}", file=sys.stderr)

            new_text = replace_base_urls(text, replacements)
            result = base_urls(parse_jsonc(new_text, label), label)
            if any(result.get(p) != url for p, url in expected.items()):
                raise SandboxError(f"could not edit the baseURL values in {label}")
            changes.append((name, current, new_text, bool(paths)))

        # Saved BEFORE the files change, so the real URLs can never be lost
        save_state(data.config_state, state)
        for name, current, new_text, copied in changes:
            if current != new_text:
                # Keep anything that is about to be lost
                if (copied and current is not None
                        and digest(current) != state["written"].get(name)):
                    back_up(data.config_backups, name, current)
                write_file(config_dir, name, new_text)
            if copied:
                state["written"][name] = digest(new_text)
            else:
                state["written"].pop(name, None)
        save_state(data.config_state, state)
    # Left over from an earlier version of this tool; it may contain API keys
    (data.root / "host-config.json").unlink(missing_ok=True)

    if not found_url:
        warn("no provider baseURL found in your config or the sandbox config")
    warn_about_overrides(data.home, project)
    return proxies.ports
