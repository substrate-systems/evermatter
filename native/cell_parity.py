"""A worker and its private query socket under the service resource profile, with loopback test authentication."""

import socket
import threading
from contextlib import contextmanager

from evermatter import cloud_cell, embedding_backend, read_door_control, read_engine_query
from evermatter.read_door_process import DOOR


@contextmanager
def cell(root, engine, patch, rows):
    profile = cloud_cell.resource_policy({cloud_cell.CLOUD_MODE_ENV: "1", cloud_cell.RESOURCE_POLICY_ENV: "service-v1"})
    patch.setattr(cloud_cell, "resource_policy", lambda env=None: profile)
    patch.setenv(embedding_backend.BACKEND_ENV, embedding_backend.ONNX)
    patch.setenv("EVERMATTER_CPU_THREADS", "2")
    patch.setenv("EVERMATTER_DEVICE", "cpu")
    patch.setenv("EVERMATTER_DISABLE_CLIP", "1")
    patch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    patch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "on")
    patch.setenv("EVERMATTER_PASSAGE_MATRIX_BYTES", str(512 << 20))
    patch.setenv(read_engine_query.BLOCK_ROWS_ENV, str(rows))
    path = engine[1].with_name("query.sock")
    link = object.__new__(read_door_control.Link)
    link._path = path
    patch.setattr(DOOR, "link", link)
    stopped = threading.Event()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        listener.bind(str(path))
        listener.listen()
        listener.settimeout(0.1)

        def worker():
            while not stopped.is_set():
                try:
                    sock, _ = listener.accept()
                except TimeoutError:
                    continue
                read_door_control._serve(sock, None, lambda: root)

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        try:
            yield link
        finally:
            stopped.set()
            thread.join(5)
            path.unlink(missing_ok=True)
            assert not thread.is_alive()
