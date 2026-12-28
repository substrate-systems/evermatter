"""Which step moves a held file's change time on this platform."""
import sys, time
from evermatter import held_fs

def test_steps(tmp_path):
    for case in ("old file held, writers close last", "reader kept, writers close first", "replace, reader kept"):
        root = tmp_path / case[:3].strip() / case[-5:].strip(); root.mkdir(parents=True)
        with held_fs.acquire(root).require() as fs, fs.parent(".").require() as parent:
            existing = None
            if case.startswith("replace"):
                (root / "final").write_bytes(b"before"); existing = fs.file(parent, "final").require()
            def value(v): return v.size, v.mtime_ns, v.change_time_ns
            def seen(name):
                with fs.file(parent, name).require() as file: return value(file.version())
            writer = fs.file(parent, "tmp", access="write", create=True, exclusive=True).require()
            fs.write(writer, b"neutral text").require()
            steps = [("written", seen("tmp"))]; time.sleep(0.05)
            mover = fs.file(parent, "tmp", access="mutate").require()
            steps.append(("mover open", seen("tmp"))); time.sleep(0.05)
            fs.rename(mover, parent, "final", replace=existing is not None).require()
            steps.append(("renamed", seen("final"))); time.sleep(0.05)
            reader = None if case.startswith("old") else fs.file(parent, "final").require()
            for name, handle in (("mover closed", mover), ("writer closed", writer), ("old closed", existing)):
                if handle is None: continue
                handle.close()
                steps.append((name, value(reader.version()) if reader else seen("final"))); time.sleep(0.05)
            if reader:
                reader.close(); steps.append(("reader closed", seen("final")))
            time.sleep(1.5); steps.append(("later", seen("final")))
        base = steps[0][1]
        print(f"\nPACE {sys.platform} {case}")
        for name, v in steps:
            print(f"PACE   {name:16} size {v[0]} mtime +{(v[1]-base[1])/1e6:.4f} ms change +{(v[2]-base[2])/1e6:.4f} ms")
