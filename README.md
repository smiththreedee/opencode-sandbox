# oc-sandbox

Runs [opencode](https://opencode.ai) in a bubblewrap sandbox. All its traffic goes through mitmproxy, so you can inspect it.

## Requirements

Linux with `bwrap` and `mitmproxy` (`mitmweb`, `mitmdump`), Python 3.8+, opencode at `~/.opencode/bin/opencode`. `--network` also needs `pasta` (package `passt`), access to `/dev/net/tun`, and a non-root user.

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

Examples:

```bash
./oc-sandbox.py ~/work/environment_data/my_project
./oc-sandbox.py --allow ~/work/environment_data/sandbox_data/allowlist.txt ~/work/environment_data/my_project
```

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
