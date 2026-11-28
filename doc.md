# oc-sandbox documentation

`oc-sandbox` opens a [bubblewrap](https://github.com/containers/bubblewrap) (`bwrap`) shell for running opencode, with its LLM traffic routed through [mitmproxy](https://mitmproxy.org/) so that you can inspect it.

## Contents

1. [Overview](#1-overview)
2. [Requirements and usage](#2-requirements-and-usage)
3. [How the pieces fit together](#3-how-the-pieces-fit-together)
4. [File reference](#4-file-reference)
   - [oc-sandbox.py](#41-oc-sandboxpy)
   - [ocsandbox/\_\_init\_\_.py](#42-ocsandbox__init__py)
   - [ocsandbox/cli.py](#43-ocsandboxclipy)
   - [ocsandbox/config.py](#44-ocsandboxconfigpy)
   - [ocsandbox/proxy.py](#45-ocsandboxproxypy)
   - [ocsandbox/stream_addon.py](#46-ocsandboxstream_addonpy)
   - [ocsandbox/sandbox.py](#47-ocsandboxsandboxpy)
   - [ocsandbox/bridge.py](#48-ocsandboxbridgepy)
   - [ocsandbox/net.py](#49-ocsandboxnetpy)
   - [ocsandbox/errors.py](#410-ocsandboxerrorspy)
5. [Security notes](#5-security-notes)
6. [Troubleshooting](#6-troubleshooting)
7. [Common changes](#7-common-changes)
8. [Test status](#8-test-status)

---

## 1. Overview

On each run the tool:

1. Reads your opencode config files and collects every provider `baseURL`.
2. Starts `mitmweb` or `mitmdump` on the host, with one forward proxy and one reverse proxy per upstream LLM server.
3. Tells opencode to use the reverse proxy URLs, through an environment variable. **Config files are never modified.**
4. Opens a bash shell inside `bwrap`, with your project mounted at `/workspace`.
5. Stops the proxy and removes temporary files when the shell exits.

### File layout

```
oc-sandbox/
├── oc-sandbox.py         entry point
└── ocsandbox/
    ├── __init__.py       package marker
    ├── cli.py            options and startup sequence
    ├── config.py         reads opencode configs, rewrites baseURLs
    ├── proxy.py          starts, checks and stops mitmproxy
    ├── stream_addon.py   mitmproxy addon for streaming replies
    ├── sandbox.py        bwrap mounts and environment variables
    ├── bridge.py         network bridge, host and sandbox sides
    ├── net.py            port helpers
    └── errors.py         shared error type
```

### Module dependencies

| Module | Imports from the package |
|---|---|
| `oc-sandbox.py` | `cli` |
| `cli` | `bridge`, `config`, `errors`, `net`, `proxy`, `sandbox` |
| `config` | `errors`, `net` |
| `proxy` | `errors`, `net` (and passes the path of `stream_addon.py` to mitmproxy) |
| `sandbox` | `errors` (and mounts `bridge.py` into the sandbox) |
| `net` | `errors` |
| `bridge`, `errors`, `stream_addon` | none |

---

## 2. Requirements and usage

### Requirements

| Where | What |
|---|---|
| Host | Linux with unprivileged user namespaces |
| Host | `bwrap`, recent enough to support `--perms` (0.5.0 or newer) |
| Host | `mitmweb` and/or `mitmdump` in `PATH` |
| Host | Python 3.8 or newer |
| Host | `XDG_RUNTIME_DIR` set (normal in a desktop or systemd login session) |
| Host | opencode at `~/.opencode/bin/opencode`, executable |
| Host | The directory `/lib64` |
| Sandbox (default mode) | `python3` in `/usr/local/bin`, `/usr/bin` or `/bin` |

Only the Python standard library is used.

### Usage

```
oc-sandbox.py [options] [PROJECT_DIR]
```

`PROJECT_DIR` defaults to the current directory.

| Option | Default | Meaning |
|---|---|---|
| `--web` | on | Run `mitmweb`, which has a browser UI |
| `--no-ui` | off | Run `mitmdump`: log and flow file only. Cannot be combined with `--web` |
| `--network` | off | Use the host network instead of an isolated one |
| `--port PORT` | `8085` | Forward proxy port |
| `--web-port PORT` | `8081` | mitmweb UI port |
| `--config FILE` | none | An extra opencode config that lives outside the sandbox home and project |
| `--bluetooth` | off | Expose the system D-Bus so that BlueZ tools work |
| `-h`, `--help` | | Show help |

Examples:

```bash
./oc-sandbox.py ~/myproject
./oc-sandbox.py --no-ui ~/myproject
./oc-sandbox.py --network --port 9000 --web-port 9001 ~/myproject
./oc-sandbox.py --config ~/.config/opencode/opencode.jsonc ~/myproject
```

Inside the shell, type `opencode`. Your host's `~/.opencode/bin/opencode` is mounted read-only at `/home/sandbox/.opencode/bin/opencode`, and that directory is first in `PATH`. Automatic updates are disabled inside the sandbox, so update opencode on the host.

### Host environment variables

| Variable | Effect |
|---|---|
| `SANDBOX_HOME` | Host directory used as the sandbox's home. Default: `/home/smith/Work/opencode-leash`. Created if missing |
| `XDG_RUNTIME_DIR` | Required. Temporary proxy sockets are created under it |
| `XDG_STATE_HOME` | Base directory for logs. Default: `~/.local/state` |
| `TERM` | Copied into the sandbox. Default: `xterm-256color` |
| `HOME` | Used to find `~/.opencode/bin/opencode`, `~/.mitmproxy` and the default log directory |

Other host variables are not passed into the sandbox.

### Output files

Each run writes two files to `$XDG_STATE_HOME/oc-sandbox/`:

| File | Contents |
|---|---|
| `proxy-<date>-<time>-<pid>.log` | Output of mitmproxy |
| `flows-<date>-<time>-<pid>.mitm` | Captured traffic in mitmproxy's flow format |

To read a flow file:

```bash
mitmweb  -n -r FLOWFILE                        # browse in the UI
mitmdump -n -r FLOWFILE --set flow_detail=3    # print to the terminal
```

Flow files contain prompts, replies and possibly API keys. Nothing deletes them automatically.

### Exit codes

| Code | Meaning |
|---|---|
| shell's code | The sandbox shell exited normally |
| `1` | Setup error (message starts with `Error:`) |
| `2` | Invalid command line |
| `130` | Interrupted with Ctrl-C |
| `128 + N` | Terminated by signal N, for example `143` for SIGTERM and `129` for SIGHUP |

---

## 3. How the pieces fit together

### Network paths, default (isolated) mode

```
 SANDBOX (own network namespace)             HOST

 opencode ──► 127.0.0.1:8090 ─┐
                              │ bridge.py        bridge.py
 other    ──► 127.0.0.1:8085 ─┤ (child     ───►  (thread)  ───► mitmproxy
 programs                     │  process)  unix                 │
                              └─           sockets              ├─ 8090 reverse ──► LLM server
                                                                └─ 8085 forward ──► anything else
```

The sandbox has no network interface other than its own loopback. The unix sockets are the route out.

### Network paths, `--network` mode

The sandbox shares the host network and connects to mitmproxy's ports directly. No bridge runs. LLM requests still use the rewritten URLs, but a program can ignore the proxy variables and connect anywhere.

### The two kinds of proxy

| Kind | Port | Used by | How traffic gets there |
|---|---|---|---|
| Reverse | `8090` and up, one per upstream origin | LLM providers with a `baseURL` | Rewritten `baseURL` |
| Forward ("regular") | `8085` | Everything else: cloud providers without a `baseURL`, MCP servers, `curl` and so on | `http_proxy` / `https_proxy` |

An *origin* is scheme, host and port. Two providers on the same origin share one reverse port. `127.0.0.1` is listed in `no_proxy`, so requests to a reverse port are not sent through the forward proxy as well.

### Startup sequence

| Step | Where | Action |
|---|---|---|
| 1 | `cli.parse_args` | Parse options |
| 2 | `cli.main` | Install SIGTERM and SIGHUP handlers |
| 3 | `cli.check_requirements` | Check programs, environment and ports |
| 4 | `cli.resolve_paths` | Resolve project, sandbox home and extra config |
| 5 | `config.*` | Read `baseURL`s and build the override |
| 6 | `cli.new_log_files` | Set a private umask and choose log file names |
| 7 | `cli.run` | Create a temporary directory under `XDG_RUNTIME_DIR` |
| 8 | `proxy.Proxy.running` | Start mitmproxy and wait until it is ready |
| 9 | `bridge.start_host_bridge` | Create unix sockets (isolated mode only) |
| 10 | `sandbox.bwrap_command` | Build the `bwrap` command |
| 11 | `cli.print_summary` | Print proxy address, UI URL and log paths |
| 12 | `cli.run` | Restore your umask, run `bwrap` and wait |
| 13 | context managers | Stop mitmproxy, then delete the temporary directory |

---

## 4. File reference

### 4.1 `oc-sandbox.py`

The executable you run. It imports `main` from `ocsandbox.cli` and exits with its return value.

Python puts the script's real directory on its import path, following symlinks, so a symlink to this file from a directory in `PATH` works. The `ocsandbox/` folder must stay next to the real file.

---

### 4.2 `ocsandbox/__init__.py`

Marks `ocsandbox` as a Python package. Contains only a docstring.

---

### 4.3 `ocsandbox/cli.py`

Handles the command line and coordinates the other modules. It holds the order of operations and little else.

#### Constant

| Name | Value | Meaning |
|---|---|---|
| `DEFAULT_SANDBOX_HOME` | `/home/smith/Work/opencode-leash` | Used when `SANDBOX_HOME` is unset |

#### `port_number(text)`

Argument type for `--port` and `--web-port`. Returns the value as an `int` if it is made of digits and lies between 1 and 65535. Otherwise raises `argparse.ArgumentTypeError`.

#### `parse_args(argv=None)`

Defines all options and returns an `argparse.Namespace`. `argv=None` means the real command line. `--web` and `--no-ui` are mutually exclusive and both set `args.ui` (`"web"` or `"none"`).

#### `check_requirements(args)`

Fails early, before anything is started. Raises `SandboxError` if:

- `bwrap` or the selected mitmproxy program is not in `PATH`
- `~/.opencode/bin/opencode` is missing or not executable
- `XDG_RUNTIME_DIR` is not set
- `--bluetooth` was given and `/run/dbus/system_bus_socket` is not a socket
- the forward proxy port is in use
- in web mode, the two ports are equal or the web port is in use

#### `resolve_paths(args)`

Returns `(project, home, config)` as `Path` objects (`config` may be `None`).

- The project directory must exist.
- The sandbox home is created if missing.
- The `--config` file, if given, must exist.

The project and config paths are made absolute with symlinks resolved. The sandbox home is used as written.

#### `new_log_files()`

Creates the log directory (mode `0700`) and returns `(log_file, flow_file)`. The names include a timestamp and the process ID, so separate runs do not overwrite each other.

#### `print_summary(proxy)`

Prints the proxy program and port, the web UI URL (web mode), and both log paths.

#### `run(args)`

The main sequence (steps 3 to 13 above). Returns the shell's exit code, converting a death by signal N into `128 + N`.

Points to preserve if you edit it:

- The umask is set to `077` before log files and sockets are created, then **restored before the sandbox starts**, so files you create inside it get your normal permissions.
- `proxy.running()` is nested inside the temporary directory block, so the proxy stops before the directory is removed.
- `socket_dir = None` is how `--network` mode is signalled to `sandbox.py`.
- Port numbers given with `--port` and `--web-port` are reserved, so no reverse proxy takes them. The web port is reserved even with `--no-ui`.

#### `_terminate(signum, frame)`

Signal handler that raises `SystemExit(128 + signum)`. Turning the signal into an exception lets the `with` and `finally` blocks clean up.

#### `main(argv=None)`

Parses arguments, installs the handlers for SIGTERM and SIGHUP, and calls `run`. `SandboxError`, `RuntimeError` and `OSError` become an `Error:` message and exit code 1. `KeyboardInterrupt` becomes 130.

---

### 4.4 `ocsandbox/config.py`

Finds provider URLs and produces the override that points them at the proxy.

#### Constants

| Name | Meaning |
|---|---|
| `REVERSE_BASE_PORT` | `8090`, the first port tried for reverse proxies |
| `JSONC_COMMENT` | Regular expression matching strings, `//` comments and `/* */` comments |
| `JSONC_TRAILING_COMMA` | Regular expression matching strings and commas that precede `}` or `]` |

Both expressions match strings first and put them back unchanged. This keeps the `//` in `"http://..."` from being treated as a comment.

#### `warn(message)`

Prints `Warning: ...` to standard error.

#### `load_jsonc(path)`

Reads a JSON or JSONC file (a byte order mark is accepted), removes comments and trailing commas, and parses it. An empty file gives `{}`.

#### `config_candidates(sandbox_home, project, extra=None)`

Returns the paths to examine, **lowest precedence first**:

| Order | Path |
|---|---|
| 1 | `<sandbox home>/.config/opencode/config.json` |
| 2 | `<sandbox home>/.config/opencode/opencode.json` |
| 3 | `<sandbox home>/.config/opencode/opencode.jsonc` |
| 4 | the `--config` file |
| 5 | `<project>/opencode.json`, then `.jsonc` |
| 6 | `<sandbox home>/.opencode/opencode.json`, then `.jsonc` |
| 7 | `<project>/.opencode/opencode.json`, then `.jsonc` |

Not examined: parent directories of the project, `OPENCODE_CONFIG_DIR`, remote organisation config and system-managed config.

#### `read_base_urls(paths)`

Returns `{provider name: baseURL}`, read from `provider.<name>.options.baseURL`. Missing files are skipped. A later file overrides an earlier one for the same provider. A file that cannot be read or parsed raises `SandboxError` naming it.

#### `split_url(url)`

Returns the parsed URL, or `None` if it cannot be proxied:

- it is not a string
- it contains `{`, as in `{env:NAME}` substitutions
- its scheme is not `http` or `https`
- it has no host name
- it embeds a user name or password (`user@host`)

#### `rewrite_base_urls(urls, reserved_ports)`

Returns `(override, ports)`:

- `override`: the config fragment for opencode
- `ports`: `{upstream origin: local port}` for mitmproxy

For each usable URL the scheme becomes `http`, the host becomes `127.0.0.1:<port>`, and the path and query are kept. mitmproxy makes the real upstream connection, using HTTPS if the original did.

Example input:

```json
{"strata": "http://192.168.0.103:8080/v1"}
```

Result:

```python
override = {"provider": {"strata": {"options": {"baseURL": "http://127.0.0.1:8090/v1"}}}}
ports    = {"http://192.168.0.103:8080": 8090}
```

The override contains only `baseURL`. opencode merges it over your config, so models, limits and agents stay as you wrote them.

A URL that cannot be rewritten produces a warning and is left unchanged. It then depends on the forward proxy variables, and a `localhost` address of this kind will not reach the host in isolated mode. If nothing at all can be rewritten, the override is `{}` and a warning is printed.

Config is read once at startup. **Restart the sandbox after adding a provider or changing a URL.**

---

### 4.5 `ocsandbox/proxy.py`

Manages the mitmproxy process.

#### Constants

| Name | Value |
|---|---|
| `STREAM_ADDON` | Path of `stream_addon.py` beside this file |
| `CA_CERT` | `~/.mitmproxy/mitmproxy-ca-cert.pem` |

#### class `Proxy`

`Proxy(web, port, web_port, reverse, log_file, flow_file)`

| Argument / attribute | Meaning |
|---|---|
| `web` | `True` for `mitmweb`, `False` for `mitmdump` |
| `port` | Forward proxy port |
| `web_port` | UI port (used only in web mode) |
| `reverse` | `{upstream origin: local port}` |
| `log_file`, `flow_file` | Output paths |
| `program` | `"mitmweb"` or `"mitmdump"`, derived from `web` |

##### `ports` (property)

The forward port followed by all reverse ports: everything the sandbox must reach. The web UI port is not included.

##### `command()`

Builds the argument list:

| Argument | Purpose |
|---|---|
| `--mode regular@127.0.0.1:PORT` | Forward proxy |
| `--mode reverse:ORIGIN@127.0.0.1:PORT` | One per upstream |
| `-s stream_addon.py` | Enable streaming of replies |
| `-w FLOWFILE` | Save captured traffic |
| `--set store_streamed_bodies=true` | Keep streamed bodies so they can be inspected |
| `--set connection_strategy=lazy` | Connect upstream only when a request needs it, so the proxy starts even if the LLM server is down |
| `--set web_host=127.0.0.1` | UI reachable from this machine only (web mode) |
| `--set web_port=...` | UI port (web mode) |
| `--set web_open_browser=false` | Do not open a browser (web mode) |

##### `running()`

A context manager. On entry it starts mitmproxy and waits until it is ready. On exit, including after an error, it stops it.

- Standard input is closed, and all output goes to the log file, so nothing writes over the terminal.
- `start_new_session=True` keeps Ctrl-C in your terminal from reaching the proxy.
- `PYTHONUNBUFFERED=1` makes log lines appear immediately.
- During cleanup SIGINT, SIGTERM and SIGHUP are ignored, so a second signal cannot interrupt it.

##### `web_url()`

Searches the log for the UI URL, which includes the access token on mitmproxy versions that print one. Falls back to `http://127.0.0.1:<web_port>/`.

##### `_log_text()`

Returns the log contents, or an empty string if it cannot be read.

##### `_wait_until_ready(process, timeout=15)`

Waits for every proxy port, and the UI port in web mode, to accept connections. The 15 seconds cover all ports together. It then waits a further 0.2 s, confirms the process is still alive, and checks that the CA certificate exists. Any failure raises `SandboxError` with the last 20 log lines.

mitmproxy creates the CA certificate on its first run.

#### `_stop(process)`

Sends SIGTERM, waits up to 5 seconds, then sends SIGKILL if needed.

---

### 4.6 `ocsandbox/stream_addon.py`

A mitmproxy addon. mitmproxy loads it by file path; the package never imports it.

#### `responseheaders(flow)`

A mitmproxy hook that runs when response headers arrive. If the content type starts with `text/event-stream` (server-sent events, used for streamed LLM replies), it sets `flow.response.stream = True`.

By default mitmproxy collects the whole response before passing it on, so without this addon opencode would receive each reply only after it finished. Other responses are unaffected.

---

### 4.7 `ocsandbox/sandbox.py`

Builds the `bwrap` command. This is the file to edit to change what the sandbox can see.

#### Constants

| Name | Value | Meaning |
|---|---|---|
| `BLUETOOTH_SOCKET` | `/run/dbus/system_bus_socket` | System D-Bus socket |
| `BRIDGE_SCRIPT` | `bridge.py` beside this file | Host path mounted into the sandbox |
| `HOST_OPENCODE` | `~/.opencode/bin/opencode` | opencode binary on the host |
| `SANDBOX_PATH` | `/usr/local/bin:/usr/bin:/bin` | System part of `PATH` inside |
| `SANDBOX_BRIDGE` | `/run/oc-bridge.py` | Bridge script inside |
| `SANDBOX_SOCKETS` | `/run/oc-proxy` | Proxy sockets inside |
| `SANDBOX_CA` | `/run/oc-ca.pem` | CA certificate inside |
| `SANDBOX_CONFIG` | `/run/oc-config.jsonc` | `--config` file inside |
| `SANDBOX_OPENCODE_DIR` | `/home/sandbox/.opencode/bin` | First entry of `PATH` inside |
| `SANDBOX_OPENCODE` | `/home/sandbox/.opencode/bin/opencode` | opencode binary inside |

#### dataclass `SandboxSettings`

All inputs needed to build the command.

| Field | Type | Meaning |
|---|---|---|
| `project` | `Path` | Mounted at `/workspace` |
| `home` | `Path` | Mounted at `/home/sandbox` |
| `ca_cert` | `Path` | mitmproxy's public certificate |
| `proxy_port` | `int` | Forward proxy port |
| `ports` | `list` | All ports to bridge |
| `config_override` | `dict` | Rewritten provider URLs |
| `socket_dir` | `Path` or `None` | Socket directory; `None` selects the host network |
| `extra_config` | `Path` or `None` | The `--config` file |
| `bluetooth` | `bool` | Expose the system D-Bus |

#### `environment(settings)`

Returns the sandbox's environment variables:

| Variable | Value | Purpose |
|---|---|---|
| `HOME` | `/home/sandbox` | |
| `USER` | `sandbox` | |
| `PATH` | `SANDBOX_OPENCODE_DIR`, then `SANDBOX_PATH` | Find `opencode` by name |
| `TERM` | host value or `xterm-256color` | Terminal type |
| `XDG_RUNTIME_DIR` | `/run/user/1000` | Private, empty runtime directory |
| `http_proxy`, `https_proxy`, `HTTP_PROXY`, `HTTPS_PROXY` | `http://127.0.0.1:<port>` | Use the forward proxy |
| `no_proxy`, `NO_PROXY` | `localhost,127.0.0.1,::1` | Reach local ports directly |
| `NODE_USE_ENV_PROXY` | `1` | Make Node.js honour the proxy variables |
| `SSL_CERT_FILE` | `SANDBOX_CA` | Trust the proxy (OpenSSL-based tools) |
| `NODE_EXTRA_CA_CERTS` | `SANDBOX_CA` | Trust the proxy (Node.js and compatible) |
| `CURL_CA_BUNDLE` | `SANDBOX_CA` | Trust the proxy (curl) |
| `GIT_SSL_CAINFO` | `SANDBOX_CA` | Trust the proxy (git) |
| `OPENCODE_CONFIG_CONTENT` | override as JSON | Rewritten provider URLs |
| `OPENCODE_DISABLE_AUTOUPDATE` | `1` | The binary is mounted read-only |

`bwrap_command` also adds `OPENCODE_CONFIG` (with `--config`) and `DBUS_SYSTEM_BUS_ADDRESS` (with `--bluetooth`).

#### `bwrap_command(settings)`

Returns the full argument list. The host environment is cleared (`--clearenv`) before the variables above are set.

Isolation flags:

| Flag | Effect |
|---|---|
| `--die-with-parent` | The sandbox is killed if the launcher dies |
| `--new-session` | Detaches from the terminal session, preventing keystroke injection into your shell |
| `--unshare-user` | Separate user namespace |
| `--unshare-pid` | Host processes are not visible |
| `--unshare-ipc` | Separate shared memory and message queues |
| `--unshare-uts` | Separate host name namespace |
| `--unshare-net` | Separate network (isolated mode only) |

Filesystem:

| Path inside | Source | Access | When |
|---|---|---|---|
| `/usr`, `/bin`, `/lib`, `/lib64`, `/etc`, `/usr/local` | same host paths | read-only | always |
| `/proc`, `/dev` | new instances | | always |
| `/tmp` | empty tmpfs | read-write | always |
| `/home/sandbox` | sandbox home | **read-write** | always |
| `/home/sandbox/.opencode/bin/opencode` | `~/.opencode/bin/opencode` (symlinks resolved) | read-only | always |
| `/workspace` | project (also the starting directory) | **read-write** | always |
| `/run/user/1000` | empty tmpfs, mode `0700` | read-write | always |
| `/run/oc-ca.pem` | CA certificate | read-only | always |
| `/run/oc-proxy` | socket directory | read-only mount; sockets remain connectable | isolated |
| `/run/oc-bridge.py` | `bridge.py` | read-only | isolated |
| `/run/systemd/resolve` | same host path, if present | read-only | `--network` |
| `/run/oc-config.jsonc` | `--config` file | read-only | `--config` |
| `/run/dbus/system_bus_socket` | same host path | read-only mount; socket remains connectable | `--bluetooth` |

The final command inside the sandbox is:

- isolated mode: `python3 -I /run/oc-bridge.py /run/oc-proxy PORT...`
- `--network`: `/bin/bash`

In isolated mode, `SandboxError` is raised if no `python3` is found in `SANDBOX_PATH`.

---

### 4.8 `ocsandbox/bridge.py`

Connects the isolated sandbox to mitmproxy. A network namespace blocks TCP to the host, but a unix socket shared through the filesystem still works:

```
sandbox TCP port ──► unix socket ──► host TCP port (mitmproxy)
```

The file is used on both sides:

- the host **imports** `start_host_bridge`
- inside the sandbox it is **run as a script**, mounted on its own

Because it is mounted alone, **it must import only the standard library**, never other package modules.

#### Shared by both sides

##### `pipe(reader, writer)` (async)

Copies data in one direction in blocks of up to 64 KiB, waiting when the receiver is slow. At end of input it half-closes the other side (`write_eof`), so the reply can still flow back. On a socket error it closes the writer.

##### `forward_to(connect)`

`connect` is a function that opens the destination connection. Returns a handler for incoming connections that opens the destination and runs two `pipe` calls, one per direction. If the destination cannot be reached, the incoming connection is closed.

#### Host side

##### `start_host_bridge(socket_dir, ports)`

Creates `<socket_dir>/<port>.sock` (mode `0600`) for each port and forwards it to `127.0.0.1:<port>`. The work runs on an `asyncio` loop in a daemon thread, which ends with the program. The function returns once all sockets exist. Raises `RuntimeError` if that fails or takes more than 5 seconds.

Linux limits a unix socket path to 107 characters, so a very long `XDG_RUNTIME_DIR` fails here.

#### Sandbox side

##### `serve_sandbox_side(socket_dir, listeners)`

`listeners` is a list of `(port, listening socket)`. Forwards each to the matching unix socket. Runs until the process is killed.

##### `sandbox_main(socket_dir, ports)`

1. Binds and listens on `127.0.0.1:<port>` for every port. Doing this first means the ports are ready before the shell starts.
2. Forks.
3. **Child:** ignores SIGINT, redirects input and output to `/dev/null`, and serves the bridge. It ends when the sandbox is torn down.
4. **Parent:** closes its copies of the sockets, restores the default SIGPIPE and SIGXFSZ behaviour (Python ignores them, and the shell would inherit that), removes `LC_CTYPE` (Python may add it), and replaces itself with `/bin/bash`.

##### Script entry

```
bridge.py SOCKET_DIR PORT [PORT ...]
```

---

### 4.9 `ocsandbox/net.py`

Helpers for local TCP ports.

#### `port_open(port)`

`True` if something accepts connections on `127.0.0.1:<port>` (1 second timeout). Used to detect busy ports and to wait for mitmproxy.

#### `find_free_port(start, reserved)`

Returns the first port from `start` upwards that is not in `reserved` and can be bound on `127.0.0.1`. Raises `SandboxError` if none is left.

The port is released again before mitmproxy binds it. If another program takes it in between, mitmproxy fails to start and you see its log.

---

### 4.10 `ocsandbox/errors.py`

#### class `SandboxError(Exception)`

An expected problem, such as a busy port or a broken config. `cli.main` prints it as a single message without a traceback.

---

## 5. Security notes

The sandbox limits what an agent can touch. The proxy **records** traffic; it does not filter it.

### What is protected

- Your host home directory is not mounted, apart from the project and sandbox home you choose.
- The host runtime directory (session D-Bus, SSH agent, Wayland and audio sockets) is not shared.
- Only mitmproxy's public certificate is mounted, not its private key.
- Host environment variables are cleared.
- In isolated mode there is no direct network connection.
- TLS certificate checking stays enabled.

### What to keep in mind

| Topic | Detail |
|---|---|
| Writable mounts | The project and sandbox home can be changed freely. Review changes before running them on the host |
| Location of this tool | **Keep `oc-sandbox/` outside the project and sandbox home.** Otherwise the agent can edit code that later runs on your host |
| Reach of the forward proxy | It will connect anywhere the host can, including your LAN, the internet and services on the host's `localhost`. Raw TCP through it is possible |
| mitmweb UI | Also reachable through the forward proxy. It is protected by its token on recent mitmproxy versions; older ones may not require one |
| Other local users | The proxy ports listen on `127.0.0.1` and can be used by other users of the same machine while it runs |
| `/etc` | Readable inside the sandbox, subject to normal file permissions |
| `--network` | The sandbox can reach host `localhost` services and abstract unix sockets, and can bypass the forward proxy |
| `--bluetooth` | Exposes the whole system D-Bus, not only BlueZ. The read-only mount does not restrict messages sent over it |
| Logs | Flow files hold prompts and secrets in readable form to anyone with access to your account |

---

## 6. Troubleshooting

| Message or symptom | Cause | Fix |
|---|---|---|
| `'mitmweb' not found in PATH` | mitmproxy not installed or not on `PATH` | Install it |
| `opencode not found or not executable: ...` | No binary at `~/.opencode/bin/opencode` for the user running the tool | Install opencode there, or edit `HOST_OPENCODE` in `sandbox.py`. Do not run with `sudo` |
| `XDG_RUNTIME_DIR is not set` | No login session, for example under `sudo` or cron | Run as your user in a normal session, or set it to a private directory |
| `port 8085 is already in use` | An old proxy or another program | Stop it, or use `--port` |
| `port 8081 is already in use` | Another program on the UI port | Use `--web-port` |
| `mitmproxy exited. Log (...)` | mitmproxy could not start | Read the log lines shown |
| `timed out waiting for port N` | Startup took more than 15 s | Check the log |
| `CA certificate not found at ...` | Certificate missing from `~/.mitmproxy` | Check mitmproxy's configuration directory |
| `cannot create the proxy sockets: AF_UNIX path too long` | Long `XDG_RUNTIME_DIR` | Use a shorter path |
| `cannot parse ...` | Syntax error in an opencode config | Fix the named file |
| `no provider baseURL found` | Config is somewhere not examined | Use `--config FILE` |
| `the sandbox needs python3 in ...` | Python installed elsewhere | Install a system `python3` |
| `bwrap: Can't find source path ...` | A mounted host path is missing | Create it or edit `sandbox.py` |
| `502 Bad Gateway` from a request | mitmproxy cannot reach the upstream server | Check the server address and that it is running |
| TLS error for an HTTPS upstream with a self-signed certificate | mitmproxy verifies upstream certificates | Have mitmproxy trust that certificate (option `ssl_verify_upstream_trusted_ca`) |
| Ctrl-C at the shell prompt closes the sandbox | Likely a consequence of `--new-session` | Expected. Type `exit` to leave deliberately |
| Clipboard or audio does not work | The host runtime directory is not shared | Expected |

To see the configuration opencode actually uses, run this inside the sandbox:

```bash
opencode debug config
```

---

## 7. Common changes

### Mount another directory

In `sandbox.py`, inside `bwrap_command`:

```python
command += ["--ro-bind", "/path/on/host", "/path/inside"]
```

Use `--bind` for read-write access. Mount as little as possible.

### Add an environment variable

Add an entry to the dictionary in `sandbox.environment`.

### Change the default sandbox home

Edit `DEFAULT_SANDBOX_HOME` in `cli.py`, or set `SANDBOX_HOME`.

### Pass another option to mitmproxy

Add it to the list in `Proxy.command`:

```python
"--set", "name=value",
```

### Add a command line option

1. Define it in `cli.parse_args`.
2. If it affects the sandbox, add a field to `SandboxSettings`, fill it in `cli.run`, and use it in `bwrap_command`.

---

## 8. Test status

Tested in a Linux container with mitmproxy 12.3.1 and opencode 1.19.6, against a fake LLM server:

- `opencode run` through the proxy with two providers, in web, no-UI and `--network` modes
- streamed replies and 20 parallel requests
- direct connections blocked in isolated mode
- `--config`, and launching through a symlink
- the opencode terminal UI starting in a pseudo-terminal
- cleanup after exit, Ctrl-C, SIGTERM and SIGHUP

**Not tested:** a real Strata server, `--bluetooth`, HTTPS upstreams and Python versions as old as 3.8.
