"""Compare identical synthetic text reads with a local earlier bridge.py."""
import asyncio
import importlib.util
import sys
from bridge import Adapter
from test_bridge import Fake, TOOLS, unpack


async def trial(adapter, reuse):
    client = adapter(Fake(), TOOLS)
    first = unpack(await client.run("Brief", {}))
    for _ in range(9):
        state = unpack(await client.run("Brief", {"since": first["rev"]}))
        assert state["edits"] == []
        first = state
    if reuse:
        result = unpack(await client.run("Brief", {"cached": first["rev"],
                        "any_of": [f"Button {i}:" for i in range(10, 20)]}))
        assert result["lines"] == [f"Button {i}: available" for i in range(10, 20)]
    for i in range(10, 10 if reuse else 20):
        args = {"match": f"Button {i}:"}
        result = unpack(await client.run("Brief", args))
        assert result["lines"] == [f"Button {i}: available"]
    return {k: client.stats[k] for k in ("requests", "local_calls", "source_text_bytes", "returned_text_bytes")}


if __name__ == "__main__":
    if len(sys.argv) > 1:
        spec = importlib.util.spec_from_file_location("baseline", sys.argv[1])
        baseline = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(baseline)
        print("previous", asyncio.run(trial(baseline.Adapter, False)))
    print("fresh", asyncio.run(trial(Adapter, False)))
    print("reuse", asyncio.run(trial(Adapter, True)))
