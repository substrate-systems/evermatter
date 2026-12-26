"""thin.py STORE COPY   A copy of a settled SQLite store without the bytes of its free pages, which SQLite never reads.

A page that is free holds what stood there before. SQLite reads the list of the free pages (its trunk pages), never a
listed page, and takes such a page without reading it. The copy has the same size and holes in these places.
"""
import os
import struct
import sys

source, copy = sys.argv[1:]
if os.path.exists(f"{source}-wal") and os.path.getsize(f"{source}-wal"):
    sys.exit("[thin] the store has a log, so its first page may be out of date")
with open(source, "rb") as old, open(copy, "xb") as new:
    head = old.read(100)
    size = struct.unpack(">H", head[16:18])[0]
    size = 65536 if size == 1 else size
    pages, trunk, count = struct.unpack(">3I", head[28:40])
    if head[:16] != b"SQLite format 3\0" or pages * size != os.path.getsize(source):
        sys.exit("[thin] the first page does not say how long the file is")
    free, trunks = bytearray(pages + 1), 0
    while trunk:
        old.seek((trunk - 1) * size)
        page = old.read(size)
        trunk, listed = struct.unpack(">2I", page[:8])
        trunks += 1
        if listed > size // 4 - 2 or trunks > count:
            sys.exit("[thin] the list of free pages is not one")
        for number in struct.unpack(f">{listed}I", page[8:8 + 4 * listed]):
            if not 1 < number <= pages or free[number]:
                sys.exit("[thin] the list of free pages is not one")
            free[number] = 1
    if sum(free) + trunks != count:
        sys.exit("[thin] the list of free pages is not as long as the first page says")
    new.truncate(pages * size)
    number = 1
    while number <= pages:
        if free[number]:
            number += 1
            continue
        end = free.find(1, number)
        end = min(end if end > 0 else pages + 1, number + (4 << 20) // size)
        for file in (old, new):
            file.seek((number - 1) * size)
        new.write(old.read((end - number) * size))
        number = end
    new.flush()
    os.fsync(new.fileno())
os.chmod(copy, 0o600)
print(f"[thin] {100 * sum(free) // pages} % of the store's pages are free and stay out of the copy", flush=True)
