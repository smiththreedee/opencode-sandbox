#!/usr/bin/env python3
"""Convert a mitmproxy flow dump (opencode <-> LLM server / MCP server) to Markdown.

    python3 flows2md.py flows                 # writes flows.md (+ flows_assets/ for images)
    python3 flows2md.py flows -o report.md --headers --max-lines 200
    python3 flows2md.py flows --link-over 4000   # link anything over 4,000 bytes (0 = never)

Needs only the Python 3.9+ standard library; mitmproxy does not have to be installed.
"""
import argparse
import base64
import binascii
import difflib
import gzip
import hashlib
import json
import re
import sys
import textwrap
import zlib
from datetime import datetime
from pathlib import Path

FFFD = b"\xef\xbf\xbd"  # UTF-8 "replacement character": sign of a dump re-saved as text
SECRET_HEADERS = {"authorization", "proxy-authorization", "cookie", "set-cookie",
                  "x-api-key", "api-key"}
LINK = "📄 "  # prefix of the line that stands in for content saved to its own file
EXTENSIONS = {"json": "json", "markdown": "md", "diff": "diff", "bash": "sh",
              "javascript": "js", "openscad": "scad"}


# --------------------------------------------------------------------------- dump parsing

def parse_item(data, pos, damaged):
    """Parse one tnetstring item at `pos`; return (value, next_pos).

    `damaged` maps payload offset -> (declared_len, real_len) for bodies whose bytes
    were altered after capture, so the lengths of enclosing containers can be fixed up.
    """
    colon = data.index(b":", pos, pos + 12)
    declared = int(data[pos:colon])
    start = colon + 1
    if start in damaged:
        end = start + damaged[start][1]
    else:
        end = start + declared
        while damaged:
            fixed = start + declared + sum(
                real - old for p, (old, real) in damaged.items() if start <= p < end)
            if fixed == end:
                break
            end = fixed
    tag, raw = data[end:end + 1], None
    if tag in (b"]", b"}"):
        items, p = [], start
        while p < end:
            value, p = parse_item(data, p, damaged)
            items.append(value)
        if p != end:
            raise ValueError("container length mismatch")
        if tag == b"]":
            return items, end + 1
        return dict(zip(items[::2], items[1::2])), end + 1
    raw = data[start:end]
    if tag == b",":
        value = raw
    elif tag == b";":
        value = raw.decode("utf-8", "replace")
    elif tag == b"#":
        value = int(raw)
    elif tag == b"^":
        value = float(raw)
    elif tag == b"!":
        value = raw == b"true"
    elif tag == b"~":
        value = None
    else:
        raise ValueError(f"unknown type tag {tag!r} at byte {end}")
    return value, end + 1


def find_damaged_bodies(data):
    damaged = {}
    for m in re.finditer(rb"7:content;(\d+):", data):
        start, declared = m.end(), int(m.group(1))
        if data[start + declared:start + declared + 11] == b",7:headers;":
            continue
        end = data.find(b",7:headers;", start)
        if end >= 0 and FFFD in data[start:end]:
            damaged[start] = (declared, end - start)
    return damaged


def load_flows(data):
    """Return (flows, warnings). Survives damaged bodies and truncated records."""
    flows, warnings, pos, damaged = [], [], 0, None
    while pos < len(data):
        try:
            try:
                flow, nxt = parse_item(data, pos, {})
                if not (isinstance(flow, dict) and "type" in flow):
                    raise ValueError("not a flow record")
            except (ValueError, TypeError):
                if damaged is None:
                    damaged = find_damaged_bodies(data)
                flow, nxt = parse_item(data, pos, damaged)
                if not (isinstance(flow, dict) and "type" in flow):
                    raise ValueError("not a flow record")
                for start, (old, real) in damaged.items():
                    if pos <= start < nxt:
                        for key in ("request", "response"):
                            msg = flow.get(key)
                            if msg and msg.get("content") == data[start:start + real]:
                                msg["damaged"] = True
            flows.append(flow)
            pos = nxt
        except (ValueError, TypeError) as exc:
            m = re.compile(rb"7:version;\d+:\d+#\}").search(data, pos)
            warnings.append(f"Could not parse the record at byte {pos} ({exc}); skipped.")
            if not m:
                break
            pos = m.end()
    return flows, warnings


# --------------------------------------------------------------------------- helpers

def text(value):
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value or "")


def headers(msg):
    return [(text(k), text(v)) for k, v in (msg or {}).get("headers", [])]


def header(msg, name):
    return next((v for k, v in headers(msg) if k.lower() == name), "")


def body(msg):
    """Return (decoded_text, problem_note)."""
    if not msg or not msg.get("content"):
        return "", ""
    raw = msg["content"]
    enc = header(msg, "content-encoding").lower().strip()
    if msg.get("damaged"):
        return "", (f"Body unreadable: its bytes were altered in the dump file "
                    f"(content-encoding `{enc or 'none'}`).")
    try:
        if enc == "gzip":
            raw = gzip.decompress(raw)
        elif enc == "deflate":
            raw = zlib.decompress(raw)
        elif enc == "br":
            import brotli  # optional
            raw = brotli.decompress(raw)
        elif enc == "zstd":
            import zstandard  # optional
            raw = zstandard.ZstdDecompressor().decompressobj().decompress(raw)
    except Exception as exc:  # noqa: BLE001 - report and carry on
        return "", f"Could not decode `{enc}` body ({type(exc).__name__}: {exc})."
    return raw.decode("utf-8", "replace"), ""


def try_json(s):
    try:
        return json.loads(s)
    except (ValueError, TypeError, RecursionError):
        return None


def sse_events(s):
    """Yield the data payload of each server-sent event."""
    buf = []
    for line in s.split("\n"):
        line = line.rstrip("\r")
        if line.startswith("data:"):
            buf.append(line[5:].removeprefix(" "))
        elif not line and buf:
            yield "\n".join(buf)
            buf = []
    if buf:
        yield "\n".join(buf)


def esc(s):
    """Escape text used inline (headings, table cells, summaries)."""
    s = " ".join(str(s).split())
    for a, b in (("&", "&amp;"), ("<", "&lt;"), (">", "&gt;"), ("|", "\\|"),
                 ("*", "\\*"), ("[", "\\["), ("]", "\\]"), ("`", "\\`")):
        s = s.replace(a, b)
    return s


def short(s, n=80):
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[:n - 1] + "…"


def clock(ts):
    return datetime.fromtimestamp(ts).strftime("%H:%M:%S.%f")[:-3] if ts else "?"


class Renderer:
    def __init__(self, args, assets_dir):
        self.args = args
        self.assets = assets_dir
        self.images = {}
        self.files = {}
        self.out = []

    def add(self, *lines):
        for line in lines:
            self.out.extend((line, ""))

    def is_big(self, data):
        return bool(self.args.link_over) and len(data) > self.args.link_over

    def save(self, content, lang):
        """Write `content` to its own file (once per distinct content); return a link line."""
        blob = content.encode("utf-8", "replace")
        ext = EXTENSIONS.get(lang, "txt")
        key = (hashlib.sha256(blob).hexdigest()[:12], ext)
        if key not in self.files:
            name = f"file-{len(self.files) + 1:03d}-{key[0]}.{ext}"
            self.assets.mkdir(parents=True, exist_ok=True)
            (self.assets / name).write_bytes(blob)
            self.files[key] = name
        lines = content.rstrip("\n").count("\n") + 1
        rel = f"{self.assets.name}/{self.files[key]}".replace(" ", "%20")
        return f"{LINK}[{self.files[key]}]({rel}) · {len(blob):,} bytes · {lines:,} lines"

    def fence(self, content, lang="text", wrap=False, inline=False):
        content = str(content).replace("\r\n", "\n").rstrip("\n")
        if not inline and self.is_big(content.encode("utf-8", "replace")):
            return self.save(content, lang)
        lines = content.split("\n")
        if wrap and self.args.width:
            lines = [w for line in lines for w in (textwrap.wrap(
                line, self.args.width, replace_whitespace=False, drop_whitespace=True,
                expand_tabs=False, break_long_words=False, break_on_hyphens=False,
                subsequent_indent=re.match(r"\s*(?:[-*] |\d+\. )?", line).end() * " ",
            ) if len(line) > self.args.width else [line]) or [""]]
        limit = self.args.max_lines
        if limit and len(lines) > limit:
            lines = lines[:limit] + [f"… [{len(lines) - limit} more lines cut by --max-lines]"]
        joined = "\n".join(lines)
        ticks = "`" * max(3, 1 + max(map(len, re.findall(r"`+", joined)), default=0))
        return f"{ticks}{lang}\n{joined}\n{ticks}"

    def block(self, title, content, lang="text", wrap=False, collapse=None):
        """A titled code block; collapsed automatically when long."""
        content = str(content)
        n = content.count("\n") + 1
        if collapse is None:
            collapse = n > self.args.collapse or len(content) > self.args.collapse * 120
        fenced = self.fence(content, lang, wrap)
        if fenced.startswith(LINK):
            self.add(f"**{esc(title)}** {fenced}" if title else fenced)
        elif collapse:
            self.details(f"{title} ({len(content):,} chars, {n:,} lines)", fenced)
        else:
            if title:
                self.add(f"**{esc(title)}**")
            self.add(fenced)

    def details(self, summary, inner, opened=False):
        if inner.startswith(LINK) and "\n" not in inner:  # nothing to fold
            self.add(f"**{esc(summary)}** {inner}")
            return
        summary = summary.replace("&", "&amp;").replace("<", "&lt;")
        self.add(f"<details{' open' if opened else ''}><summary>{summary}</summary>",
                 inner, "</details>")

    def image(self, b64, mime):
        try:
            blob = base64.b64decode(b64, validate=False)
        except (binascii.Error, ValueError):
            return "*(undecodable image data)*"
        digest = hashlib.sha256(blob).hexdigest()[:12]
        if digest not in self.images:
            ext = re.sub(r"[^a-z0-9]", "", mime.split("/")[-1].lower()) or "bin"
            name = f"img-{len(self.images) + 1:02d}-{digest}.{ext}"
            self.assets.mkdir(parents=True, exist_ok=True)
            (self.assets / name).write_bytes(blob)
            self.images[digest] = name
        name = self.images[digest]
        rel = f"{self.assets.name}/{name}".replace(" ", "%20")
        if self.is_big(blob):
            return f"{LINK}[{name}]({rel}) · {mime} · {len(blob):,} bytes"
        return f"![{name}]({rel})\n\n`{name}` · {mime} · {len(blob):,} bytes"

    def value(self, title, value, hint="", collapse=None):
        """Render JSON (or a JSON string) readably, pulling multi-line strings out."""
        if isinstance(value, str):
            parsed = try_json(value)
            if not isinstance(parsed, (dict, list)):
                self.block(title, value, "text", collapse=collapse)
                return
            value = parsed
        extracted = []

        def strip(v, path):
            if isinstance(v, dict):
                return {k: strip(x, f"{path}.{k}" if path else k) for k, x in v.items()}
            if isinstance(v, list):
                return [strip(x, f"{path}[{i}]") for i, x in enumerate(v)]
            if isinstance(v, str):
                m = re.match(r"data:([\w/+.-]+);base64,", v)
                if m:
                    extracted.append((path, None, self.image(v[m.end():], m.group(1))))
                    return f"<image, see below: {path}>"
                if v.count("\n") >= 2:
                    extracted.append((path, v, None))
                    return f"<multi-line text, see below: {path}>"
            return v

        slim = json.dumps(strip(value, ""), indent=2, ensure_ascii=False)
        size = len(slim) + sum(len(s or "") for _, s, _ in extracted)
        n = slim.count("\n") + 1 + sum((s or "").count("\n") for _, s, _ in extracted)
        if collapse is None:
            collapse = n > self.args.collapse or size > self.args.collapse * 120
        outer, self.out = self.out, []
        self.block("" if collapse else title, slim, "json", collapse=False)
        for path, string, img in extracted:
            if img:
                self.add(img)
                continue
            leaf = path.split(".")[-1]
            lang = ("openscad" if "scad" in leaf else
                    "bash" if leaf == "command" else
                    "javascript" if leaf == "code" and hint == "execute" else "text")
            inner = try_json(string)
            if isinstance(inner, (dict, list)):
                self.value(f"↳ {path}", inner, hint, collapse=False)
            else:
                self.block(f"↳ {path}", string, lang, collapse=False)
        inner_out, self.out = self.out, outer
        if collapse:
            # images stay visible: pull them out of the fold
            pics = list(dict.fromkeys(img for _, _, img in extracted if img))
            self.details(f"{title} ({size:,} chars, {n:,} lines)",
                         "\n\n".join(x for x in inner_out[::2] if x not in pics))
            for pic in pics:
                self.add(pic)
        else:
            self.out.extend(inner_out)

    # ----------------------------------------------------------------------- LLM calls

    def content(self, label, content, collapse=None, wrap=True):
        """Render message content: string, list of parts, or None."""
        if content in (None, "", []):
            return
        if isinstance(content, str):
            if label == "tool result":
                self.value(label, content, collapse=collapse)
            else:
                self.block(label, content, wrap=wrap, collapse=collapse)
            return
        for part in content if isinstance(content, list) else [content]:
            kind = part.get("type") if isinstance(part, dict) else None
            if kind == "text":
                self.content(label, part.get("text", ""), collapse, wrap)
            elif kind == "image_url":
                url = (part.get("image_url") or {}).get("url", "")
                m = re.match(r"data:([\w/+.-]+);base64,", url)
                self.add(f"**{label}: image**",
                         self.image(url[m.end():], m.group(1)) if m else f"`{url}`")
            else:
                self.value(f"{label} part", part)

    def tool_call(self, call):
        fn = call.get("function", {})
        name = fn.get("name", "?")
        self.add(f"🔧 **Tool call** `{name}`" + (f" · id `{call['id']}`" if call.get("id") else ""))
        args = fn.get("arguments", "")
        if isinstance(args, str) and try_json(args) is None and args:
            self.block("arguments (NOT valid JSON)", args)
        else:
            self.value("arguments", args or {}, hint=name, collapse=False)

    def message(self, index, msg, call_names):
        role = msg.get("role", "?")
        icon = {"system": "⚙️", "developer": "⚙️", "user": "👤",
                "assistant": "🤖", "tool": "📥"}.get(role, "•")
        extra = ""
        if role == "tool":
            cid = msg.get("tool_call_id", "")
            extra = f" · result of `{call_names.get(cid, '?')}` (`{cid}`)"
        self.add(f"#### {icon} [{index}] {role}{extra}")
        if msg.get("reasoning_content"):
            self.block("reasoning", msg["reasoning_content"], wrap=True, collapse=True)
        self.content("tool result" if role == "tool" else "content", msg.get("content"),
                     collapse=True if role in ("system", "developer") else None)
        for call in msg.get("tool_calls") or []:
            self.tool_call(call)


def assemble_chat(raw):
    """Rebuild a chat completion from a streamed (SSE) or plain JSON response."""
    res = {"choices": {}, "usage": None, "timings": None, "model": None,
           "errors": [], "chunks": 0, "done": True, "streamed": False}
    whole = try_json(raw)
    if isinstance(whole, dict):
        events = [whole]
    else:
        res["streamed"], res["done"], events = True, False, []
        for payload in sse_events(raw):
            if payload.strip() == "[DONE]":
                res["done"] = True
                continue
            obj = try_json(payload)
            if isinstance(obj, dict):
                events.append(obj)
            else:
                res["errors"].append(f"Unparseable event: {payload[:500]}")
    for ev in events:
        res["chunks"] += 1
        if ev.get("error"):
            res["errors"].append(json.dumps(ev["error"], ensure_ascii=False))
        for key in ("usage", "timings", "model"):
            res[key] = ev.get(key) or res[key]
        for choice in ev.get("choices") or []:
            c = res["choices"].setdefault(choice.get("index", 0), {
                "reasoning": "", "content": "", "calls": {}, "finish": None})
            d = choice.get("delta") or choice.get("message") or {}
            c["reasoning"] += d.get("reasoning_content") or d.get("reasoning") or ""
            c["content"] += d.get("content") or d.get("refusal") or ""
            for i, tc in enumerate(d.get("tool_calls") or []):
                slot = c["calls"].setdefault(tc.get("index", i), {
                    "id": "", "function": {"name": "", "arguments": ""}})
                slot["id"] = tc.get("id") or slot["id"]
                fn = tc.get("function") or {}
                slot["function"]["name"] = fn.get("name") or slot["function"]["name"]
                slot["function"]["arguments"] += fn.get("arguments") or ""
            c["finish"] = choice.get("finish_reason") or c["finish"]
    return res


def signature(msg):
    """Comparable form of an assistant message, ignoring harmless formatting changes."""
    def plain(v):
        if isinstance(v, list):
            v = "".join(p.get("text", "") for p in v if isinstance(p, dict))
        return (v or "").strip()
    calls = []
    for c in msg.get("tool_calls") or []:
        fn = c.get("function", {})
        args = try_json(fn.get("arguments") or "{}")
        calls.append((fn.get("name"), json.dumps(args, sort_keys=True)
                      if args is not None else fn.get("arguments")))
    return {"content": plain(msg.get("content")),
            "reasoning_content": plain(msg.get("reasoning_content")), "tool_calls": calls}


def render_llm(r, item, history):
    req, flow = item["req_json"], item["flow"]
    messages, tools = req.get("messages", []), req.get("tools") or []
    keys = [json.dumps(m, sort_keys=True) for m in messages]

    # Each request resends the whole conversation: find the earlier call it continues.
    prev, common = None, 0
    for old in history:
        k = 0
        while k < min(len(keys), len(old["keys"])) and keys[k] == old["keys"][k]:
            k += 1
        if k and (k >= 2 or k == len(old["keys"])) and k >= common:
            prev, common = old, k
    params = {k: v for k, v in req.items() if k not in ("messages", "tools")}
    r.add("**Request parameters:** " + " · ".join(
        f"{esc(k)}=`{json.dumps(v, ensure_ascii=False)}`" for k, v in params.items()))
    names = [t.get("function", t).get("name", "?") for t in tools]
    r.add(f"**Context:** {len(messages)} messages, {len(tools)} tools"
          + (f": {', '.join(f'`{n}`' for n in names)}" if names else ""))
    if prev:
        r.add(f"↪ Continues [#{prev['n']}](#flow-{prev['n']}); the first {common} messages "
              f"are unchanged and not repeated.")
        if common < len(prev["keys"]):
            r.add(f"⚠️ **History was rewritten:** messages from index {common} on differ from "
                  f"what #{prev['n']} sent (it had {len(prev['keys'])}).")
            old_sys = prev["messages"][common] if common < len(prev["messages"]) else {}
            if old_sys.get("role") == "system" and common < len(messages):
                diff = "\n".join(difflib.unified_diff(
                    str(old_sys.get("content")).split("\n"),
                    str(messages[common].get("content")).split("\n"), lineterm=""))
                r.block("system prompt diff", diff, "diff")
    if tools and (not prev or tools != prev["tools"]):
        if prev:
            r.add("⚠️ Tool definitions changed since the previous call.")
        parts = []
        for t in tools:
            fn = t.get("function", t)
            parts.append("\n\n".join((
                f"**`{fn.get('name')}`**",
                r.fence(fn.get("description", ""), wrap=True, inline=True),
                r.fence(json.dumps(fn.get("parameters", {}), indent=2,
                                   ensure_ascii=False), "json", inline=True))))
        defs = "\n\n".join(parts)
        if r.is_big(defs.encode("utf-8", "replace")):
            defs = r.save(defs, "markdown")
        r.details(f"Tool definitions ({len(tools)})", defs)

    call_names = {c.get("id"): c.get("function", {}).get("name")
                  for m in messages for c in m.get("tool_calls") or []}
    r.add(f"### ➡️ {'New messages' if prev else 'Messages'} sent")
    if common == len(messages):
        r.add("*(none: identical to the earlier request, e.g. a retry)*")
    for i in range(common, len(messages)):
        msg = messages[i]
        if prev and msg.get("role") == "assistant" and i == len(prev["keys"]) and prev["reply"]:
            mine, theirs = signature(msg), signature(prev["reply"])
            changed = [k for k in mine if mine[k] != theirs[k]]
            if not changed:
                r.add(f"#### 🤖 [{i}] assistant",
                      f"*Echo of the response in [#{prev['n']}](#flow-{prev['n']}) (matches).*")
                continue
            r.add(f"⚠️ Message [{i}] differs from the response in #{prev['n']} "
                  f"in: {', '.join(changed)}.")
        r.message(i, msg, call_names)

    r.add("### ⬅️ Response")
    raw, note = body(flow.get("response"))
    reply = None
    if note:
        r.add(f"⚠️ {note}")
    status = (flow.get("response") or {}).get("status_code")
    res = assemble_chat(raw)
    if raw and (not res["choices"] or (status or 0) >= 400):
        r.value("raw response body", raw)
    if res["model"] and res["model"] != req.get("model"):
        r.add(f"**Answered by model:** `{res['model']}` (requested `{req.get('model')}`)")
        item["mismatch"] = (req.get("model"), res["model"])
    for err in res["errors"]:
        r.block("stream error", err)
    for index, c in sorted(res["choices"].items()):
        if len(res["choices"]) > 1:
            r.add(f"#### Choice {index}")
        calls = [c["calls"][k] for k in sorted(c["calls"])]
        reply = reply or {"content": c["content"], "reasoning_content": c["reasoning"],
                          "tool_calls": calls}
        if c["reasoning"]:
            r.details(f"💭 Reasoning ({len(c['reasoning']):,} chars)",
                      r.fence(c["reasoning"], wrap=True), opened=True)
        if c["content"].strip():
            r.add("💬 **Answer**", r.fence(c["content"].strip("\n"), "markdown", wrap=True))
        for call in calls:
            r.tool_call(call)
        r.add(f"**Finish reason:** `{c['finish']}`"
              + ("  ⚠️ output hit the token limit" if c["finish"] == "length" else ""))
    if res["streamed"] and raw and not res["done"]:
        r.add("⚠️ Stream ended without `[DONE]`: the response may be truncated.")
    usage, timings = res["usage"] or {}, res["timings"] or {}
    if usage or timings:
        cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
        row = [("prompt tokens", usage.get("prompt_tokens")), ("cached", cached),
               ("completion tokens", usage.get("completion_tokens")),
               ("prompt tok/s", timings.get("prompt_per_second")),
               ("output tok/s", timings.get("predicted_per_second")),
               ("draft accepted", f"{timings['draft_n_accepted']}/{timings['draft_n']}"
                if timings.get("draft_n") else None),
               ("stream chunks", res["chunks"] if res["streamed"] else None)]
        row = [(k, v) for k, v in row if v is not None]
        r.add("\n".join(("| " + " | ".join(k for k, _ in row) + " |",
                         "|" + "---:|" * len(row),
                         "| " + " | ".join(str(v) for _, v in row) + " |")))
    history.append({"n": item["n"], "keys": keys, "messages": messages,
                    "tools": tools, "reply": reply})
    item["usage"], item["timings"] = usage, timings
    first = next(iter(res["choices"].values()), None)
    if first:
        called = [c["function"]["name"] for c in first["calls"].values()]
        item["result"] = ("calls " + ", ".join(called) if called
                          else short(first["content"], 70) or first["finish"])


# --------------------------------------------------------------------------- MCP / other

def rpc_messages(raw):
    obj = try_json(raw)
    if obj is None:
        obj = [try_json(p) for p in sse_events(raw)]
    return [m for m in (obj if isinstance(obj, list) else [obj]) if isinstance(m, dict)]


def render_mcp(r, item):
    flow = item["flow"]
    for msg in rpc_messages(body(flow.get("request"))[0]):
        params = dict(msg.get("params") or {})
        meta = params.pop("_meta", None)
        r.add(f"### ➡️ `{msg.get('method', 'client response')}`"
              + (f" → tool `{params['name']}`" if "name" in params else "")
              + (f" · id {msg['id']}" if "id" in msg else " · notification"))
        if meta:
            r.add("**_meta:** " + " · ".join(f"{esc(k)}=`{v}`" for k, v in meta.items()))
        shown = params.get("arguments") if msg.get("method") == "tools/call" else (
            params or msg.get("result") or msg.get("error"))
        if shown:
            r.value("arguments" if "name" in params else "payload", shown, collapse=False)
        elif msg.get("method") == "tools/call":
            r.add("*(no arguments)*")

    raw, note = body(flow.get("response"))
    r.add("### ⬅️ Response")
    if note:
        r.add(f"⚠️ {note}")
    replies = rpc_messages(raw)
    if not replies:
        if raw:
            r.block("raw response body", raw)
        else:
            r.add("*(empty body)*")
    outcomes = []
    for msg in replies:
        if "error" in msg:
            r.add("❌ **JSON-RPC error**")
            r.value("error", msg["error"], collapse=False)
            outcomes.append("JSON-RPC error")
            continue
        if "method" in msg:
            r.value(f"server message: {msg['method']}", msg.get("params", {}))
            continue
        result = msg.get("result")
        if not isinstance(result, dict) or not isinstance(result.get("content"), list):
            r.value("result", result)
            outcomes.append("ok")
            continue
        failed = result.get("isError")
        r.add("❌ **Tool reported an error** (`isError: true`)" if failed else "✅ **Success**")
        outcomes.append("tool error" if failed else "ok")
        texts = []
        for part in result["content"]:
            if part.get("type") == "text":
                texts.append(try_json(part.get("text", "")))
                r.value("text", part.get("text", ""))
            elif part.get("type") == "image":
                r.add("**image**", r.image(part.get("data", ""), part.get("mimeType", "image/png")))
            else:
                r.value(str(part.get("type")), part)
        extra = {k: v for k, v in result.items() if k not in ("content", "isError")}
        if "structuredContent" in extra and extra["structuredContent"] in texts:
            del extra["structuredContent"]  # same data as the text part
        if extra:
            r.value("other result fields", extra)
    item["result"] = ", ".join(outcomes)


def render_other(r, item):
    for key, label in (("request", "Request body"), ("response", "Response body")):
        content, note = body(item["flow"].get(key))
        if note:
            r.add(f"⚠️ {note}")
        elif content:
            r.value(label, content, collapse=True)
        elif key == "response":
            r.add("*(no response body)*")


def classify(flow):
    req = flow.get("request") or {}
    path = text(req.get("path")).split("?")[0]
    raw = body(req)[0]
    parsed = try_json(raw)
    if isinstance(parsed, dict) and path.endswith("/chat/completions"):
        return "LLM", parsed
    msgs = parsed if isinstance(parsed, list) else [parsed]
    if (any(isinstance(m, dict) and "jsonrpc" in m for m in msgs)
            or header(req, "mcp-protocol-version") or path.rstrip("/").endswith("/mcp")):
        return "MCP", parsed
    return "HTTP", parsed


def describe(item):
    flow, kind, parsed = item["flow"], item["kind"], item["req_json"]
    req = flow.get("request") or {}
    if kind == "LLM":
        roles = [m.get("role") for m in parsed.get("messages", [])]
        return f"{parsed.get('model')} ({len(roles)} msgs)"
    if kind == "MCP":
        msg = next(iter(rpc_messages(body(req)[0])), {})
        name = (msg.get("params") or {}).get("name")
        return f"{msg.get('method', text(req.get('method')))}" + (f": {name}" if name else "")
    return short(f"{text(req.get('method'))} {text(req.get('host'))}{text(req.get('path'))}", 70)


# --------------------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dump", type=Path, help="mitmproxy flow file (saved with -w or from the UI)")
    ap.add_argument("-o", "--output", type=Path, help="output .md (default: <dump>.md)")
    ap.add_argument("--headers", action="store_true", help="include HTTP headers")
    ap.add_argument("--show-secrets", action="store_true",
                    help="do not redact Authorization/Cookie/API-key headers")
    ap.add_argument("--only", choices=["llm", "mcp"], action="append",
                    help="only these traffic kinds (repeatable); default: everything")
    ap.add_argument("--width", type=int, default=100,
                    help="soft-wrap prose at this width, 0 = off (default 100)")
    ap.add_argument("--collapse", type=int, default=40,
                    help="fold blocks longer than this many lines (default 40)")
    ap.add_argument("--max-lines", type=int, default=0,
                    help="cut blocks after this many lines, 0 = never (default)")
    ap.add_argument("--link-over", type=int, default=10_000, metavar="BYTES",
                    help="save blocks and images bigger than this to separate files and "
                         "only link them, 0 = never (default 10000)")
    args = ap.parse_args()

    out_path = args.output or args.dump.with_name(args.dump.name + ".md")
    if out_path.resolve() == args.dump.resolve():
        ap.error("output would overwrite the input")
    flows, warnings = load_flows(args.dump.read_bytes())
    if not flows:
        sys.exit("No flows found. " + " ".join(warnings))
    flows.sort(key=lambda f: (f.get("request") or {}).get("timestamp_start")
               or f.get("timestamp_created") or 0)

    items = []
    for n, flow in enumerate(flows, 1):
        kind, parsed = classify(flow) if flow.get("type") == "http" else (
            str(flow.get("type")).upper(), None)
        items.append({"n": n, "flow": flow, "kind": kind, "req_json": parsed, "result": ""})
    if args.only:
        items = [i for i in items if i["kind"].lower() in args.only]

    r = Renderer(args, out_path.with_name(out_path.stem + "_assets"))
    history = []
    for item in items:
        flow, n = item["flow"], item["n"]
        req, resp = flow.get("request") or {}, flow.get("response") or {}
        start, end = req.get("timestamp_start"), resp.get("timestamp_end")
        item["start"] = start
        item["duration"] = f"{end - start:.2f} s" if start and end else "-"
        item["status"] = resp.get("status_code", "none")
        item["what"] = describe(item)
        icon = {"LLM": "🧠", "MCP": "🔌"}.get(item["kind"], "🌐")
        r.add("---", f'<a id="flow-{n}"></a>',
              f"## #{n} {icon} {item['kind']} · {esc(item['what'])}")
        url = (f"{text(req.get('scheme'))}://{text(req.get('host'))}:{req.get('port')}"
               f"{text(req.get('path'))}")
        r.add(f"`{text(req.get('method'))} {url}`")
        r.add(f"🕒 {clock(start)} · took {item['duration']} · status **{item['status']}**")
        if flow.get("error"):
            r.add(f"❌ **Connection error:** {esc(flow['error'].get('msg'))}")
        if args.headers:
            for label, msg in (("Request headers", req), ("Response headers", resp)):
                if msg:
                    r.details(label, r.fence("\n".join(
                        f"{k}: " + ("<redacted>" if k.lower() in SECRET_HEADERS
                                    and not args.show_secrets else v)
                        for k, v in headers(msg))))
        try:
            if item["kind"] == "LLM":
                render_llm(r, item, history)
            elif item["kind"] == "MCP":
                render_mcp(r, item)
            else:
                render_other(r, item)
        except Exception as exc:  # noqa: BLE001 - one odd flow must not kill the report
            warnings.append(f"Flow #{n} could not be fully rendered: {type(exc).__name__}: {exc}")
            r.add(f"⚠️ {esc(warnings[-1])}")
            for key in ("request", "response"):
                r.block(f"raw {key} body", body(flow.get(key))[0], collapse=True)
        ws = flow.get("websocket")
        if ws and ws.get("messages"):
            r.add(f"*{len(ws['messages'])} WebSocket messages (not rendered).*")
    detail, r.out = r.out, []

    first = next((i["start"] for i in items if i["start"]), None)
    counts = {}
    for i in items:
        counts[i["kind"]] = counts.get(i["kind"], 0) + 1
    r.add(f"# Flow log: {esc(args.dump.name)}")
    r.add(f"{len(items)} flows ({', '.join(f'{v} {k}' for k, v in counts.items())})"
          + (f" · starting {datetime.fromtimestamp(first).astimezone():%Y-%m-%d %H:%M:%S %Z (UTC%z)}"
             if first else ""))
    llm = [i for i in items if i.get("usage")]
    if llm:
        def total(key):
            return sum(i["usage"].get(key) or 0 for i in llm)
        cached = sum((i["usage"].get("prompt_tokens_details") or {}).get("cached_tokens") or 0
                     for i in llm)
        r.add(f"**LLM totals:** {total('prompt_tokens'):,} prompt tokens "
              f"({cached:,} cached) · {total('completion_tokens'):,} completion tokens")
    damaged = [str(i["n"]) for i in items
               if any((i["flow"].get(k) or {}).get("damaged") for k in ("request", "response"))]
    if damaged:
        warnings.append(
            f"Flows #{', #'.join(damaged)} have binary bodies that were altered after capture "
            "(bytes replaced by U+FFFD, typical of a dump re-saved or copied as text). "
            "Those bodies cannot be recovered; use the original dump file to see them.")
    mismatches = {}
    for i in items:
        if i.get("mismatch"):
            mismatches.setdefault(i["mismatch"], []).append(i["n"])
    for (asked, got), nums in mismatches.items():
        warnings.append(f"Model name mismatch in {len(nums)} LLM calls: requested {asked}, "
                        f"server answered as {got}.")
    for w in warnings:
        r.add(f"> ⚠️ {esc(w)}")
    r.add("## Overview")
    rows = ["| # | time | kind | request | status | took | tokens in / out | result |",
            "|--:|---|---|---|--:|--:|--:|---|"]
    for i in items:
        u = i.get("usage") or {}
        tokens = f"{u.get('prompt_tokens')} / {u.get('completion_tokens')}" if u else ""
        rows.append(f"| [{i['n']}](#flow-{i['n']}) | {clock(i['start'])} | {i['kind']} | "
                    f"{esc(i['what'])} | {i['status']} | {i['duration']} | {tokens} | "
                    f"{esc(short(i['result'], 70))} |")
    r.add("\n".join(rows))

    out_path.write_text("\n".join(r.out + detail), encoding="utf-8")
    print(f"Wrote {out_path} ({len(items)} flows)")
    if r.images:
        print(f"Wrote {len(r.images)} images to {r.assets}/")
    if r.files:
        print(f"Wrote {len(r.files)} large blocks to {r.assets}/")
    for w in warnings:
        print("Warning:", w, file=sys.stderr)


if __name__ == "__main__":
    main()