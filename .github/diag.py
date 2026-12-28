import pathlib
p = pathlib.Path("src/evermatter/vault.py"); s = p.read_text(encoding="utf-8")
a = '''                        if file.version() != self.native_version:
'''
assert s.count(a) == 1
s = s.replace(a, a + '''                            now, was = file.version(), self.native_version
                            print("PACE DIFF", self.guard.target, "identity", now.identity == was.identity, "size", now.size - was.size,
                                  "mtime", now.mtime_ns - was.mtime_ns, "change", now.change_time_ns - was.change_time_ns, flush=True)
''')
p.write_text(s, encoding="utf-8")
