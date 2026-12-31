cd "$W"
sudo rm -rf /usr/share/dotnet /usr/local/lib/android /opt/ghc /opt/hostedtoolcache/CodeQL
df -h / | tail -1
cat > "$T/drive.py" <<'END_DRIVE'
"""The store-lifecycle scenario, unmodified, on two published images in both orders."""
import asyncio
import json
import secrets
import tempfile
import time
from pathlib import Path

from cloud_rehearsal import store_lifecycle
from cloud_rehearsal.store_measure_docker import Docker

started = time.monotonic()


def say(text):
    print(f"== {time.monotonic() - started:.0f} s {text}", flush=True)


REPOSITORY = "ghcr.io/substrate-systems/evermatter@sha256:"
newer = REPOSITORY + "dc89aa5bca7b36c26bdceb9c9afe7d78a50ed258f4703b46e61549b6cf836698"
older = REPOSITORY + "b78e49517a22c8e07672e98aae638d775210d049a8510cef0511e20d0f493652"
with tempfile.TemporaryDirectory() as workdir:
    real = store_lifecycle.run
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
    failed = []
    for label, first, second in (("older to newer", older, newer), ("newer to older", newer, older)):
        refused.clear()
        docker = Docker(secrets.token_hex(6), Path(workdir))
        say(f"ORDER {label}")
        try:
            asyncio.run(store_lifecycle.rehearse(docker, first, second))
            say(f"ORDER {label} PASSED, refusals {refused}")
        except BaseException as error:  # the other order still runs
            say(f"ORDER {label} FAILED {error!r}, refusals {refused}")
            failed.append(label)
        finally:
            docker.cleanup()
        failed += [label] if refused else []
    assert not failed, failed
END_DRIVE
cd infra/cloud-rehearsal
env -u UV_PROJECT_ENVIRONMENT -u VIRTUAL_ENV PYTHONPATH=src uv run --frozen python -u "$T/drive.py" > "$T/out" 2>&1; R=$?
grep -aE "^== |saved and read|Recovery kept" "$T/out" | cut -c1-700
echo "=== whole output"; tail -c 60000 "$T/out"
exit $R
