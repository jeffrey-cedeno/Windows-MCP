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

    async def test_stdio(self):
        child = StdioServerParameters(command=sys.executable, args=[str(ROOT/"fixture.py")])
        async with stdio_client(child) as io, ClientSession(*io) as session:
            await session.initialize()
            names = {t.name for t in (await session.list_tools()).tools}
            self.assertTrue({"Snapshot", "Brief", "UsageLocal", "RunLocal"} <= names)
            result = await session.call_tool("Brief", {"match": "Button 10"})
            self.assertEqual(unpack(result)["lines"], ["Button 10: available"])
            self.assertTrue((await session.call_tool("Brief", {"limit": -1})).isError)
            self.assertFalse((await session.call_tool("RunLocal", {"steps": [CHECK]})).isError)


if __name__ == "__main__":
    unittest.main()
