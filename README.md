# oc-sandbox

Runs [opencode](https://opencode.ai) in a bubblewrap sandbox. All its traffic goes through mitmproxy, so you can inspect it.

## Requirements

Linux with `bwrap`, mitmproxy with `mitmweb` and `mitmdump`, Python 3.8 or newer, and opencode at `~/.opencode/bin/opencode`. `--gui` also needs `xpra` and `Xvfb`, and a graphical session. `--network` also needs `pasta` from the package `passt`, access to `/dev/net/tun`, and a non-root user.

Keep oc-sandbox outside the project, so the agent cannot edit it.

## Usage

```bash
./oc-sandbox.py [options] [PROJECT_DIR]
```

| Option | Meaning |
|---|---|
| `--web` | Proxy with the mitmweb UI, which is the default. Open the `Web UI:` URL that it prints |
| `--no-ui` | Proxy without a UI. It writes only the log and the flow file |
| `--network` | Give the sandbox direct network access, with every packet saved to a pcap |
| `--allow FILE` | Only allow the URLs listed in FILE. Not with `--network` |
| `--port N`, `--web-port N` | Proxy port and UI port. The defaults are 8085 and 8081 |
| `--config FILE` | Extra opencode config, merged into the sandbox config |
| `--bluetooth` | Give access to the system D-Bus |
| `--ro-mount SRC[:DEST]` | Show a host folder inside the sandbox, read-only. Repeatable |
| `--agents` | Show your `~/.agents` folder inside the sandbox as `~/.agents`, read-only |
| `--path DIR` | Add DIR, a path inside the sandbox, to `PATH`. Repeatable |
| `--expose PORT` | Reach an HTTP server on PORT inside the sandbox at `127.0.0.1` on the host. Requests are recorded. Repeatable |
| `--expose-raw PORT` | Like `--expose`, but not recorded and not limited to HTTP. Repeatable |
| `--gui` | Show the windows of programs run inside the sandbox, such as `google-chrome`, on your desktop through Xpra |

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

- `--expose`: open the `Expose:` address it prints in your browser. Your requests appear in the flow file and the web UI. The program sees `Host: 127.0.0.1:<host port>`, so use `127.0.0.1` and not `localhost`. Only HTTP and WebSocket work.
- `--expose-raw`: use it instead for other protocols. The traffic is not recorded.
- `--allow` does not check connections that arrive on an exposed port, because they come from you. The sandbox cannot reach those ports.
- `--gui`: type `google-chrome` in the sandbox shell and its window appears on your desktop. It has its own profile and uses the proxy, so its traffic is recorded and obeys `--allow`.
- A read-only program that writes into its own folder will fail. Give it a writable place for caches.

## Installing things

Programs you install in the sandbox shell, such as `curl -fsSL https://vite.plus | bash`, go to `sandbox_data/home`, not your own home. With `--allow`, list the hosts the installer needs.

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

- `flows/` holds the recorded traffic as `.mitm` files.
- `logs/` holds the proxy logs. Blocked requests appear as `BLOCKED`.
- `captures/` holds the packet captures from `--network`.
- `home/` is the sandbox's home, including its opencode config.

Your opencode config is copied into the sandbox with its URLs pointed at the proxy. Your real config is not changed.

## Reviewing traffic

```bash
mitmweb --set confdir=sandbox_data/mitmproxy -n -r sandbox_data/flows/FILE.mitm
```

See `doc.md` for details.
