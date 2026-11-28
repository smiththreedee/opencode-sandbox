"""Parse opencode configs and edit their provider URLs. See configsync.py for
which files are read and written."""

import json
import re
import sys
from urllib.parse import urlsplit, urlunsplit

from .errors import SandboxError
from .net import find_free_port

REVERSE_BASE_PORT = 8090  # first port tried for the provider reverse proxies
SCHEMA_URL = "https://opencode.ai/config.json"

CONFIG_NAMES = ("opencode.json", "opencode.jsonc")
# The global config files, in the order opencode loads them (later ones win)
GLOBAL_NAMES = ("config.json", *CONFIG_NAMES)
CONCAT_KEYS = ("plugin", "instructions")  # opencode appends these lists
ATOMIC_KEYS = ("permission",)  # rule order matters, so never mix two layers

STRING = r'"(?:\\.|[^"\\])*"'
# Match strings first, so "//" inside a URL is never treated as a comment
JSONC_COMMENT = re.compile(rf"({STRING})|//[^\n]*|/\*.*?\*/", re.S)
JSONC_TRAILING_COMMA = re.compile(rf"({STRING})|,(?=\s*[}}\]])")
# A "baseURL": "..." pair; other strings and comments are matched to skip them
BASE_URL = re.compile(
    rf'(?P<key>"baseURL"\s*:\s*)(?P<value>{STRING})|{STRING}|//[^\n]*|/\*.*?\*/',
    re.S)


# The first "{" that is not inside a comment
OPENING_BRACE = re.compile(r"//[^\n]*|/\*.*?\*/|(\{)", re.S)


def warn(message):
    print(f"Warning: {message}", file=sys.stderr)


def parse_jsonc(text, source):
    """Parse the text of a config file. `source` is only used in errors."""
    try:
        clean = JSONC_COMMENT.sub(lambda m: m.group(1) or " ", text)
        clean = JSONC_TRAILING_COMMA.sub(lambda m: m.group(1) or "", clean)
        config = json.loads(clean) if clean.strip() else {}
        if not isinstance(config, dict):
            raise ValueError("the top level is not an object")
    except ValueError as error:
        raise SandboxError(f"cannot parse {source}: {error}") from error
    return config


def read_text(path):
    try:
        return path.read_text(encoding="utf-8-sig")
    except (OSError, ValueError) as error:
        raise SandboxError(f"cannot read {path}: {error}") from error


def base_urls(config, source):
    """Return {provider name: baseURL} for one parsed config."""
    urls = {}
    try:
        for name, provider in (config.get("provider") or {}).items():
            url = ((provider or {}).get("options") or {}).get("baseURL")
            if url:
                urls[name] = url
    except AttributeError as error:
        raise SandboxError(f"unexpected 'provider' layout in {source}") from error
    return urls


def replace_base_urls(text, replacements):
    """Edit "baseURL" values in place, keeping comments and formatting.

    replacements is {old URL: new URL}.
    """
    def substitute(match):
        if match.group("key"):
            old = json.loads(match.group("value"))
            if old in replacements:
                return match.group("key") + json.dumps(replacements[old])
        return match.group(0)

    return BASE_URL.sub(substitute, text)


def add_schema(text, source):
    """Add "$schema" if missing. opencode would otherwise edit the file itself,
    and the copy would look as if somebody had changed it."""
    config = parse_jsonc(text, source)
    if "$schema" in config:
        return text
    for match in OPENING_BRACE.finditer(text):
        if match.group(1):
            line = f'\n  "$schema": "{SCHEMA_URL}"' + (",\n" if config else "\n")
            return text[:match.end()] + line + text[match.end():]
    return text  # an empty file


def merge(base, higher):
    """Merge two configs the way opencode does; `higher` wins."""
    result = dict(base)
    for key, value in higher.items():
        old = result.get(key)
        if key in CONCAT_KEYS and isinstance(old, list) and isinstance(value, list):
            result[key] = old + [item for item in value if item not in old]
        elif (key not in ATOMIC_KEYS
                and isinstance(old, dict) and isinstance(value, dict)):
            result[key] = merge(old, value)
        else:
            result[key] = value
    return result


def split_url(url):
    """Parse a baseURL, or return None if it cannot be proxied."""
    if not isinstance(url, str) or "{" in url:  # e.g. {env:NAME}
        return None
    try:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            return None
    except ValueError:
        return None
    if "@" in parts.netloc:
        return None
    return parts


class ReverseProxies:
    """Hands out one local reverse proxy port per upstream server."""

    def __init__(self, reserved_ports):
        self.ports = {}  # {upstream origin: local port}
        self._reserved = set(reserved_ports)
        self._next_port = REVERSE_BASE_PORT

    def local_url(self, url):
        """The local URL that stands for `url`, or None if it cannot."""
        parts = split_url(url)
        if parts is None:
            return None
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in self.ports:
            self.ports[origin] = find_free_port(self._next_port, self._reserved)
            self._next_port = self.ports[origin] + 1
        return urlunsplit(("http", f"127.0.0.1:{self.ports[origin]}",
                           parts.path, parts.query, ""))
