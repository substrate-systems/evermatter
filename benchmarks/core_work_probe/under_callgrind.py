"""Serve cases on a built vault and dump Callgrind's count at each call's borders. argv: work out.json shim calls case:warm,..."""

import asyncio
import ctypes
import gc
import json
import os
import sys
import time
from pathlib import Path

work, out, shim, calls, names = Path(sys.argv[1]).resolve(), Path(sys.argv[2]), sys.argv[3], int(sys.argv[4]), sys.argv[5].split(",")
from read_conformance import environment, serve, translate, volatile  # noqa: E402
from read_conformance.cases import load  # noqa: E402
from read_conformance.cli import PUBLIC_CASES  # noqa: E402

lib = ctypes.CDLL(shim)
lib.clock_scale.argtypes = [ctypes.c_double]
SCALE = 60.0 if lib.cg_on() else 1.0


async def main():
    environment.isolate(work)
    lib.clock_scale(5.0 if lib.cg_on() else 1.0)
    cases, found = {case.id: case for case in load(PUBLIC_CASES)}, {}
    async with serve.Door(work / "vault", initialise=False) as door:
        print("warm", await door.warm(), flush=True)
        gc.collect()
        gc.freeze()
        gc.disable()
        lib.clock_scale(SCALE)
        lib.cg_start()
        for entry in names:
            name, warm = entry.split(":")
            tool, arguments = translate.public_call(cases[name])
            replies, seconds = [], []
            for turn in range(int(warm) + calls):
                lib.cg_dump(b"between")
                start = time.perf_counter()
                reply = await door.call(tool, arguments)
                seconds.append(time.perf_counter() - start)
                lib.cg_dump(f"{name}#{turn - int(warm)}".encode())
                if turn >= int(warm):
                    replies.append(volatile.normalise(reply.envelope()))
            found[name] = {"replies": replies}
    out.write_text(json.dumps(found, sort_keys=True))
    sys.stdout.flush()
    os._exit(0)


asyncio.run(main())
