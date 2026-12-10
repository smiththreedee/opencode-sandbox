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
   - [ocsandbox/datadir.py](#411-ocsandboxdatadirpy)
   - [ocsandbox/configsync.py](#412-ocsandboxconfigsyncpy)
   - [ocsandbox/capture.py](#413-ocsandboxcapturepy)
   - [ocsandbox/allowlist.py](#414-ocsandboxallowlistpy)
   - [ocsandbox/token_addon.py](#415-ocsandboxtoken_addonpy)
   - [ocsandbox/gui.py](#416-ocsandboxguipy)
   - [ocsandbox/mounts.py](#417-ocsandboxmountspy)
   - [ocsandbox/chrome_wrapper.sh](#418-ocsandboxchrome_wrappersh)
5. [Security notes](#5-security-notes)
6. [Troubleshooting](#6-troubleshooting)
7. [Common changes](#7-common-changes)
8. [Test status](#8-test-status)

---

## 1. Overview

On each run the tool:

1. Copies your opencode config into the sandbox home's `.config/opencode/`.
2. Changes each provider `baseURL` there to a local reverse proxy URL. **Your own config files and project files are never modified.**
3. Starts `mitmweb` or `mitmdump` on the host, with one forward proxy and one reverse proxy per upstream LLM server. All persistent data is kept in a [`sandbox_data`](#data-folder) folder next to the project.
4. Opens a bash shell inside `bwrap`, with your project mounted at `/workspace`.
5. Stops the proxy and removes temporary files when the shell exits.

### File layout

```
oc-sandbox/
├── oc-sandbox.py         entry point
└── ocsandbox/
    ├── __init__.py       package marker
    ├── cli.py            options and startup sequence
    ├── config.py         parses opencode configs and edits baseURLs
    ├── configsync.py     copies the config into the sandbox home
    ├── datadir.py        the sandbox_data folder
    ├── proxy.py          starts, checks and stops mitmproxy
    ├── stream_addon.py   mitmproxy addon for streaming replies
    ├── sandbox.py        bwrap mounts and environment variables
    ├── capture.py        --network: captured networking with pasta
    ├── allowlist.py      --allow: block everything that is not listed
    ├── token_addon.py    gives the mitmweb UI a token chosen by the launcher
    ├── gui.py            --gui: windows on your desktop through Xpra
    ├── mounts.py         checks --ro-mount and --path
    ├── chrome_wrapper.sh how google-chrome and chromium start inside the sandbox
    ├── bridge.py         network bridge, host and sandbox sides
    ├── net.py            port helpers
    └── errors.py         shared error type
```

### Module dependencies

| Module | Imports from the package |
|---|---|
| `oc-sandbox.py` | `cli` |
| `cli` | `allowlist`, `bridge`, `capture`, `configsync`, `datadir`, `errors`, `gui`, `mounts`, `net`, `proxy`, `sandbox` |
| `gui` | `bridge`, `errors`, `mounts` (and copies `chrome_wrapper.sh`) |
| `mounts` | `errors` |
| `capture` | `errors` |
| `configsync` | `config`, `errors` |
| `datadir` | `errors` |
| `config` | `errors`, `net` |
| `proxy` | `allowlist`, `errors`, `net`, `token_addon` (and passes the paths of the three addons to mitmproxy) |
| `sandbox` | `bridge` (its constants), `capture`, `errors` (and mounts `bridge.py` into the sandbox) |
| `net` | `errors` |
| `allowlist`, `bridge`, `errors`, `stream_addon`, `token_addon` | none |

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
| Host, `--network` only | `pasta` (package `passt`), read and write access to `/dev/net/tun`, and a user other than root |
| Sandbox | `python3` in `/usr/local/bin`, `/usr/bin` or `/bin` |

Only the Python standard library is used.

### Usage

```
oc-sandbox.py [options] [PROJECT_DIR]
```

`PROJECT_DIR` defaults to the current directory. Its parent folder must be writable, because the data folder is created there.

| Option | Default | Meaning |
|---|---|---|
| `--web` | on | Run `mitmweb`, which has a browser UI |
| `--no-ui` | off | Run `mitmdump`: log and flow file only. Cannot be combined with `--web` |
| `--network` | off | Allow direct internet and LAN access, and record it all. See [network capture](#network-capture) |
| `--allow FILE` | none | Block everything except the URLs in FILE. Not with `--network`. See [allow list](#allow-list) |
| `--port PORT` | `8085` | Forward proxy port |
| `--web-port PORT` | `8081` | mitmweb UI port |
| `--config FILE` | none | An extra opencode config, merged into the sandbox's `opencode.jsonc`. See [opencode config](#opencode-config) |
| `--bluetooth` | off | Expose the system D-Bus so that BlueZ tools work |
| `--ro-mount SRC[:DEST]` | none | Make a host folder or file visible, read-only, inside the sandbox. Repeatable. See [tools and ports](#tools-and-ports-for-other-programs) |
| `--path DIR` | none | Add DIR (a path **inside** the sandbox) to `PATH`. Repeatable |
| `--expose PORT` | none | Make a server on `PORT` inside the sandbox reachable at `127.0.0.1` on the host. Repeatable |
| `--gui` | off | Show the windows of programs run in the sandbox on your desktop, using Xpra. See [GUI](#gui-and-chrome) |
| `-h`, `--help` | | Show help |

Examples:

```bash
./oc-sandbox.py root_folder/environment_data/my_project
./oc-sandbox.py --no-ui root_folder/environment_data/my_project
./oc-sandbox.py --network --port 9000 --web-port 9001 .
./oc-sandbox.py --config ~/.config/opencode/opencode.jsonc .
```

Inside the shell, type `opencode`. Your host's `~/.opencode/bin/opencode` is mounted read-only at `/home/sandbox/.opencode/bin/opencode`, and that directory is first in `PATH`. Automatic updates are disabled inside the sandbox, so update opencode on the host.

### Data folder

All persistent data is stored in `sandbox_data/`, next to the project:

```
root_folder/
└── environment_data/
    ├── my_project/              PROJECT_DIR
    └── sandbox_data/            created automatically, mode 0700
        ├── .gitignore           ignores everything in this folder
        ├── home/                home directory inside the sandbox
        │   └── .config/opencode/    the config opencode uses in the sandbox
        ├── flows/               flows-<date>-<time>-<pid>.mitm
        ├── logs/                proxy-<date>-<time>-<pid>.log
        ├── captures/            capture-<date>-<time>-<pid>.pcap (--network only)
        ├── config-state.json    real URLs behind the proxy URLs, and what was copied
        ├── config-backup/       sandbox config files saved before being overwritten
        ├── .lock                prevents two runs sharing this folder
        └── mitmproxy/           CA certificate and private key, mitmproxy settings
```

- The location is always the parent of the **resolved** project path. If the project is a symlink, the data goes next to the real folder.
- Projects in the same `environment_data` folder share one `sandbox_data`, including the sandbox home and opencode sessions.
- opencode's settings, sessions and caches live under `home/`.
- Only `home/` and the public CA certificate (read-only) are visible inside the sandbox.
- **One sandbox at a time** per `sandbox_data` folder, because runs would share the config files.

Not stored here, because they are not run data:

| Item | Location |
|---|---|
| Proxy sockets and the generated `resolv.conf` | Temporary folder under `XDG_RUNTIME_DIR`, removed on exit. Socket paths have a short length limit |
| The sandbox's `/tmp` and `/run/user/1000` | In memory, discarded on exit |
| opencode binary | `~/.opencode/bin/opencode` |
| A `--config` file | Wherever you keep it |
| This tool | Its own folder |

### opencode config

The config is set up with plain files. No config environment variables are used.

On every start:

1. These files in your host home are read, if they exist:
   - `~/.config/opencode/config.json`, `opencode.json`, `opencode.jsonc` (`XDG_CONFIG_HOME` replaces `~/.config` if set)
   - `~/.opencode/opencode.json`, `opencode.jsonc`
2. They are written to `sandbox_data/home/.config/opencode/`, under the same file names. If the same name exists in both places, the two are merged into one file (`~/.opencode` wins). A `--config` file goes into `opencode.jsonc`, which opencode loads last.
3. Every provider `baseURL` in the sandbox's three global config files is changed to a local proxy URL.

How each sandbox file is treated:

| Situation | Result |
|---|---|
| You have a source file with that name | Overwritten from your file. **Edit your original, not the copy** |
| ...and the sandbox copy had been changed, or was not made by this tool | The old file is first saved in `sandbox_data/config-backup/` |
| It was a copy, and your source file is now gone | Removed (saved first if it had been changed) |
| It exists only in the sandbox | Kept; only its `baseURL`s are edited |

A single source file is copied as text, so comments and formatting stay. A `$schema` line is added if missing, because opencode would otherwise add it itself. A merged file is rewritten as plain JSON, without comments.

A file that exists only in the sandbox still takes part in opencode's own merge. In particular, a sandbox-only `opencode.jsonc` wins over a copied `opencode.json`. Look for `config: editing sandbox ...` in the startup output.

**Project configs are not edited.** A `baseURL` in `<project>/opencode.json(c)`, `<project>/.opencode/` or the sandbox's `~/.opencode/` overrides the global one, and you get a warning:

- A LAN or internet address still goes through the forward proxy (tested with a LAN-style address), provided the program honours the proxy variables.
- A `localhost` or `127.0.0.1` address does **not** reach your host, in either mode.

Other limitations:

- Only the JSON and JSONC files are copied. Agent, command, plugin and skill folders, `AGENTS.md` and logins stored by `opencode auth` are not.
- `{env:...}` and `{file:...}` references, and relative paths, may not work inside the sandbox. You get a warning for `{env:` and `{file:`.
- **API keys and tokens in your config are stored in the sandbox home** and are readable inside the sandbox.

#### First run with existing data

A new `home/` is empty. To reuse an earlier sandbox home, copy it once before starting:

```bash
mkdir -p environment_data/sandbox_data/home
cp -a /path/to/old/sandbox-home/. environment_data/sandbox_data/home/
chmod 700 environment_data/sandbox_data
```

### Tools and ports for other programs

The sandbox is meant to run more than opencode, for example a web UI for coding agents run from a source checkout.

```bash
./oc-sandbox.py --expose 3773 \
    --ro-mount ~/src/t3code \
    --ro-mount ~/.bun --path ~/.bun/bin \
    root_folder/environment_data/my_project
```

| Option | Effect |
|---|---|
| `--ro-mount SRC` | `SRC` appears inside at the same path, read-only. `SRC:DEST` puts it at `DEST`. The sandbox can read it but not change it |
| `--path DIR` | `DIR`, as seen from inside, is put first in `PATH`. Use it for the `bin` folder of a mounted toolchain |
| `--expose PORT` | A server listening on `127.0.0.1:PORT` inside is reachable from the host. The host port is `PORT`, or the next free one if it is taken. The summary prints the address |

Inside the shell, start the program yourself. Its settings and state go to the sandbox home (`sandbox_data/home`), so nothing is read from or written to the host's configuration.

Rules and limits:

- `--ro-mount` refuses your home folder (or a folder that contains it), the sandbox data folder, your runtime folder (`XDG_RUNTIME_DIR`), and destinations such as `/`, `/workspace`, `/proc`, `/dev` and `/run`. Mount the folders you need, not their parents.
- Read-only means a program that writes into its own folder (caches, build output, state) fails. Point it at a writable place, such as the sandbox home or `/tmp`, if it has an option for that.
- Everything mounted is readable by the agent. Do not mount folders with secrets.
- The exposed port is open to every user of the host while the sandbox runs. A program inside the sandbox serves what the browser shows, so treat that page like any website.
- `--expose` works in both network modes. Programs in the sandbox still reach the network only through the proxy (or, with `--network`, directly and recorded).

### GUI and Chrome

`--gui` starts an [Xpra](https://xpra.org) server **inside** the sandbox, with its own X display, and attaches an Xpra client to it on your desktop. Programs started in the sandbox shell open as ordinary windows on your desktop.

```bash
./oc-sandbox.py --gui root_folder/environment_data/my_project
# inside the sandbox shell
google-chrome https://example.com &
```

Why Xpra: sharing your X session would let any program in the sandbox read your keyboard and screen. With Xpra the sandbox only has its own display, and the clipboard, file transfer, printing, notifications, audio and webcam are switched off on both sides.

What you get:

- `DISPLAY` is set inside. Your own display, `WAYLAND_DISPLAY` and `/tmp/.X11-unix` are not visible.
- `google-chrome`, `google-chrome-stable`, `chromium` and `chromium-browser` run [a wrapper](#418-ocsandboxchrome_wrappersh) around your installed browser. The profile lives in the sandbox home. Its traffic goes through the proxy, and so is recorded, and is limited by `--allow`.
- The browser's own folder is mounted read-only when it is outside `/usr`, as for the Google Chrome package in `/opt/google/chrome`.
- The Xpra client's output goes to `sandbox_data/logs/xpra-client-*.log`, and the server's to `sandbox_data/home/.xpra-server.log`.
- To reconnect after closing the client: `xpra attach socket:<path>`, printed in the summary.

Needs `xpra` (with its X11 server part) and `Xvfb` on the host, and a graphical session. Snap-packaged browsers are not supported, because snap does not run inside another sandbox.

### Allow list

`--allow FILE` limits the sandbox to the URLs listed in FILE. Everything else gets `403 Forbidden`.

```bash
./oc-sandbox.py --allow environment_data/sandbox_data/allowlist.txt environment_data/my_project
```

```
# allowlist.txt: one rule per line
http://192.168.0.103:8080/v1       # the LLM server (must be listed)
https://github.com/my-org          # only https, only this path and below
pypi.org                           # http and https, any path
files.pythonhosted.org
*.example.com                      # subdomains only, not example.com itself
10.0.0.5:3000                      # only this port
```

| Rule part | If given | If left out |
|---|---|---|
| Scheme | only `http` or `https` | both |
| Host | exact name, or `*.` followed by a domain | required |
| Port | only that port | 80 for http, 443 for https |
| Path | that path and everything below it | any path |

How it is enforced:

- **LLM servers are not added automatically.** The sandbox can write configs, so a config is not trusted to widen the list. You get a warning for an unlisted provider server.
- Matching uses the real server address, not the local reverse proxy address.
- Requests whose `Host` header differs from the server are blocked.
- Under a path rule, paths containing `.` or `..` segments (also encoded) or backslashes are blocked.
- Only HTTP, HTTPS and WebSocket upgrades pass. Other protocols, such as SSH, are blocked even to a listed server.
- A redirect to an unlisted URL is blocked when the client follows it.
- Connections to an `https` server are opened when its host and port are listed; the path is checked on each request.
- A listed WebSocket address is checked when the connection opens, not per message.
- At startup the tool sends a test request that must be blocked. If it is not, the sandbox does not start.
- The file must be outside the project and the sandbox home. It is read at startup, so restart after editing it.

The list limits destinations, not content: data can still be sent **to** a listed server, so list only what you need, with paths where possible. `--bluetooth` is not covered.

`--network` cannot be combined with `--allow`, because direct traffic cannot be filtered by URL.

To see what was blocked:

```bash
grep BLOCKED sandbox_data/logs/proxy-*.log
mitmdump --set confdir=sandbox_data/mitmproxy -n -r FLOWFILE '~hs x-oc-blocked'
```

Blocked `https` tunnels appear only in the log.

### Host environment variables

| Variable | Effect |
|---|---|
| `XDG_RUNTIME_DIR` | Required. Temporary proxy sockets are created under it |
| `XDG_CONFIG_HOME` | Where your own global opencode config is searched. Default: `~/.config` |
| `TERM` | Copied into the sandbox. Default: `xterm-256color` |
| `HOME` | Used to find `~/.opencode/bin/opencode` and your own opencode config |

Other host variables are not passed into the sandbox.

### Output files

| File | Contents |
|---|---|
| `sandbox_data/logs/proxy-<date>-<time>-<pid>.log` | Output of mitmproxy |
| `sandbox_data/flows/flows-<date>-<time>-<pid>.mitm` | Captured traffic in mitmproxy's flow format |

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

```
 SANDBOX (own network namespace)             HOST

 opencode, programs ──► bridge ──► unix sockets ──► mitmproxy     ──► flow file
 using the proxy

 anything else      ──► network interface ───────► pasta ─────────► internet, LAN
                                                     │
                                                     └──► pcap file
```

The proxy path is the same as in the default mode. In addition, the sandbox has a network interface provided by [pasta](https://passt.top/), so programs that ignore the proxy settings can connect directly, and are recorded.

### Network capture

| Traffic | Recorded in | Readable |
|---|---|---|
| Through the proxy | flow file | Decrypted requests and replies |
| Direct, unencrypted (such as HTTP, DNS) | pcap file | Full content |
| Direct, encrypted (such as HTTPS, SSH) | pcap file | Addresses, ports, sizes and timing; content stays encrypted |
| Between programs inside the sandbox | not recorded | |
| Bluetooth D-Bus (`--bluetooth`) | not recorded | Not network traffic, but system services reached this way can act outside the capture |

Traffic from the sandbox to the proxy itself uses the sandbox's loopback interface, so it appears only in the flow file, not in the pcap.

Differences from sharing the host network:

- Services on the host's `localhost` cannot be reached directly. The forward proxy can still reach them.
- Ports opened inside the sandbox, for example by a development server, are not reachable from the host.
- The sandbox cannot connect to your host's own network address directly, because it has a copy of that address.
- DNS queries go to `169.254.1.1`, which pasta forwards to your host's resolver.
- pasta may print messages in the terminal, when the sandbox starts or while it runs. They are not saved to a file.

pasta and AppArmor: newer Debian and Ubuntu packages confine pasta. Its profile lets it write files in your home directory, but not read them there. So:

- pasta writes only the capture file. `--log-file` is not used, because pasta opens its log for reading and writing, which the profile refuses.
- `sandbox_data` (and so the project) must be under your home directory, or under `/tmp`, after symlinks are resolved.

Reading a capture, with Wireshark or `tcpdump`:

```bash
PCAP=$(ls -t sandbox_data/captures/*.pcap | head -1)
wireshark "$PCAP"
tcpdump -n -r "$PCAP"                      # every packet
tcpdump -n -r "$PCAP" 'port 53'            # DNS lookups
tcpdump -n -r "$PCAP" 'tcp[tcpflags] & (tcp-syn|tcp-ack) == tcp-syn'   # new IPv4 TCP connections
tcpdump -n -A -r "$PCAP" 'tcp port 80'     # unencrypted HTTP content
```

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
| 4 | `datadir.resolve_project`, `cli.resolve_extra_config`, `datadir.DataDir` | Resolve paths, create and lock the data folder |
| 5 | `configsync.sync_config` | Copy the config into the sandbox home and edit its `baseURL`s |
| 6 | `DataDir.new_run_files` | Set a private umask and choose file names |
| 7 | `cli.run` | Create a temporary directory under `XDG_RUNTIME_DIR` |
| 8 | `proxy.Proxy.running` | Start mitmproxy and wait until it is ready |
| 9 | `bridge.start_host_bridge`, `capture.write_resolv_conf` | Create unix sockets; with `--network`, prepare DNS |
| 10 | `sandbox.bwrap_command` | Build the `bwrap` command |
| 11 | `cli.print_summary` | Print proxy address, UI URL and log paths |
| 12 | `cli.run` | Restore your umask, run `bwrap` and wait |
| 13 | context managers | Stop mitmproxy, then delete the temporary directory |

---

## 4. File reference

### 4.1 `oc-sandbox.py`

The executable you run. It imports `main` from `ocsandbox.cli` and exits with its return value.

It also stops Python writing `__pycache__` folders.

Python puts the script's real directory on its import path, following symlinks, so a symlink to this file from a directory in `PATH` works. The `ocsandbox/` folder must stay next to the real file.

---

### 4.2 `ocsandbox/__init__.py`

Marks `ocsandbox` as a Python package. Contains only a docstring.

---

### 4.3 `ocsandbox/cli.py`

Handles the command line and coordinates the other modules. It holds the order of operations and little else.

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

#### `resolve_extra_config(args)`

Returns the `--config` file as an absolute `Path`, or `None` if the option was not given. Raises `SandboxError` if the file does not exist.

#### `resolve_allow_file(args, project, data)`

Returns `(path, rules)` for `--allow`, or `(None, None)`. Raises `SandboxError` if the file is inside the project or sandbox home, cannot be read, or has an invalid rule.

#### `warn_about_blocked_providers(rules, reverse)`

Warns if the list is empty, and for each provider server whose host and port are not listed. Path rules are not checked here.

#### `print_summary(proxy, data, capture, exposed=None, gui_socket=None)`

Prints the proxy program and port, the web UI URL (web mode), the data folder, the log and flow paths, and the pcap path with `--network`. Also the allow list, each exposed port (`exposed` maps sandbox port to host port) and, with `--gui`, the command to reconnect.

#### `run(args)`

The main sequence (steps 3 to 13 above). Returns the shell's exit code, converting a death by signal N into `128 + N`.

Points to preserve if you edit it:

- The umask is set to `077` before log files and sockets are created, then **restored before the sandbox starts**, so files you create inside it get your normal permissions.
- The lock is taken before the config files are touched, and held until the sandbox has been cleaned up.
- `proxy.running()` is nested inside the temporary directory block, so the proxy stops before the directory is removed.
- A `Capture` object is how `--network` mode is signalled to `sandbox.py`. The bridge runs in both modes.
- Port numbers given with `--port` and `--web-port` are reserved, so no reverse proxy takes them. The web port is reserved even with `--no-ui`.

#### `_terminate(signum, frame)`

Signal handler that raises `SystemExit(128 + signum)`. Turning the signal into an exception lets the `with` and `finally` blocks clean up.

#### `main(argv=None)`

Parses arguments, installs the handlers for SIGTERM and SIGHUP, and calls `run`. `SandboxError`, `RuntimeError` and `OSError` become an `Error:` message and exit code 1. `KeyboardInterrupt` becomes 130.

---

### 4.4 `ocsandbox/config.py`

Parses opencode configs and edits provider URLs. It does not decide which files are used; that is `configsync.py`.

#### Constants

| Name | Meaning |
|---|---|
| `REVERSE_BASE_PORT` | `8090`, the first port tried for reverse proxies |
| `SCHEMA_URL` | Value of the `$schema` line added to copies |
| `CONFIG_NAMES` | `opencode.json`, `opencode.jsonc` |
| `GLOBAL_NAMES` | `config.json` plus `CONFIG_NAMES`, in opencode's loading order |
| `CONCAT_KEYS` | `plugin`, `instructions`: lists that are appended, not replaced |
| `ATOMIC_KEYS` | `permission`: never mixed between two files |
| `STRING` | Pattern for a quoted JSON string |
| `JSONC_COMMENT` | Matches strings, `//` comments and `/* */` comments |
| `JSONC_TRAILING_COMMA` | Matches strings and commas that precede `}` or `]` |
| `BASE_URL` | Matches a `"baseURL": "..."` pair, skipping other strings and comments |
| `OPENING_BRACE` | Matches the first `{` that is not in a comment |

The expressions match strings first and leave them unchanged. This keeps the `//` in `"http://..."` from being treated as a comment.

#### `warn(message)`

Prints `Warning: ...` to standard error.

#### `parse_jsonc(text, source)`

Removes comments and trailing commas and parses the text. Empty text gives `{}`. Raises `SandboxError`, naming `source`, if it is not valid or not a JSON object.

#### `read_text(path)`

Reads a file as UTF-8 (a byte order mark is accepted). Raises `SandboxError` if it cannot.

#### `base_urls(config, source)`

Returns `{provider name: baseURL}`, read from `provider.<name>.options.baseURL`.

#### `replace_base_urls(text, replacements)`

Replaces `baseURL` values in the text according to `{old URL: new URL}`. Everything else, including comments, is untouched.

#### `add_schema(text, source)`

Returns the text with a `$schema` line added if it has none.

#### `merge(base, higher)`

Returns two configs merged, with `higher` winning. Objects are merged key by key, `CONCAT_KEYS` lists are appended, `ATOMIC_KEYS` and everything else are replaced.

#### `split_url(url)`

Returns the parsed URL, or `None` if it cannot be proxied:

- it is not a string
- it contains `{`, as in `{env:NAME}` substitutions
- its scheme is not `http` or `https`
- it has no host name
- it embeds a user name or password (`user@host`)

#### class `ReverseProxies`

`ReverseProxies(reserved_ports)` hands out one local port per upstream *origin* (scheme, host and port). `ports` is `{origin: local port}`, which `proxy.py` uses.

##### `local_url(url)`

Returns the local URL standing for `url`, or `None` if it cannot be proxied. The scheme becomes `http`, the host becomes `127.0.0.1:<port>`, and path and query are kept. mitmproxy makes the real upstream connection, using HTTPS if the original did.

```
http://192.168.0.103:8080/v1   ->   http://127.0.0.1:8090/v1
```

A URL that cannot be proxied produces a warning and is left as it was.

---

### 4.5 `ocsandbox/proxy.py`

Manages the mitmproxy process.

#### Constants

| Name | Value |
|---|---|
| `STREAM_ADDON` | Path of `stream_addon.py` beside this file |
| `ALLOW_ADDON` | Path of `allowlist.py` beside this file |
| `TOKEN_ADDON` | Path of `token_addon.py` beside this file |

#### class `Proxy`

`Proxy(web, port, web_port, reverse, confdir, log_file, flow_file, allow_file=None)`

| Argument / attribute | Meaning |
|---|---|
| `web` | `True` for `mitmweb`, `False` for `mitmdump` |
| `port` | Forward proxy port |
| `web_port` | UI port (used only in web mode) |
| `reverse` | `{upstream origin: local port}` |
| `confdir` | mitmproxy's configuration folder, `sandbox_data/mitmproxy` |
| `allow_file` | The `--allow` file, or `None` |
| `log_file`, `flow_file` | Output paths |
| `program` | `"mitmweb"` or `"mitmdump"`, derived from `web` |

##### `ports` (property)

The forward port followed by all reverse ports: everything the sandbox must reach. The web UI port is not included.

##### `ca_cert` (property)

`<confdir>/mitmproxy-ca-cert.pem`, the public certificate.

##### `command()`

Builds the argument list:

| Argument | Purpose |
|---|---|
| `--mode regular@127.0.0.1:PORT` | Forward proxy |
| `--mode reverse:ORIGIN@127.0.0.1:PORT` | One per upstream |
| `--set confdir=...` | Keep certificates in the data folder instead of `~/.mitmproxy` |
| `-s stream_addon.py` | Enable streaming of replies |
| `-w FLOWFILE` | Save captured traffic |
| `--set store_streamed_bodies=true` | Keep streamed bodies so they can be inspected |
| `--set connection_strategy=lazy` | Connect upstream only when a request needs it, so the proxy starts even if the LLM server is down |
| `-s token_addon.py` | Use the launcher's token for the UI (web only) |
| `-s allowlist.py`, `--set rawtcp=false` | Enforce the allow list; pass HTTP only (`--allow`) |
| `--set web_host=127.0.0.1` | UI reachable from this machine only (web mode) |
| `--set web_port=...` | UI port (web mode) |
| `--set web_open_browser=false` | Do not open a browser (web mode) |

##### `running()`

A context manager. On entry it starts mitmproxy and waits until it is ready. On exit, including after an error, it stops it.

- Standard input is closed, and all output goes to the log file, so nothing writes over the terminal.
- `start_new_session=True` keeps Ctrl-C in your terminal from reaching the proxy.
- `PYTHONUNBUFFERED=1` makes log lines appear immediately.
- `PYTHONDONTWRITEBYTECODE=1` avoids `__pycache__` folders next to the addon.
- During cleanup SIGINT, SIGTERM and SIGHUP are ignored, so a second signal cannot interrupt it.

##### `_environment()`

The environment for mitmproxy. Sets `OC_ALLOWLIST` when there is an allow list, and `OC_WEB_TOKEN` for the web UI.

##### `_blocks_unlisted()`

Sends a request for an unlisted address through the forward proxy and returns `True` only if the addon blocked it. If not, startup fails.

##### `web_url()`

Returns `http://127.0.0.1:<web_port>/?token=<web_token>`. `web_token` is a random value created for each run, so nothing is read from the log. mitmproxy versions without a login ignore it.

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
| `SANDBOX_OPENCODE_DIR` | `/home/sandbox/.opencode/bin` | First entry of `PATH` inside |
| `SANDBOX_OPENCODE` | `/home/sandbox/.opencode/bin/opencode` | opencode binary inside |

#### dataclass `SandboxSettings`

All inputs needed to build the command.

| Field | Type | Meaning |
|---|---|---|
| `project` | `Path` | Mounted at `/workspace` |
| `home` | `Path` | `sandbox_data/home`, mounted at `/home/sandbox` |
| `ca_cert` | `Path` | mitmproxy's public certificate |
| `proxy_port` | `int` | Forward proxy port |
| `ports` | `list` | All ports to bridge |
| `socket_dir` | `Path` | Directory with the proxy sockets |
| `capture` | `Capture` or `None` | Set for `--network` |
| `bluetooth` | `bool` | Expose the system D-Bus |
| `mounts` | `list` | `(host source, sandbox path)` pairs, mounted read-only |
| `extra_path` | `list` | Directories put first in `PATH` |
| `exposed` | `list` | Sandbox ports to make reachable from the host |
| `out_dir` | `Path` or `None` | The one writable folder, for sockets made inside. Set with `--expose` or `--gui` |
| `gui_command` | `list` or `None` | The command that starts the Xpra server. Passed in `OC_GUI_COMMAND` |
| `bin_dir` | `Path` or `None` | The browser wrappers, mounted at `/run/oc-bin` and first in `PATH` |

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
| `OPENCODE_DISABLE_AUTOUPDATE` | `1` | The binary is mounted read-only |

`bwrap_command` also adds `DBUS_SYSTEM_BUS_ADDRESS` (with `--bluetooth`). The config is not passed through the environment.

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
| `--unshare-net` | Network with no way out (default mode only; with `--network`, pasta provides the network) |
| `--uid`, `--gid` | Your user and group (`--network` only, because pasta starts `bwrap` as root of its namespace) |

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
| `/run/oc-proxy` | socket directory | read-only mount; sockets remain connectable | always |
| `/run/oc-bridge.py` | `bridge.py` | read-only | always |
| target of `/etc/resolv.conf` | generated `resolv.conf` | read-only | `--network` |
| `/run/dbus/system_bus_socket` | same host path | read-only mount; socket remains connectable | `--bluetooth` |

The final command inside the sandbox is:

```
python3 -I /run/oc-bridge.py /run/oc-proxy PORT...
```

With `--network`, the whole `bwrap` command is wrapped by `capture.pasta_command`. `SandboxError` is raised if no `python3` is found in `SANDBOX_PATH`.

---

### 4.8 `ocsandbox/bridge.py`

Connects the sandbox, which has its own network namespace in both modes, to mitmproxy. A network namespace blocks TCP to the host, but a unix socket shared through the filesystem still works:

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

#### Constants

| Name | Value | Meaning |
|---|---|---|
| `SANDBOX_OUT` | `/run/oc-out` | The one writable folder in the sandbox. It holds sockets the sandbox makes |
| `GUI_DISPLAY` | `:100` | The display of the Xpra server |
| `GUI_COMMAND_VARIABLE` | `OC_GUI_COMMAND` | Holds the Xpra server command, as JSON |

##### `out_socket(name)`

The path `/run/oc-out/<name>.sock`, as seen from inside.

#### Host side

##### `forward_into_sandbox(out_dir, name)`

Returns a connection handler that forwards to a socket the sandbox made. The sandbox can swap that socket for a link to any socket you can reach, such as your session bus. A server reports the name it was bound to, so after connecting the handler checks that name is `/run/oc-out/<name>.sock` and sends nothing otherwise. Tested by replacing the sockets with links to a host socket: it was connected to, and received no data.

##### `start_host_bridge(socket_dir, ports, forwards=(), out_dir=None)`

Creates `<socket_dir>/<port>.sock` (mode `0600`) for each port and forwards it to `127.0.0.1:<port>`. `forwards` adds listeners that go into the sandbox: a list of `(listen, name)`, where `listen` is `("tcp", port)` on `127.0.0.1` or `("unix", path)` (mode `0600`), and `name` is a socket in `out_dir` handled by `forward_into_sandbox`. The work runs on an `asyncio` loop in a daemon thread, which ends with the program. The function returns once all sockets exist. Raises `RuntimeError` if that fails or takes more than 5 seconds.

Linux limits a unix socket path to 107 characters, so a very long `XDG_RUNTIME_DIR` fails here.

#### Sandbox side

##### `serve_sandbox_side(socket_dir, listeners, exposed=())`

`listeners` is a list of `(port, listening socket)`. Forwards each to the matching unix socket. For each port in `exposed` it also makes `/run/oc-out/expose-<port>.sock` (mode `0600`), which forwards to `127.0.0.1:<port>` inside. Runs until the process is killed.

##### `start_gui(command)`

Starts the Xpra server (`command`) in a child that ignores SIGINT, with `XPRA_SYSTEM_CONF_DIRS` pointing nowhere, so the distribution's default session program does not start. Waits up to 30 seconds for the display socket and for `/run/oc-out/xpra.sock`, waits one more second, then creates `/run/oc-out/gui-ready`, which tells the host to attach. Returns the display name, or `None` after printing a message that names `~/.xpra-server.log`.

##### `sandbox_main(socket_dir, ports, exposed=())`

1. Binds and listens on `127.0.0.1:<port>` for every port. Doing this first means the ports are ready before the shell starts.
2. Forks.
3. **Child:** ignores SIGINT, redirects input and output to `/dev/null`, and serves the bridge. It ends when the sandbox is torn down.
4. **Parent:** if `OC_GUI_COMMAND` is set, removes it and calls `start_gui`, setting `DISPLAY` when it worked. Then closes its copies of the sockets, restores the default SIGPIPE and SIGXFSZ behaviour (Python ignores them, and the shell would inherit that), removes `LC_CTYPE` (Python may add it), and replaces itself with `/bin/bash`.

##### Script entry

```
bridge.py SOCKET_DIR PORT [PORT ...] [--expose PORT [PORT ...]]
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

### 4.11 `ocsandbox/datadir.py`

Decides where persistent data goes. See [Data folder](#data-folder).

#### Constant

| Name | Value |
|---|---|
| `DATA_DIR_NAME` | `sandbox_data` |

#### class `DataDir`

`DataDir(project)` takes the resolved project path and sets these paths without creating anything:

| Attribute | Path |
|---|---|
| `root` | `<project parent>/sandbox_data` |
| `home` | `<root>/home` |
| `flows` | `<root>/flows` |
| `logs` | `<root>/logs` |
| `captures` | `<root>/captures` |
| `mitmproxy` | `<root>/mitmproxy` |
| `config_state` | `<root>/config-state.json` |
| `config_backups` | `<root>/config-backup` |

It raises `SandboxError` if the project is inside a folder named `sandbox_data`, or contains one directly or one level down. Either would let the sandbox read the data.

##### `create()`

Creates missing folders (new ones with mode `0700`) and a `.gitignore` containing `*`. Existing files and permissions are left alone.

##### `lock()`

A context manager holding an exclusive lock on `<root>/.lock`. Raises `SandboxError` if another run holds it.

##### `new_run_files()`

Returns the paths `(proxy log, flow file, pcap file)`. The names include a timestamp and process ID, so runs do not overwrite each other.

#### `resolve_project(text)`

Returns the project as an absolute path with symlinks resolved. Raises `SandboxError` if it is not a directory.

---

### 4.12 `ocsandbox/configsync.py`

Writes the config into `sandbox_data/home/.config/opencode/`. The rules are in [opencode config](#opencode-config).

The sandbox can write to that folder, so nothing in it is trusted. Without care, a symlink placed there could make the tool read or overwrite files on your host. Folders and files are therefore opened relative to directory handles, with symlinks refused.

#### Safe file access

##### `open_config_dir(home)`

A context manager that opens `<home>/.config/opencode`, creating missing folders, and yields a directory handle. Refuses symlinks.

##### `read_file(dir_fd, name)`

Returns the text of a file in that folder, or `None` if it does not exist. Refuses symlinks and anything that is not a regular file.

##### `write_file(dir_fd, name, text)`

Writes a new temporary file (mode `0600`) and moves it over `name` in one step.

#### State and backups

##### `load_state(path)`

Reads `config-state.json`, which has two parts:

| Key | Contents |
|---|---|
| `originals` | `{provider: {local URL: real URL}}`, so that a file edited earlier can be pointed at a new port |
| `written` | `{file name: fingerprint}` for files copied from your config |

##### `save_state(path, state)`

Replaces the state file in one step. It is saved before the config files change, so real URLs are not lost if a run is interrupted. **Do not delete this file** while sandbox-only config files contain proxy URLs.

##### `digest(text)`

SHA-256 fingerprint, used to detect changes to a copy.

##### `back_up(directory, name, text)`

Saves old content as `config-backup/<name>.<date>-<time>-<pid>` (mode `0600`).

#### Sources and entry point

##### `host_sources(user_home, extra=None)`

Returns, for each sandbox file name, the list of your files that go into it.

##### `render(paths)`

Returns the text for one sandbox file: an exact copy of a single source, or merged JSON for several. Warns about `{env:` and `{file:`.

##### `warn_about_overrides(sandbox_home, project)`

Warns about `baseURL`s in configs that outrank the global one and are not edited.

##### `sync_config(data, user_home, project, extra, reserved_ports)`

Does the whole job: gathers sources, copies and edits, saves state, makes backups, removes old copies and a `host-config.json` left by an earlier version, and prints what it did. All files are checked before any is overwritten. Returns `{upstream origin: local port}`.

---

### 4.13 `ocsandbox/capture.py`

Provides captured networking for `--network`. See [network capture](#network-capture).

#### Constants

| Name | Value | Meaning |
|---|---|---|
| `TUN_DEVICE` | `/dev/net/tun` | Needed by pasta |
| `RESOLV_CONF` | `/etc/resolv.conf` | Resolver settings |
| `DNS_ADDRESS` | `169.254.1.1` | DNS server seen by the sandbox |

#### dataclass `Capture`

| Field | Meaning |
|---|---|
| `pcap_file` | Where packets are written |
| `resolv_conf` | File mounted over the sandbox's resolver settings |

#### `check_capture_requirements()`

Raises `SandboxError` if `pasta` is missing, the user is root, or `/dev/net/tun` is not readable and writable.

#### `write_resolv_conf(directory)`

Writes a `resolv.conf` naming `DNS_ADDRESS`, keeping the host's `search`, `domain` and `options` lines.

#### `pasta_command(command, capture)`

Returns `command` wrapped in `pasta`:

| Option | Purpose |
|---|---|
| `--foreground` | Stay attached until the sandbox exits |
| `--quiet` | Limit messages |
| `--config-net` | Configure the network interface in the sandbox |
| `--tcp-ports none`, `--udp-ports none` | Do not expose sandbox ports on the host |
| `--tcp-ns none`, `--udp-ns none` | Do not forward host `localhost` ports into the sandbox |
| `--no-map-gw` | Do not map the gateway address to the host |
| `--dns-forward` | Forward DNS queries to the host's resolver |
| `--pcap` | Record all packets crossing the interface |

---

### 4.14 `ocsandbox/allowlist.py`

Enforces `--allow`. See [allow list](#allow-list). The launcher imports it to check the file; mitmproxy loads it as an addon. It must import only the standard library at module level.

#### Constants

| Name | Value | Meaning |
|---|---|---|
| `ENV_VARIABLE` | `OC_ALLOWLIST` | Tells the addon where the list is |
| `BLOCKED_HEADER` | `x-oc-blocked` | Marks replies made by the addon |
| `DEFAULT_PORTS` | http 80, https 443 | Used when a rule has no port |

#### Rules

| Name | Purpose |
|---|---|
| class `Rule` | `scheme`, `host`, `port`, `path` |
| `normalise_host(host)` | Lower case, without a trailing dot |
| `parse_rule(text)` | One line to a `Rule`; raises `ValueError` |
| `load_rules(path)` | All rules in a file; errors name the line |
| `host_matches(rule, host)` | Exact or wildcard host match |
| `port_matches(rule, scheme, port)` | Port match, applying defaults |
| `server_allowed(rules, host, port)` | May a connection to this server be opened? |
| `path_matches(rule, path)` | Path prefix match on whole segments, rejecting traversal |
| `url_allowed(rules, scheme, host, port, path)` | Full check of a request |
| `host_header_matches(value, host, port)` | Does a `Host` value name the destination? |

#### class `AllowList`

The addon. Any error during a check blocks the traffic.

| Hook | Checks |
|---|---|
| `http_connect` | Tunnel requests: host and port |
| `requestheaders` | Every request, before it is sent: URL and `Host` headers |
| `server_connect` | A final check before any connection to a server |
| `_block` | Logs `BLOCKED ...` and answers with 403 |

---

### 4.15 `ocsandbox/token_addon.py`

A mitmproxy addon that protects the web UI with the token the launcher chose. The launcher imports it for the variable name, so it imports mitmproxy only inside `load`.

| Name | Purpose |
|---|---|
| `ENV_VARIABLE` | `OC_WEB_TOKEN`, the variable holding the token |
| `load(_loader)` | Sets mitmweb's `web_password` option, if this version has it |

mitmweb logs a warning about a plaintext password, and its own "listening at" line then has no token. Use the `Web UI:` line printed by the launcher.

---

### 4.16 `ocsandbox/gui.py`

The host side of `--gui`. See [GUI and Chrome](#gui-and-chrome).

```
app in the sandbox -> Xpra server (own display) -> unix socket in /run/oc-out
    -> bridge on the host (checks the socket) -> a socket only you can reach
    -> xpra attach on your desktop
```

#### Constants

| Name | Meaning |
|---|---|
| `SOCKET_NAME` | `xpra`: the server's socket is `/run/oc-out/xpra.sock` |
| `READY_FILE` | `gui-ready`: created by the sandbox when the display works |
| `WRAPPER` | Path of `chrome_wrapper.sh` |
| `WRAPPER_NAMES` | `google-chrome`, `google-chrome-stable`, `chromium`, `chromium-browser` |
| `SERVER_OPTIONS` | Options for the server: no clipboard, file transfer, printing, audio, webcam, notifications or network listening; Xvfb as the display |
| `CLIENT_OPTIONS` | The same limits for the client on your desktop |

#### Functions

| Name | Purpose |
|---|---|
| `check_gui_requirements()` | Needs `xpra`, `Xvfb` and a graphical session; raises `SandboxError` |
| `supported(help_text, flag)` | Is the option in that Xpra's help text? |
| `_help(*arguments)` | The text of `xpra <arguments> --help`, used to see which options exist |
| `_options(options, help_text)` | `--flag=value` strings for the options in the list that the help text knows |
| `server_command()` | The `xpra start` command. Options this version does not know are left out. Raises `SandboxError` if it cannot start a server |
| `client_command(socket_path)` | The `xpra attach` command, filtered the same way |
| `browser_folders(already_mounted)` | The folder of an installed browser that is outside `/usr` and so is not in the sandbox |
| `write_wrappers(directory)` | Copies `chrome_wrapper.sh` under each name in `WRAPPER_NAMES` |

#### class `Attach`

Starts `xpra attach` on the host in a background thread, when the sandbox creates `gui-ready` (waiting up to 60 seconds), and writes its output to a log file. `start()` begins waiting and `close()` stops the client when the sandbox ends.

---

### 4.17 `ocsandbox/mounts.py`

Checks `--ro-mount` and `--path` before anything is started.

| Name | Purpose |
|---|---|
| `STANDARD_MOUNTS` | Folders the sandbox always gets: `/usr`, `/bin`, `/lib`, `/lib64`, `/etc` |
| `FORBIDDEN_DESTINATIONS`, `FORBIDDEN_PREFIXES` | Places inside the sandbox that cannot be replaced: `/`, `/workspace`, `/home/sandbox`, and anything under `/proc`, `/dev` and `/run` |
| `inside(path, folder)` | Is `path` the folder itself, or below it? |
| `parse_mount(spec, data_root, user_home, runtime_dir)` | `SRC` or `SRC:DEST` to `(resolved source, destination)`. Refuses a missing source, a relative destination, a forbidden destination, the data folder or the runtime folder (or anything containing or inside them), and your home folder or a folder that contains it |
| `parse_mounts(specs, ...)` | All specs, and refuses two mounts at one destination |
| `parse_path(directory)` | A `--path` value, which must be absolute |

---

### 4.18 `ocsandbox/chrome_wrapper.sh`

A shell script, copied as `google-chrome` and the other names into a folder mounted at `/run/oc-bin`, which is first in `PATH` with `--gui`. It finds the real browser (the next one in `PATH`) and starts it with:

| Setting | Why |
|---|---|
| `--no-sandbox` | Chrome's own sandbox cannot start inside bubblewrap |
| `--disable-gpu` | The sandbox has no GPU |
| `--proxy-server=$http_proxy` | The same mitmproxy as the rest of the sandbox |
| The proxy's CA | Added to `~/.pki/nssdb` with `certutil`. Without it, Chrome ignores certificate errors for that CA's public key fingerprint, using `openssl`. Without both, a warning is printed |
| `--password-store=basic`, `--no-first-run`, `--no-default-browser-check` | Avoid keyring and first-run prompts |

---

## 5. Security notes

The sandbox limits what an agent can touch. The proxy **records** traffic; it does not filter it.

### What is protected

- Your host home directory is not mounted, apart from the project and sandbox home you choose.
- The host runtime directory (session D-Bus, SSH agent, Wayland and audio sockets) is not shared.
- Only mitmproxy's public certificate is mounted, not its private key.
- Host environment variables are cleared.
- In the default mode there is no direct network connection.
- With `--network`, direct traffic is recorded by a process outside the sandbox, and the capture file is not visible inside.
- TLS certificate checking stays enabled.

### What to keep in mind

| Topic | Detail |
|---|---|
| Data folder | `sandbox_data/` holds the CA private key and captured secrets. Never open a folder containing it as the project. The tool refuses this for the folder itself and one level below, not deeper |
| Writable mounts | The project and sandbox home can be changed freely. Review changes before running them on the host |
| Location of this tool | **Keep `oc-sandbox/` outside the project and sandbox home.** Otherwise the agent can edit code that later runs on your host |
| Reach of the forward proxy | Without `--allow`, it will connect anywhere the host can, including your LAN, the internet and services on the host's `localhost`. Raw TCP through it is possible |
| mitmweb UI | Without `--allow`, also reachable through the forward proxy. It is protected by its token on recent mitmproxy versions; older ones may not require one. The token replaces any `web_password` in `sandbox_data/mitmproxy/config.yaml`, and is passed in the environment, not on the command line |
| Other local users | The proxy ports listen on `127.0.0.1` and can be used by other users of the same machine while it runs |
| `/etc` | Readable inside the sandbox, subject to normal file permissions |
| `--network` | The sandbox can connect directly to the internet and your LAN. This is recorded but **not blocked**, and encrypted traffic that bypasses the proxy is not decrypted |
| `--allow` | Limits where traffic goes, not what is sent to listed servers |
| Packet captures | Contain complete packets, including anything sent unencrypted. They grow with traffic and are never deleted automatically |
| `--bluetooth` | Exposes the whole system D-Bus, not only BlueZ. The read-only mount does not restrict messages sent over it |
| `--ro-mount` | Everything mounted is readable by the agent. Home folders, the data folder and the runtime folder are refused. Choose folders, not parents |
| `--expose` | The host port is open to every user of the machine. A malicious program in the sandbox can serve a page that tries to use your browser, so use a separate browser profile for it if the program is not trusted |
| `--gui` | The sandbox has its own display, not yours. Windows it opens can look like anything, including fake dialogs. The Xpra client on your desktop talks to a server the sandbox controls, so keep Xpra up to date. Clipboard and file transfer are switched off, so you cannot paste into or out of the sandbox |
| Chrome in the sandbox | Runs with `--no-sandbox`, because its own sandbox cannot start inside bubblewrap. The sandbox around it is what protects you. Sign-ins you make in it stay in the sandbox home |
| Your config | Keys and tokens in your opencode config are copied into the sandbox home, readable inside the sandbox, and stay there until the copy is replaced or removed |
| Config folder | The sandbox can write to its config folder. The tool never follows symlinks there, and overwrites copied files on the next start. Backups may also contain keys |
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
| `--gui needs 'xpra' ...` | Xpra or Xvfb is not installed | Install the `xpra` and `xvfb` packages (and the X11 part of xpra, if your distribution splits it) |
| `--gui needs a graphical session` | `DISPLAY` and `WAYLAND_DISPLAY` are not set | Run it from your desktop session |
| `oc-sandbox: the display did not start, see ...` | The Xpra server inside failed | Read `sandbox_data/home/.xpra-server.log` |
| `--gui` runs but no window appears | The client did not attach, or the program failed | Read `sandbox_data/logs/xpra-client-*.log`, or attach by hand with the command in the summary |
| `google-chrome: not installed` or a link that leads nowhere | The browser is outside the mounted folders | Add `--ro-mount` for its install folder |
| Chrome shows certificate errors | Neither `certutil` nor `openssl` is available inside | Install `libnss3-tools` on the host |
| Chrome shows a blank page or fails to load | `--allow` blocks it, or a site is not listed | `grep BLOCKED` in the proxy log, then add rules |
| `--ro-mount: '...' would expose ...` | The path contains or is inside a folder the sandbox must not see | Mount a narrower folder |
| `--expose`: the program is not reachable | It listens on another port, or on `0.0.0.0` only | Check the summary for the host port, and that the program listens on `127.0.0.1` or all addresses in the sandbox |
| A mounted program fails with `Read-only file system` | It writes inside its own folder | Give it a writable place for caches and output |
| `mitmproxy exited. Log (...)` | mitmproxy could not start | Read the log lines shown |
| `timed out waiting for port N` | Startup took more than 15 s | Check the log |
| `CA certificate not found at ...` | Certificate missing from `sandbox_data/mitmproxy` | Check the log and the folder's permissions |
| `'...' is inside a sandbox_data folder` | The project path goes through the data folder | Move the project |
| `'...' contains '.../sandbox_data', ...` | A folder above the project was passed | Pass the project folder itself |
| `cannot create the proxy sockets: AF_UNIX path too long` | Long `XDG_RUNTIME_DIR` | Use a shorter path |
| `cannot parse ...` | Syntax error in an opencode config | Fix the named file |
| `no provider baseURL found` | No config in your home or the sandbox home | Add one, or use `--config FILE` |
| `'...' is not a real folder` or `sandbox config '...' is not a regular file` | A symlink or special file in the sandbox's config folder | Check what created it, remove it and start again |
| `could not edit the baseURL values in ...` | Unusual layout, such as a comment between `"baseURL"` and its value | Move the comment |
| `another sandbox is already running with ...` | A second run on the same `sandbox_data` | Exit the first one |
| `... sets baseURL ... NOT changed to a proxy URL` | A project config overrides the provider | Remove that `baseURL` from the project config |
| A change made to the sandbox config disappeared | The file is a copy of yours | Edit your original. The old version is in `config-backup/` |
| `the sandbox needs python3 in ...` | Python installed elsewhere | Install a system `python3` |
| `bwrap: Can't find source path ...` | A mounted host path is missing | Create it or edit `sandbox.py` |
| `502 Bad Gateway` from a request | mitmproxy cannot reach the upstream server | Check the server address and that it is running |
| TLS error for an HTTPS upstream with a self-signed certificate | mitmproxy verifies upstream certificates | Have mitmproxy trust that certificate (option `ssl_verify_upstream_trusted_ca`) |
| `403 ... Blocked by the sandbox allow list` | The URL is not listed | Add a rule and restart |
| `cannot read allow list ...: line N` | Invalid rule | Fix that line |
| `the allow list '...' is inside '...'` | The sandbox could edit the file | Move it, for example to `sandbox_data/` |
| `the allow list is not being enforced` | The addon did not take effect | Check the log; do not work around it |
| `--allow cannot be used with --network` | Direct traffic cannot be filtered | Drop `--network` |
| `--network needs 'pasta' ...` | Package missing | Install `passt` |
| `--network cannot run as root` | Started with `sudo` or as root | Use your normal user |
| `--network needs read and write access to /dev/net/tun` | Device missing or restricted | Check that the `tun` kernel module is loaded and the device's permissions |
| `Couldn't open log file .../pasta-...log: Permission denied` | An older version of this tool passed `--log-file`, which pasta's AppArmor profile refuses | Update the tool |
| pasta cannot open the capture file | A security profile such as AppArmor restricts where pasta writes | Keep the project under your home directory |
| Other `Permission denied` with `--network` | Possibly another security profile rule | `sudo journalctl -k \| grep DENIED` shows what was refused |
| `--network`: a direct HTTPS request fails the certificate check | The CA variables point to the proxy certificate only | Let the program use the proxy, or point it to `/etc/ssl/certs/ca-certificates.crt` |
| `--network`: a service on the host cannot be reached | Host services are deliberately not forwarded | Reach it through the forward proxy, which can access the host's `localhost` |
| Ctrl-C at the shell prompt closes the sandbox | Likely a consequence of `--new-session` | Expected. Type `exit` to leave deliberately |
| Clipboard or audio does not work | The host runtime directory is not shared | Expected |

To see the configuration opencode actually uses, run this inside the sandbox:

```bash
opencode debug config
```

---

## 7. Common changes

### Mount another directory

For read-only access, use `--ro-mount SRC[:DEST]`. For anything else, in `sandbox.py`, inside `bwrap_command`:

```python
command += ["--ro-bind", "/path/on/host", "/path/inside"]
```

Use `--bind` for read-write access. Mount as little as possible.

### Add an environment variable

Add an entry to the dictionary in `sandbox.environment`.

### Change where data is stored

Edit `DataDir.__init__` in `datadir.py`.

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
- direct connections blocked in the default mode
- `--allow` in web and no-UI modes: unlisted hosts, ports and paths, path traversal, differing `Host` headers, tunnels, non-HTTP data, reverse ports and pipelined requests; refusal to start when the addon fails
- `--network` as an unprivileged user: direct HTTPS, HTTP and UDP present in the capture, host services on `localhost` unreachable, no capabilities in the sandbox, sandbox ports not exposed on the host, the terminal UI, signals, and a loopback DNS resolver behind a symlinked `resolv.conf`
- `--config`, and launching through a symlink
- the opencode terminal UI starting in a pseudo-terminal
- cleanup after exit, Ctrl-C, SIGTERM and SIGHUP
- copying the host config, editing sandbox-only configs over several starts and port changes, `--config`, backups and removal of old copies
- rejection of symlinks and a named pipe in the sandbox config folder, and the one-run lock
- a project config with a non-loopback `baseURL` being captured by the forward proxy
- the data folder layout, and that flows and keys are not visible inside the sandbox

- `--network` with pasta 2024-02-20 and 2025-05-03: the only file pasta opens in `sandbox_data` is the capture, write-only

- the web UI URL: logging in with it over 30 starts, with and without `--allow`, and with a `web_password` in `config.yaml`

- `--expose`: a server in the sandbox reached from the host, busy host port skipped
- `--ro-mount` and `--path`: files readable, writes refused, and refusal of home, data folder, runtime folder, `/workspace`, `/proc`, missing paths and duplicates
- `--gui` with Xpra 3.1.5: Chrome started in the sandbox with no network except the proxy, its window shown on a separate host display, an HTTPS page through the proxy with the CA trusted and recorded in the flows, the host display and its sockets unreachable from inside, and `--allow` applied to it
- swapping the sandbox's sockets for links to a host socket: connected to, and no data sent
- the default (no new option) `bwrap` command unchanged, and the earlier regression tests

**Not tested:** newer Xpra versions (options that a version does not have are left out automatically), Wayland desktops, `--gui` with `--network`, running t3code itself (its start command could not be confirmed), `--network` with AppArmor enforcing (the test system has none), a real Strata server, `--bluetooth`, HTTPS upstreams and Python versions as old as 3.8.
