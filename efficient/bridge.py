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
                       "args": {"type": "object"}, "expect": TEXT}}
STEPS = {"type": "array", "minItems": 1, "maxItems": 20, "items": STEP}
VIEW = tool("Brief", "Text UI. Optional literal filter. Pass prior rev as since for line edits.", {
    "window": TEXT, "region": {"type": "array", "items": {"type": "integer"},
                             "minItems": 4, "maxItems": 4},
    "dom": {"type": "boolean"}, "match": TEXT, "since": TEXT,
    "limit": {"type": "integer", "minimum": 1, "maximum": 2000},
    "budget": {"type": "integer", "minimum": 256, "maximum": 50000}})
METRICS = tool("UsageLocal", "Session counts, text bytes and elapsed ms.", {})


class Adapter:
    def __init__(self, session, tools, recipes=None, actions=False, compact=False):
        self.session = session
        self.native = {t.name: t for t in tools}
        self.cache = OrderedDict()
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
        if "ControlStatus" in self.native:
            fields = {"steps": STEPS}
            if self.recipes:
                fields["recipe"] = {"enum": list(self.recipes)}
            self.tools.append(tool("RunLocal", "Sequential steps or trusted recipe. expect checks literal output. Stops on error. Allowed: " +
                                   ",".join(sorted(self.allowed & self.native.keys())), fields))

    async def call(self, name, args):
        if name not in self.native:
            raise ValueError("Tool unavailable")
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
        result = await self.call("Snapshot", opts)
        if result.isError or any(x.type != "text" for x in result.content):
            return result
        needle = args.get("match", "").casefold()
        lines = [s.rstrip() for x in result.content for s in x.text.splitlines() if s.strip()]
        selected = [s for s in lines if needle in s.casefold()]
        raw = "\n".join(selected)
        budget = args.get("budget", 4000)
        current = raw[:budget].splitlines()
        rev = secrets.token_hex(8)
        data = {"rev": rev, "lines": current, "filtered": len(lines)-len(selected),
                "clipped": len(raw) > budget, "tree_cap": opts["max_tree_elements"]}
        if since in self.cache and self.cache[since][0] == scope:
            old = self.cache[since][1]
            edits = [[i, j, current[a:b]] for op, i, j, a, b in
                     SequenceMatcher(None, old, current).get_opcodes() if op != "equal"]
            if len(pack(edits)) + 32 < len(pack(current)):
                del data["lines"]
                data.update(base=since, edits=edits[::-1])
        self.cache[rev] = (scope, current)
        if len(self.cache) > 8:
            self.cache.popitem(last=False)
        return reply(data)

    async def batch(self, args):
        if len(args) != 1:
            return reply("Choose steps or recipe", True)
        steps = args.get("steps") or self.recipes[args["recipe"]]
        jsonschema.validate(steps, STEPS)
        for i, step in enumerate(steps):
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
        try:
            for i, step in enumerate(steps):
                result = await self.call(step["tool"], step.get("args", {}))
                body = "\n".join(x.text for x in result.content if x.type == "text")
                if result.isError or step.get("expect", "") not in body:
                    return reply({"completed": i, "check_failed_at": i,
                                  "reason": "tool error" if result.isError else "missing text",
                                  "inspect_before_retry": True}, True)
            return reply({"completed": len(steps), "checks": sum("expect" in s for s in steps)})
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
    parser.add_argument("--tools")
    parser.add_argument("--exclude-tools")
    args = parser.parse_args()
    command = ["-m", "windows_mcp", "serve", "--transport", "stdio"]
    for flag, value in [("--tools", args.tools), ("--exclude-tools", args.exclude_tools)]:
        if value:
            command.extend([flag, value])
    recipes = json.loads(args.recipes.read_text(encoding="utf8")) if args.recipes else {}
    asyncio.run(serve(StdioServerParameters(command=args.python, args=command, env=dict(os.environ)),
                      recipes=recipes, actions=args.actions, compact=args.compact))
