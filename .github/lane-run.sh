cd "$W"
sudo rm -rf /usr/share/dotnet /usr/local/lib/android /opt/ghc /opt/hostedtoolcache/CodeQL
df -h / | tail -1
cat > "$T/drive.py" <<'END_DRIVE'
"""The store-lifecycle scenario, unmodified, on images built from this checkout instead of published ones."""
import asyncio
import json
import re
import secrets
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

from cloud_rehearsal import build, store_lifecycle
from cloud_rehearsal.store_measure_docker import Docker

started = time.monotonic()


def say(text):
    print(f"== {time.monotonic() - started:.0f} s {text}", flush=True)


first, second = "cell-new:v1", "cell-new:v2"
with tempfile.TemporaryDirectory() as workdir:
    build.build_cell_image(first)
    build._derive(Path(workdir) / "v2", first, second, "LABEL io.exomem.rehearsal.release=v2\n")
    say("both images built")

    # Only the two lines that ask for a published digest are passed over: these images exist on this runner alone.
    real = store_lifecycle.run
    store_lifecycle.run = lambda argv, *a, **k: None if argv[:2] == ["docker", "pull"] else real(argv, *a, **k)
    store_lifecycle.re = SimpleNamespace(fullmatch=lambda _pattern, image: image in (first, second) or None, compile=re.compile)

    from cloud_rehearsal.store_measure import MeasuredSession

    ask, refused = MeasuredSession.governed_write, []

    async def watched(self, arguments, **keywords):
        """A refused save is shown with the server's log and asked again, so the later stages run too."""
        began = time.monotonic()
        while True:
            result = await ask(self, arguments, **keywords)
            waited = time.monotonic() - began
            if not (result.is_error or result.error_code):
                if waited > 5 or refused:
                    say(f"saved {arguments['title']} after {waited:.1f} s, {len(refused)} refusals so far")
                return result
            refused.append(result.error_code)
            say(f"REFUSED {arguments['title']} at {waited:.1f} s: {result.error_code} {json.dumps(result.structured)[:2500]}")
            if len(refused) in (1, 5, 20):
                log = real(["docker", "logs", "--tail", "70", store_lifecycle.serving_now], check=False)
                print("--- server log\n" + (log.stdout + log.stderr)[-9000:], flush=True)
            if waited > 120:
                return result
            await asyncio.sleep(2)

    MeasuredSession.governed_write = watched
    begin = store_lifecycle.Cell.start

    def start(self, **keywords):
        answer = begin(self, **keywords)
        store_lifecycle.serving_now = self.serving
        say(f"started {self.label} on {self.image}: mode {answer['mode']}, last {answer['last_outcome']}, ready in {answer['seconds_to_ready']:.0f} s")
        return answer

    store_lifecycle.Cell.start = start
    docker = Docker(secrets.token_hex(6), Path(workdir))
    try:
        plain = store_lifecycle.Cell(docker, "plain", first, env={})
        mode = plain.start(ready_timeout=600)["mode"]
        plain.stop()
        say(f"control: a new cell without the request starts in mode {mode}")
        assert mode != "store", mode
        asyncio.run(store_lifecycle.rehearse(docker, first, second))
        say(f"LIFECYCLE PASSED, refusals {refused}")
        assert not refused, refused
    finally:
        docker.cleanup()
END_DRIVE
cd infra/cloud-rehearsal
env -u UV_PROJECT_ENVIRONMENT -u VIRTUAL_ENV PYTHONPATH=src uv run --frozen python -u "$T/drive.py" > "$T/out" 2>&1; R=$?
grep -aE "^== |saved and read|Recovery kept" "$T/out" | cut -c1-700
echo "=== whole output"; tail -c 60000 "$T/out"
exit $R
