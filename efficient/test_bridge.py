import json
import sys
import unittest
from pathlib import Path
from bridge import (Adapter, ClientSession, StdioServerParameters, reply,
                    stdio_client, tool, types)

ROOT = Path(__file__).resolve().parent
DATA = "\n".join(f"Button {i}: available" for i in range(100))
TOOLS = [types.Tool(name=name, inputSchema={"type": "object"})
         for name in ("ControlStatus", "Snapshot", "Click", "Wait", "PowerShell")]
CHECK = {"tool": "Snapshot", "expect": "Button 10"}


class Fake:
    def __init__(self):
        self.lines = DATA
        self.calls = []

    async def call_tool(self, name, args):
        self.calls.append((name, args))
        return types.CallToolResult(content=[types.TextContent(type="text", text=self.lines)])


def unpack(result):
    return json.loads(result.content[0].text)


class TestBridge(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.fake = Fake()
        self.a = Adapter(self.fake, TOOLS, {"sample": [CHECK]})

    async def test_delta(self):
        first = unpack(await self.a.run("Brief", {}))
        self.fake.lines = DATA.replace("Button 10:", "Save:").replace("Button 98:", "Exit:")
        second = unpack(await self.a.run("Brief", {"since": first["rev"]}))
        lines = first["lines"]
        for i, j, replacement in second["edits"]:
            lines[i:j] = replacement
        self.assertEqual(lines, self.fake.lines.splitlines())
        print("Synthetic pair (UTF-8 bytes)", unpack(await self.a.run("UsageLocal", {})))

    async def test_scope(self):
        old = unpack(await self.a.run("Brief", {}))
        view = unpack(await self.a.run("Brief", {"match": "BUTTON 10", "since": old["rev"],
                                               "region": [0, 0, 400, 400]}))
        self.assertEqual(view["lines"], ["Button 10: available"])
        self.assertFalse(self.fake.calls[-1][1]["use_vision"])
        self.assertEqual(self.fake.calls[-1][1]["region"], [0, 0, 400, 400])
        self.assertTrue(unpack(await self.a.run("Brief", {"budget": 256}))["clipped"])

    async def test_recipe(self):
        result = await self.a.run("RunLocal", {"recipe": "sample"})
        self.assertEqual(unpack(result)["checks"], 1)
        self.assertEqual(self.fake.calls[-1], ("ControlStatus", {"release": True}))

    async def test_guard(self):
        steps = [CHECK, {"tool": "Click"}, CHECK]
        self.assertTrue((await self.a.run("RunLocal", {"steps": steps})).isError)
        self.assertFalse(self.fake.calls)
        active = Adapter(self.fake, TOOLS, actions=True)
        self.assertFalse((await active.run("RunLocal", {"steps": steps})).isError)
        self.fake.calls.clear()
        self.fake.lines = "unexpected dialog"
        self.assertTrue((await active.run("RunLocal", {"steps": steps})).isError)
        self.assertEqual([x[0] for x in self.fake.calls], ["Snapshot", "ControlStatus"])

    async def test_disabled(self):
        a = Adapter(self.fake, TOOLS[:2], actions=True)
        result = await a.run("RunLocal", {"steps": [CHECK, {"tool": "Click"}, CHECK]})
        self.assertTrue(result.isError)
        self.assertFalse(self.fake.calls)

    async def test_forward(self):
        self.assertEqual(self.a.tools[:len(TOOLS)], TOOLS)
        res = await self.a.run("Snapshot", {"window": "editor"})
        self.assertEqual(res.content[0].text, DATA)

    async def test_historical(self):
        self.fake.lines = DATA + "\nButton 99: available"
        first = unpack(await self.a.run("Brief", {"budget": 256}))
        self.fake.lines = "new content"
        hit = unpack(await self.a.run("Brief", {"cached": first["rev"],
                                                "match": "button 99", "dedup": True}))
        self.assertEqual(hit["lines"], ["Button 99: available"])
        self.assertEqual(hit["duplicates"], 1)
        self.assertTrue(hit["historical"])
        page = unpack(await self.a.run("Brief", {"cached": first["rev"],
                                                 "offset": first["next_offset"]}))
        self.assertEqual(page["lines"][0], DATA[256:].splitlines()[0])
        self.assertEqual(len(self.fake.calls), 1)
        self.assertTrue((await self.a.run("Brief", {"cached": first["rev"], "window": "new"})).isError)

    async def test_hidden_change(self):
        first = unpack(await self.a.run("Brief", {"budget": 256}))
        opts = {"budget": 256, "since": first["rev"]}
        same = unpack(await self.a.run("Brief", opts))
        self.assertEqual(same["rev"], first["rev"])
        self.assertEqual(same["edits"], [])
        self.fake.lines = DATA.replace("Button 99: available", "gone")
        changed = unpack(await self.a.run("Brief", opts))
        self.assertNotEqual(changed["rev"], first["rev"])
        self.assertEqual(changed["edits"], [])
        self.assertTrue(changed["clipped"])
        self.assertEqual(len(self.fake.calls), 3)

    async def test_expiry(self):
        first = unpack(await self.a.run("Brief", {}))
        for _ in range(8):
            await self.a.run("Brief", {})
        self.assertTrue((await self.a.run("Brief", {"cached": first["rev"]})).isError)
        self.assertIn("lines", unpack(await self.a.run("Brief", {"since": first["rev"]})))

    async def test_lost_focus(self):
        active = Adapter(self.fake, TOOLS, actions=True)
        states = iter([(100, "Editor"), (100, "Editor"), (101, "Editor")])
        active.foreground = lambda: next(states)
        result = await active.run("RunLocal", {"steps": [CHECK, {"tool": "Click"}, CHECK],
                                               "focus": "Editor"})
        self.assertTrue(result.isError)
        self.assertEqual(unpack(result)["completed"], 1)
        self.assertEqual([c[0] for c in self.fake.calls], ["Snapshot", "ControlStatus"])

    async def test_focus_missing(self):
        self.a.foreground = lambda: None
        self.assertTrue((await self.a.run("RunLocal", {"recipe": "sample", "focus": "Editor"})).isError)
        self.assertFalse(self.fake.calls)

    async def test_change_assertion(self):
        changed = dict(CHECK, changed=True)
        for steps in ([changed], [CHECK, dict(changed, args={"window": "other"})]):
            self.assertTrue((await self.a.run("RunLocal", {"steps": steps})).isError)
        self.assertFalse(self.fake.calls)
        result = await self.a.run("RunLocal", {"steps": [CHECK, changed]})
        self.assertTrue(result.isError)
        self.assertEqual(unpack(result)["reason"], "unchanged snapshot")
        result = await self.a.run("RunLocal", {"steps": [CHECK, CHECK], "report": True})
        self.assertFalse(unpack(result)["steps"][1]["changed"])

    async def test_live_change(self):
        native = self.fake.call_tool

        async def edit(name, args):
            if name == "Click":
                self.fake.lines = "saved"
            return await native(name, args)

        self.fake.call_tool = edit
        active = Adapter(self.fake, TOOLS, actions=True)
        active.foreground = lambda: (25, "Editor")
        result = await active.run("RunLocal", {"steps": [CHECK, {"tool": "Click"},
            {"tool": "Snapshot", "expect": "saved", "changed": True}], "report": True,
            "focus": "editor"})
        self.assertFalse(result.isError)
        self.assertTrue(unpack(result)["steps"][-1]["changed"])
        self.assertEqual(unpack(result)["checks"], 3)

    async def test_multi(self):
        opts = {"any_of": ["button 20:", "BUTTON 10:", "20:"]}
        result = unpack(await self.a.run("Brief", opts))
        self.assertEqual(result["lines"], ["Button 10: available", "Button 20: available"])
        self.assertTrue((await self.a.run("Brief", dict(opts, match="x"))).isError)
        self.assertEqual(len(self.fake.calls), 1)

    async def test_panel(self):
        from desktop import Panel
        panel = Panel()
        client = Adapter(self.fake, TOOLS, panel=panel)
        panel.pause()
        with self.assertRaises(RuntimeError):
            await client.run("Snapshot", {})
        self.assertFalse(self.fake.calls)
        panel.pause()
        await client.run("Snapshot", {})
        self.assertIn("llamadas", panel.counts)
        panel.stop()
        panel.pause()
        with self.assertRaises(RuntimeError):
            await client.run("Click", {})
        await client.run("ControlStatus", {"release": True})

    async def test_background_filters(self):
        from desktop import Panel
        for enabled, tools, panel in [(True, TOOLS[2:], Panel()), (False, TOOLS, Panel()),
                                      (True, TOOLS, None)]:
            client = Adapter(self.fake, tools, panel=panel, background=enabled)
            self.assertNotIn("BackgroundField", [t.name for t in client.tools])
        client = Adapter(self.fake, TOOLS, actions=True, panel=Panel(), background=True)
        self.assertFalse(client.bg_write)
        args = dict(op="set", expected="", value="test", hwnd=1, pid=2, title="test", id="1")
        self.assertTrue((await client.run("BackgroundField", args)).isError)

    async def test_bg_routing(self):
        from desktop import Panel
        from unittest.mock import patch
        client = Adapter(self.fake, TOOLS + [tool("Type", "write", {})],
                         actions=True, panel=Panel(), background=True)
        args = dict(op="set", expected="", value="hello", hwnd=1, pid=2, title="test", id="1")
        with patch("desktop.background", return_value={"focus_same": True, "verified": True}) as bg:
            self.assertTrue(unpack(await client.run("BackgroundField", args))["verified"])
            bg.assert_called_once_with(args, True, client.panel)
        self.assertFalse(self.fake.calls)

    async def test_stdio(self):
        child = StdioServerParameters(command=sys.executable, args=[str(ROOT/"fixture.py")])
        async with stdio_client(child) as io, ClientSession(*io) as session:
            await session.initialize()
            names = {t.name for t in (await session.list_tools()).tools}
            self.assertTrue({"Snapshot", "Brief", "UsageLocal", "RunLocal"} <= names)
            result = await session.call_tool("Brief", {"match": "Button 10"})
            self.assertEqual(unpack(result)["lines"], ["Button 10: available"])
            cached = await session.call_tool("Brief", {"cached": unpack(result)["rev"], "match": "Button 20"})
            self.assertEqual(unpack(cached)["lines"], ["Button 20: available"])
            self.assertTrue((await session.call_tool("Brief", {"limit": -1})).isError)
            self.assertFalse((await session.call_tool("RunLocal", {"steps": [CHECK]})).isError)


if __name__ == "__main__":
    unittest.main()
