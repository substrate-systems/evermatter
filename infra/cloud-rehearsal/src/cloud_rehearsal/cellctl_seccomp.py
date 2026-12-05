"""cellctl's static seccomp profile, installed on the rehearsal node and probed from inside the Pod.

On a real node the k3s role (tag `cellctl_seccomp`) puts the profile in the kubelet's seccomp directory
and labels the node. Its contract test covers that role. Here the same two steps run through the K3s
container, so cellctl's whole loop, in every scenario, runs under the profile the chart names.
The probe then asks the running Pod, with raw syscalls, whether the profile is in force.
"""

from __future__ import annotations

import json
from typing import Any

from . import images
from .infra import Stack
from .shell import run

PROFILE = images.REPO_ROOT / "infra/helm/platform/files/seccomp/cellctl.json"
# The kubelet reads a Localhost profile relative to this directory.
KUBELET_SECCOMP_ROOT = "/var/lib/kubelet/seccomp"
# The chart's selector key for a node that holds the profile; the digest follows the prefix.
NODE_LABEL_PREFIX = "node-restriction.kubernetes.io/exomem-seccomp-cellctl-"

# One line of JSON on stdout. Syscall numbers are x86_64's, the only architecture the profile covers.
# Each call has invalid arguments, so an unfiltered kernel refuses it with another errno or allows it.
# Family 30 (AF_TIPC) is one that RuntimeDefault allows and the profile closes. Netlink is open only for the route
# protocol (0), which glibc's address lookup opens; protocol 9 is NETLINK_AUDIT. socketpair is open for unix only.
PROBE = r"""
import ctypes, errno, json, socket
libc = ctypes.CDLL(None, use_errno=True)
name = ctypes.create_string_buffer(b"probe")
calls = {
    "splice": (275, -1, None, -1, None, 1, 0),
    "ptrace": (101, 0),
    "msgget": (68, 0, 0),
    "memfd_create": (319, name, 0),
    "modify_ldt": (154, 0, None, 0),
}
out = {"seccomp_mode": next(line.split()[1] for line in open("/proc/self/status") if line.startswith("Seccomp:"))}
for label, args in calls.items():
    result = libc.syscall(*args)
    out[label] = "allowed" if result >= 0 else errno.errorcode[ctypes.get_errno()]
out["socket_tipc"] = "allowed" if libc.socket(30, socket.SOCK_RDM, 0) >= 0 else errno.errorcode[ctypes.get_errno()]
out["socket_inet"] = "allowed" if libc.socket(socket.AF_INET, socket.SOCK_STREAM, 0) >= 0 else errno.errorcode[ctypes.get_errno()]
out["socket_netlink_route"] = "allowed" if libc.socket(socket.AF_NETLINK, socket.SOCK_RAW, 0) >= 0 else errno.errorcode[ctypes.get_errno()]
out["socket_netlink_audit"] = "allowed" if libc.socket(socket.AF_NETLINK, socket.SOCK_RAW, 9) >= 0 else errno.errorcode[ctypes.get_errno()]
pair = (ctypes.c_int * 2)()
out["socketpair_unix"] = "allowed" if libc.socketpair(socket.AF_UNIX, socket.SOCK_STREAM, 0, pair) >= 0 else errno.errorcode[ctypes.get_errno()]
out["socketpair_tipc"] = "allowed" if libc.socketpair(30, socket.SOCK_RDM, 0, pair) >= 0 else errno.errorcode[ctypes.get_errno()]
print(json.dumps(out))
"""

EXPECTED = {
    "seccomp_mode": "2",
    "splice": "EPERM",
    "ptrace": "EPERM",
    "msgget": "EPERM",
    "memfd_create": "EPERM",
    "modify_ldt": "EPERM",
    "socket_tipc": "EPERM",
    "socket_inet": "allowed",
    "socket_netlink_route": "allowed",
    "socket_netlink_audit": "EPERM",
    "socketpair_unix": "allowed",
    "socketpair_tipc": "EPERM",
}


def install(stack: Stack, pod: dict[str, Any]) -> str:
    """Put the profile and the node label where the rendered cellctl Pod asks for them.

    The names come from the render, so a chart that names another file or label fails the run.
    Returns the sentence the report lists as an overlay.
    """

    seccomp = pod["securityContext"]["seccompProfile"]
    if seccomp["type"] != "Localhost":
        raise RuntimeError(f"the rehearsal renders cellctl with seccompProfile Localhost, the chart gave {seccomp['type']}")
    [label] = [key for key in pod["nodeSelector"] if key.startswith(NODE_LABEL_PREFIX)]
    path = f"{KUBELET_SECCOMP_ROOT}/{seccomp['localhostProfile']}"
    run(
        ["docker", "exec", "--interactive", stack.k3s.container, "sh", "-c", 'mkdir -p "$(dirname "$1")" && cat > "$1"', "_", path],
        input_text=PROFILE.read_text(encoding="utf-8"),
    )
    node = stack.k3s.kubectl("get", "nodes", "--output=jsonpath={.items[0].metadata.name}").stdout.strip()
    stack.k3s.kubectl("label", "node", node, f"{label}=installed", "--overwrite")
    return (
        f"cellctl Pod: seccompProfile Localhost {seccomp['localhostProfile']}; the committed file is copied to the node's "
        f"kubelet seccomp directory and the node is labelled {label}, as the k3s role does on a real node"
    )


def probe(stack: Stack, namespace: str) -> dict[str, str]:
    """Run PROBE inside the running cellctl Pod and require the profile's refusals."""

    result = stack.k3s.kubectl(
        "exec", "--stdin", "--namespace", namespace, "deployment/cellctl", "--", "python3", "-", input_text=PROBE,
    )
    observed = json.loads(result.stdout.strip().splitlines()[-1])
    if observed != EXPECTED:
        raise RuntimeError(f"cellctl's seccomp profile is not in force: observed {observed}, expected {EXPECTED}")
    return observed
