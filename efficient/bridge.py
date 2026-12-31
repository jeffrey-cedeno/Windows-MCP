# /// script
# requires-python = ">=3.12,<3.14"
# dependencies = ["mcp==1.29.0", "jsonschema>=4.23,<5"]
# ///
"""Optional single-client stdio adapter. No disk cache of screen content."""
import argparse
import asyncio
from collections import Counter, OrderedDict
from difflib import SequenceMatcher
import json
from pathlib import Path
import secrets
import os
from time import perf_counter

import jsonschema
from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client
from mcp.server import Server
from mcp.server.stdio import stdio_server


def pack(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def reply(obj, error=False):
    return types.CallToolResult(isError=error, content=[
        types.TextContent(type="text", text=pack(obj))])


def tool(name, description, fields, required=()):
    return types.Tool(name=name, description=description, inputSchema={
        "type": "object", "properties": fields, "required": list(required),
        "additionalProperties": False})


TEXT = {"type": "string", "minLength": 1, "maxLength": 512}
READ = {"Snapshot", "WaitFor", "Wait", "DisplayInventory"}
WRITE = {"Click", "Type", "Shortcut", "Scroll", "MultiEdit", "MultiSelect", "Move"}
STEP = {"type": "object", "required": ["tool"], "additionalProperties": False,
        "properties": {"tool": {"enum": sorted(READ | WRITE)},
                       "args": {"type": "object"}, "expect": TEXT,
                       "changed": {"type": "boolean"}}}
STEPS = {"type": "array", "minItems": 1, "maxItems": 20, "items": STEP}
VIEW = tool("Brief", "UI text. since=rev for edits. cached=rev searches old text only, never for actions. offset in chars.", {
    "window": TEXT, "region": {"type": "array", "items": {"type": "integer"},
                             "minItems": 4, "maxItems": 4},
    "dom": {"type": "boolean"},
    "dedup": {"type": "boolean"}, "offset": {"type": "integer", "minimum": 0},
    "cached": TEXT, "match": TEXT,
    "any_of": {"type": "array", "items": TEXT, "minItems": 1, "maxItems": 32}, "since": TEXT,
    "limit": {"type": "integer", "minimum": 1, "maximum": 2000},
    "budget": {"type": "integer", "minimum": 256, "maximum": 50000}})
METRICS = tool("UsageLocal", "Session counts, text bytes and elapsed ms.", {})


def foreground():
    """Return HWND and caption without sending other window titles to the model."""
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes
    user = ctypes.WinDLL("user32")
    user.GetForegroundWindow.restype = wintypes.HWND
    user.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    handle = user.GetForegroundWindow()
    if not handle:
        return None
    buf = ctypes.create_unicode_buffer(2048)
    user.GetWindowTextW(handle, buf, len(buf))
    return handle, buf.value


class Adapter:
    def __init__(self, session, tools, recipes=None, actions=False, compact=False, panel=None, background=False):
        self.panel = panel
        self.session = session
        self.native = {t.name: t for t in tools}
        self.cache = OrderedDict()
        self.foreground = foreground
        self.stats = Counter()
        self.lock = asyncio.Lock()
        self.recipes = recipes or {}
        self.allowed = READ | WRITE if actions else READ
        self.tools = []
        for t in tools:
            if compact and t.name in ("Snapshot", "Screenshot"):
                t = t.model_copy(update={"description": {
                    "Snapshot": "UI tree with IDs. Prefer Brief. Optional vision, DOM, window or region. save_path writes PNG.",
                    "Screenshot": "Image only. Prefer window or region for detail. save_path writes PNG."
                }[t.name]})
            self.tools.append(t)
        self.tools.append(METRICS)
        if "Snapshot" in self.native:
            self.tools.append(VIEW)
        self.bg_enabled = background and "Snapshot" in self.native and panel is not None
        self.bg_write = actions and "Type" in self.native
        if self.bg_enabled:
            number = {"type": "integer", "minimum": 1}
            field = {"type": "string", "maxLength": 8192}
            self.tools.append(tool("BackgroundField",
                "Read or set one non-sensitive background text field. Match PID, HWND, title and unique id or name. Set needs expected and value.",
                {"op": {"enum": ["read", "set"] if self.bg_write else ["read"]},
                 "engine": {"enum": ["uia", "edit"]}, "hwnd": number, "pid": number,
                 "title": TEXT, "id": TEXT, "name": TEXT, "value": field, "expected": field},
                ["op", "hwnd", "pid", "title"]))
        if "ControlStatus" in self.native:
            fields = {"steps": STEPS, "focus": TEXT, "report": {"type": "boolean"}}
            if self.recipes:
                fields["recipe"] = {"enum": list(self.recipes)}
            self.tools.append(tool("RunLocal", "Checked steps or recipe. focus=title substring locks input to foreground HWND. report adds step stats. Allowed: " +
                                   ",".join(sorted(self.allowed & self.native.keys())), fields))

    async def call(self, name, args):
        if name not in self.native:
            raise ValueError("Tool unavailable")
        if self.panel and not (name == "ControlStatus" and args.get("release") is True):
            self.panel.check(name)
        self.stats["local_calls"] += 1
        result = await self.session.call_tool(name, args)
        for item in result.content:
            if item.type == "text":
                self.stats["source_text_bytes"] += len(item.text.encode())
            elif item.type == "image":
                self.stats["images"] += 1
        return result

    async def brief(self, args):
        scope = dict(args)
        since = scope.pop("since", None)
        opts = {"use_vision": False, "use_dom": args.get("dom", False),
                "max_tree_elements": args.get("limit", 120)}
        opts.update({k: args[k] for k in ("window", "region") if k in args})
        if "region" in opts and "window" in opts:
            return reply("Choose window or region", True)
        if "match" in args and "any_of" in args:
            return reply("Choose match or any_of", True)
        cached = args.get("cached")
        if cached:
            if any(k in args for k in ("since", "window", "region", "dom", "limit")):
                return reply("Cached view inherits capture scope. Omit since.", True)
            if cached not in self.cache:
                return reply("Expired revision. Request fresh Brief.", True)
            lines = self.cache[cached][2]
            opts = self.cache[cached][3]
            self.stats["cache_hits"] += 1
        else:
            result = await self.call("Snapshot", opts)
            if result.isError or any(x.type != "text" for x in result.content):
                return result
            lines = [s.rstrip() for x in result.content for s in x.text.splitlines() if s.strip()]
        needles = [term.casefold() for term in args.get("any_of", [args.get("match", "")])]
        selected = []
        for line in lines:
            folded = line.casefold()
            if any(term in folded for term in needles):
                selected.append(line)
        filtered = len(lines) - len(selected)
        extra = {}
        if args.get("dedup"):
            unique = list(dict.fromkeys(selected))
            extra["duplicates"] = len(selected) - len(unique)
            selected = unique
        raw = "\n".join(selected)
        start = args.get("offset", 0)
        end = start + args.get("budget", 4000)
        current = raw[start:end].splitlines()
        if end < len(raw):
            extra["next_offset"] = end
        if cached:
            extra["historical"] = True
        rev = cached or secrets.token_hex(8)
        data = {"rev": rev, "lines": current, "filtered": filtered,
                "clipped": len(raw) > end, "tree_cap": opts["max_tree_elements"], **extra}
        if since in self.cache and self.cache[since][0] == scope:
            _, old, source, _ = self.cache[since]
            if lines == source:
                self.cache.move_to_end(since)
                self.stats["unchanged"] += 1
                return reply({"rev": since, "base": since, "edits": []})
            edits = [[i, j, current[a:b]] for op, i, j, a, b in
                     SequenceMatcher(None, old, current).get_opcodes() if op != "equal"]
            delta = dict(data, base=since, edits=edits[::-1])
            del delta["lines"]
            if len(pack(delta).encode()) < len(pack(data).encode()):
                data = delta
                self.stats["deltas"] += 1
        if not cached:
            self.cache[rev] = (scope, current, lines, opts)
            while len(self.cache) > 8 or sum(
                    sum(len(row) for row in v[2]) for v in self.cache.values()) > 1500000:
                self.cache.popitem(last=False)
            if rev not in self.cache:
                data["uncached"] = True
        return reply(data)

    async def batch(self, args):
        if ("steps" in args) == ("recipe" in args):
            return reply("Choose steps or recipe", True)
        steps = args.get("steps") or self.recipes[args["recipe"]]
        jsonschema.validate(steps, STEPS)
        last_scope = None
        for i, step in enumerate(steps):
            if step.get("changed") and (step["tool"] != "Snapshot" or
                    last_scope != step.get("args", {})):
                return reply("changed requires an earlier Snapshot with identical args", True)
            if step["tool"] == "Snapshot":
                last_scope = step.get("args", {})
            name, params = step["tool"], step.get("args", {})
            if name not in self.allowed or name not in self.native:
                return reply({"blocked": i, "completed": 0}, True)
            if name == "Snapshot" and any(k in params for k in ("save_path", "use_vision")):
                return reply("Use plain text snapshots in batches", True)
            jsonschema.validate(params, self.native[name].inputSchema)
            if name in WRITE and (i == 0 or steps[i-1]["tool"] != "Snapshot"
                                  or not steps[i-1].get("expect")):
                return reply("Before each input require Snapshot with expect", True)
        if any(s["tool"] in WRITE for s in steps) and (
                steps[-1]["tool"] != "Snapshot" or not steps[-1].get("expect")):
            return reply("End input batches with Snapshot and expect", True)
        focus = args.get("focus")
        bound = self.foreground() if focus else None
        if focus and (not bound or focus.casefold() not in bound[1].casefold()):
            return reply({"completed": 0, "reason": "unexpected foreground"}, True)
        report = []
        previous = None
        try:
            for i, step in enumerate(steps):
                name = step["tool"]
                if bound:
                    now = self.foreground()
                    if not now or now[0] != bound[0] or focus.casefold() not in now[1].casefold():
                        return reply({"completed": i, "reason": "foreground changed"}, True)
                start = perf_counter()
                result = await self.call(name, step.get("args", {}))
                body = "\n".join(x.text for x in result.content if x.type == "text")
                reason = None
                if result.isError:
                    reason = "tool error"
                elif step.get("expect", "") not in body:
                    reason = "missing text"
                elif step.get("changed") and body == previous:
                    reason = "unchanged snapshot"
                if reason:
                    return reply({"completed": i, "check_failed_at": i,
                                  "reason": reason, "inspect_before_retry": True}, True)
                if args.get("report"):
                    row = {"tool": name, "ms": round(1000*(perf_counter()-start))}
                    if name == "Snapshot" and previous is not None:
                        row["changed"] = previous != body
                    report.append(row)
                if name == "Snapshot":
                    previous = body
            summary = {"completed": len(steps), "checks": sum(
                ("expect" in s) + int(s.get("changed", False)) for s in steps)}
            if report:
                summary["steps"] = report
            return reply(summary)
        finally:
            status = await self.call("ControlStatus", {"release": True})
            if status.isError:
                raise RuntimeError("Check desktop ownership before continuing")

    async def run(self, name, args):
        async with self.lock:
            start = perf_counter()
            self.stats["requests"] += 1
            if name == "UsageLocal":
                return reply(dict(self.stats))
            if name in self.native:
                result = await self.call(name, args)
            elif name == "BackgroundField" and self.bg_enabled:
                from desktop import background
                self.stats["background_calls"] += 1
                try:
                    data = await asyncio.to_thread(background, args, self.bg_write, self.panel)
                    result = reply(data, not data["focus_same"])
                except (RuntimeError, ValueError, OSError) as exc:
                    result = reply(str(exc), True)
            elif name == "Brief" and "Snapshot" in self.native:
                result = await self.brief(args)
            elif name == "RunLocal" and "ControlStatus" in self.native:
                result = await self.batch(args)
            else:
                return reply("Unknown tool", True)
            self.stats["elapsed_ms"] += round(1000*(perf_counter()-start))
            self.stats["returned_text_bytes"] += sum(len(x.text.encode())
                for x in result.content if x.type == "text")
            self.stats["errors"] += int(result.isError)
            if self.panel:
                self.panel.counts = (f"{self.stats['requests']} llamadas   /   "
                                     f"{self.stats['returned_text_bytes']} B   /   "
                                     f"{self.stats['errors']} errores")
            return result


async def serve(child, **settings):
    async with stdio_client(child) as streams, ClientSession(*streams) as session:
        init = await session.initialize()
        page = await session.list_tools()
        tools = list(page.tools)
        while page.nextCursor:
            page = await session.list_tools(cursor=page.nextCursor)
            tools.extend(page.tools)
        adapter = Adapter(session, tools, **settings)
        server = Server("windows-efficient", instructions=init.instructions)

        @server.list_tools()
        async def list_tools():
            return adapter.tools

        server.call_tool()(adapter.run)
        async with stdio_server() as (reader, writer):
            await server.run(reader, writer, server.create_initialization_options())


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--python", required=True)
    parser.add_argument("--recipes", type=Path)
    parser.add_argument("--actions", action="store_true")
    parser.add_argument("--compact", action="store_true")
    parser.add_argument("--panel", action="store_true")
    parser.add_argument("--background", action="store_true")
    parser.add_argument("--tools")
    parser.add_argument("--exclude-tools")
    args = parser.parse_args()
    command = ["-m", "windows_mcp", "serve", "--transport", "stdio"]
    for flag, value in [("--tools", args.tools), ("--exclude-tools", args.exclude_tools)]:
        if value:
            command.extend([flag, value])
    recipes = json.loads(args.recipes.read_text(encoding="utf8")) if args.recipes else {}
    panel = None
    if args.panel or args.background:
        from desktop import Panel
        panel = Panel()
        panel.start()
    try:
        child = StdioServerParameters(command=args.python, args=command, env=dict(os.environ))
        asyncio.run(serve(child, recipes=recipes, actions=args.actions, compact=args.compact,
                          panel=panel, background=args.background))
    finally:
        if panel:
            panel.close()

