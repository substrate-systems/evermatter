"""Which step moves a held file's change time on this platform."""
import sys, time
from evermatter import held_fs

def test_steps(tmp_path):
    for flushed in (False, True):
        root = tmp_path / f"v{flushed}"; root.mkdir()
        with held_fs.acquire(root).require() as fs, fs.parent(".").require() as parent:
            def seen(name):
                with fs.file(parent, name).require() as file:
                    v = file.version(); return v.size, v.mtime_ns, v.change_time_ns
            writer = fs.file(parent, "tmp", access="write", create=True, exclusive=True).require()
            fs.write(writer, b"neutral text").require()
            steps = [("written", seen("tmp"))]
            time.sleep(0.05)
            mover = fs.file(parent, "tmp", access="mutate").require()
            steps.append(("mover open", seen("tmp")))
            time.sleep(0.05)
            fs.rename(mover, parent, "final", replace=False).require()
            steps.append(("renamed", seen("final")))
            if flushed:
                fs.flush_directory(parent).require(); steps.append(("folder flushed", seen("final")))
            time.sleep(0.05); order = [("writer closed", writer), ("mover closed", mover)]
            if flushed: order.reverse()
            for name, handle in order:
                handle.close(); steps.append((name, seen("final"))); time.sleep(0.05)
            time.sleep(1.5); steps.append(("later", seen("final")))
        base = steps[0][1]
        print(f"\nPACE {sys.platform} reverse={flushed}")
        for name, value in steps:
            print(f"PACE   {name:16} size {value[0]} mtime +{(value[1]-base[1])/1e6:.4f} ms change +{(value[2]-base[2])/1e6:.4f} ms")
