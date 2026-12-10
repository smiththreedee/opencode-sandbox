# oc-sandbox

Runs [opencode](https://opencode.ai) in a bubblewrap sandbox. All its traffic goes through mitmproxy, so you can inspect it.

## Requirements

Linux with `bwrap` and `mitmproxy` (`mitmweb`, `mitmdump`), Python 3.8+, opencode at `~/.opencode/bin/opencode`. `--gui` also needs `xpra` and `Xvfb`, and a graphical session. `--network` also needs `pasta` (package `passt`), access to `/dev/net/tun`, and a non-root user.

Keep this tool outside the project, so the agent cannot edit it.

## Usage

```bash
./oc-sandbox.py [options] [PROJECT_DIR]
```

| Option | Meaning |
|---|---|
| `--web` | Proxy with the mitmweb UI (default). Open the `Web UI:` URL it prints |
| `--no-ui` | Proxy without UI: log and flow file only |
| `--network` | Give the sandbox direct network access, with every packet saved to a pcap |
| `--allow FILE` | Only allow the URLs listed in FILE. Not with `--network` |
| `--port N`, `--web-port N` | Proxy and UI ports (8085, 8081) |
| `--config FILE` | Extra opencode config, merged into the sandbox config |
| `--bluetooth` | Give access to the system D-Bus |
| `--ro-mount SRC[:DEST]` | Show a host folder inside, read-only (repeatable) |
| `--path DIR` | Add DIR (inside the sandbox) to `PATH` (repeatable) |
| `--expose PORT` | Reach a server on PORT inside the sandbox at `127.0.0.1` on the host (repeatable) |
| `--gui` | Show the windows of programs run inside (such as `google-chrome`) on your desktop, using Xpra |

Examples:

```bash
./oc-sandbox.py ~/work/environment_data/my_project
./oc-sandbox.py --allow ~/work/environment_data/sandbox_data/allowlist.txt ~/work/environment_data/my_project
```

## Other programs, a browser and a web UI

Mount the program read-only, expose its port, and start it yourself in the sandbox shell. Its settings and data stay in the sandbox home.

```bash
./oc-sandbox.py --gui --expose 3773 \
    --ro-mount ~/src/t3code \
    --ro-mount ~/.bun --path ~/.bun/bin \
    ~/work/environment_data/my_project
```

- `--expose`: open the `Expose:` address it prints in your browser.
- `--gui`: type `google-chrome` in the sandbox shell and its window appears on your desktop. It has its own profile and uses the proxy, so its traffic is recorded and obeys `--allow`.
- A read-only program that writes into its own folder will fail. Give it a writable place for caches.

## Allow list

One rule per line, `#` for comments. The LLM server must be listed.

```
http://192.168.0.103:8080/v1
https://github.com/my-org
pypi.org
*.example.com
10.0.0.5:3000
```

## Where things go

Everything is saved in `sandbox_data/`, next to the project:

- `flows/` – recorded traffic (`.mitm`)
- `logs/` – proxy logs; blocked requests show as `BLOCKED`
- `captures/` – packet captures (`--network`)
- `home/` – the sandbox's home, including its opencode config

Your opencode config is copied into the sandbox with its URLs pointed at the proxy. Your real config is not changed.

## Reviewing traffic

```bash
mitmweb --set confdir=sandbox_data/mitmproxy -n -r sandbox_data/flows/FILE.mitm
```

See `doc.md` for details.
