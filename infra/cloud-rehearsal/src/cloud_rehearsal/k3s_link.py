"""`exomem-cloud-rehearsal k3s-link`: the private-link rehearsal of
move-cloud-cells-to-local-storage tasks 6.5, 5.7 and 5.8, the server-token
rotation checks of harden-k3s-credential-custody task 4.1, and the flannel
backend switch of encrypt-cloud-pod-traffic task 1.2, on a K3s server and one
agent with no cell images. It needs no sudo.

What runs:
- the pinned K3s image as a server with embedded etcd and as one agent. Each
  is a privileged container on a Docker network at the Hetzner Cloud network's
  1450-byte MTU, and the agent lowers its own interface to a vSwitch's 1400;
- the k3s role's flannel configuration for each backend on both nodes,
  rendered by the pinned ansible-core from the role's own template and defaults;
- the k3s role's bootstrap re-save helper on the server;
- the k3s role's client-CA rotation helper, against the server;
- the hardened role's token-file configuration and the operator-only server-token
  rotation script, through the same disposable server.

The checks are listed in infra/cloud-rehearsal/README.md. Each names the
failure it exists to catch, and every value in the report says where it was
read. A failed 6.5 check does not block the 5.7 checks, which use the cluster
but not its MTU. A failed 5.7 check blocks the 5.8 checks, which rotate the
client CA on the agent token 5.7 leaves, as the runbook requires. A failed 6.5
check blocks the 1.2 checks, which start from its link and pod MTU.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import math
import os
import secrets
import shutil
import ssl
import statistics
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import yaml
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, x25519

from . import images, infra
from .drill import DrillReport
from .drill_cluster import node_ready
from .report import (
    FAILED,
    PASSED,
    StageFailed,
    StepFailure,
    StepRecord,
    failure_record,
    guarded,
    stage,
)
from .shell import run, wait_for

# Keeps its bytes: stored or signed data derives from it, so the rename never changes it.
SCHEMA = "exomem-k3s-link-rehearsal-report-v1"
ROLE = images.REPO_ROOT / "infra/ansible/roles/k3s"
TOOL_VERSIONS = images.REPO_ROOT / "infra/tool-versions.env"
SUBNET = "172.29.84.0/24"
# Docker assigns the other containers' addresses from here, never a node's.
DYNAMIC_RANGE = "172.29.84.128/25"
SERVER_IP, AGENT_IP = "172.29.84.10", "172.29.84.11"
SERVER_NAME, AGENT_NAME = "link-server", "link-agent"
# Design D8: the Hetzner Cloud network carries 1450-byte packets and a vSwitch
# 1400. The Docker network models the first; the agent's interface the second.
CLOUD_MTU, VSWITCH_MTU = 1450, 1400
# ping -s sets the ICMP payload; the packet adds 20 bytes of IPv4 and 8 of ICMP.
IP_ICMP_HEADERS = 28
K3S_DATA = "/var/lib/rancher/k3s"
RESAVE_SOURCE = ROLE / "files/exomem-k3s-resave-bootstrap.sh"
RESAVE = "/usr/local/sbin/exomem-k3s-resave-bootstrap"
ROTATE_CLIENT_CA_SOURCE = ROLE / "files/exomem-k3s-rotate-client-ca.sh"
ROTATE_CLIENT_CA = "/usr/local/sbin/exomem-k3s-rotate-client-ca"
# A check of one task also stops when a check of the task it builds on failed.
BUILDS_ON = {"5.8": "5.7", "1.2": "6.5"}
# K3s's fatal message when a file on disk is newer than its bootstrap copy in
# etcd (ReconcileBootstrapData in pkg/cluster/bootstrap.go, pinned version).
NEWER_THAN_DATASTORE = "newer than datastore"
# The backends the 1.2 checks switch between (encrypt-cloud-pod-traffic D4).
# K3s's own names, which key the role's k3s_flannel_backends.
VXLAN, WIREGUARD = "vxlan", "wireguard-native"
# Flannel sets this on each Node to its backend's Type (BackendType in
# flannel's backends), under the prefix K3s gives flannel.
BACKEND_TYPE_ANNOTATION = "flannel.alpha.coreos.com/backend-type"
# The host-network ports the nodes use between them here: the K3s supervisor
# and API, and the kubelet. The role's inter-node firewall admits them, and the
# encryption claim leaves them out (encrypt-cloud-pod-traffic, Non-Goals).
HOST_NETWORK_FILTER = "tcp port 6443 or tcp port 10250"
# Where each ping pod serves HTTP for the cross-node request, and how many
# sequential requests time the hop on each backend.
HTTP_PORT, TIMED_REQUESTS = 8080, 20
# A Docker network that carries the WireGuard underlay, apart from the node
# network, at the MTU the role's k3s_wireguard_mtu assumes.
UNDERLAY_SUBNET, UNDERLAY_DYNAMIC_RANGE = "172.29.85.0/24", "172.29.85.128/25"
UNDERLAY_IPS = {SERVER_NAME: "172.29.85.10", AGENT_NAME: "172.29.85.11"}
# How the underlay takes all traffic between the node addresses, as wg-quick
# routes a tunnel: a table that sends the other node's address into it, and a
# mark on the tunnel's own packets that keeps them out of that table.
UNDERLAY_TABLE, UNDERLAY_MARK, UNDERLAY_PRIORITY = 51820, "0xca6c", 100
# Busybox ping cannot forbid fragmentation; iputils can (-M do). openssl runs
# the k3s role's client-CA helper, which the K3s image cannot run. The 1.2
# checks serve HTTP with busybox-extras' httpd and time it with curl, capture
# with tcpdump, and read and build WireGuard devices with wg and iproute2.
TOOLS_DOCKERFILE = (
    "FROM {alpine}\n"
    "RUN apk add --no-cache iputils-ping openssl busybox-extras curl tcpdump iproute2 wireguard-tools-wg\n"
)
# Restarts K3s in place (encrypt-cloud-pod-traffic D5): stopped from outside
# while HELD exists, K3s starts again once it is gone.
HELD, K3S_PID = "/run/exomem-rehearsal-k3s-held", "/run/exomem-rehearsal-k3s.pid"
ADAPTATIONS = [
    "both nodes run in privileged containers on one runner; the agent's eth0 is lowered to 1400 bytes to "
    "model a vSwitch, and the Docker network's 1450 models the Hetzner Cloud network",
    "a 5.7 or 5.8 K3s restart is a container restart, which also recreates the node's network namespace and "
    "pods; a 1.2 restart stops and starts K3s under a shell that stays the container's first process, which "
    "keeps both, as systemd's KillMode=process does on a host",
    "the server and agent take their tokens from bind-mounted token files named by config.yaml, which the "
    "checks rewrite in place as the role's root-only files",
    "the K3s image has no openssl, so the client-CA helper runs in the tools image, in the server's network "
    "namespace, on the server's data volume and with the server's own k3s binary",
    "the lost disk is a copy of the agent's kubelet client certificate, key and node password, taken while it runs",
    "the 1.2 switch runs the steps of the role's handler that recreates the flannel device, with the role's "
    "device names, not Ansible itself; the inter-node firewall is not modelled, and the role's contract tests "
    "cover its rules",
    "the WireGuard underlay of a host outside the provider's network is a WireGuard interface in each node's "
    "namespace over a second Docker network, with all traffic between the node addresses routed into it",
    "the server-token rotation runs against the same server after the other checks, through the tools image in the "
    "server's network namespace rather than through ssh and systemd",
]


def supervisor_script(held: str, pidfile: str) -> str:
    """The first process of a node container, given K3s's command as its
    arguments. K3s stopping on its own stops the container with K3s's status,
    so a reconcile fatal still reads as an exited server (5.7). A container
    stop ends K3s and the container. K3s stopped while `held` exists starts
    again once it is gone, in the same container, network namespace and pods.

    As the first process, it first does what K3s does only when it is the first
    process itself (EvacuateCgroup2 in pkg/cli/cmds, pinned version): it moves
    every process out of the container's root cgroup and delegates the
    controllers, without which cgroup v2 refuses the kubelet's kubepods group.
    K3s's other first-process duty, reaping orphans, is the shell's own."""

    return f"""if [ "$$" = 1 ] && [ -e /sys/fs/cgroup/cgroup.controllers ]; then
  mkdir -p /sys/fs/cgroup/init || exit 1
  while read -r p; do echo "$p" 2>/dev/null > /sys/fs/cgroup/init/cgroup.procs || :; done < /sys/fs/cgroup/cgroup.procs
  read -r controllers < /sys/fs/cgroup/cgroup.controllers
  for c in $controllers; do echo "+$c" 2>/dev/null > /sys/fs/cgroup/cgroup.subtree_control || :; done
fi
rm -f {held}
trap 'kill -TERM "$pid" 2>/dev/null; wait "$pid"; exit 143' TERM INT
while :; do
  while [ -e {held} ]; do sleep 1; done
  "$@" &
  pid=$!
  echo "$pid" > {pidfile}
  wait "$pid"
  status=$?
  [ -e {held} ] || exit "$status"
done
"""


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


@dataclass
class Node:
    name: str
    ip: str
    container: str
    config: Path
    # Docker volume name -> the path it is mounted on.
    volumes: dict[str, str]
    # The node's own flannel configuration file, bind-mounted, and the backend it names.
    flannel_conf: Path
    backend: str = VXLAN
    server_token_file: Path | None = None
    agent_token_file: Path | None = None
    join_token_file: Path | None = None

    @property
    def k3s(self) -> infra.K3s:
        return infra.K3s(container=self.container, ip=self.ip)

    def volume_at(self, path: str) -> str:
        return next(name for name, mounted in self.volumes.items() if mounted == path)


@dataclass
class Link:
    report: DrillReport
    stack: infra.Stack
    labels: list[str]
    # The role's values as ansible-core evaluated them, and its flannel configuration by backend.
    role: dict[str, Any] = field(default_factory=dict)
    confs: dict[str, Path] = field(default_factory=dict)
    tools_image: str = ""
    server: Node | None = None
    agent: Node | None = None
    server_token: str = ""
    agent_tokens: dict[str, str] = field(default_factory=dict)
    # The agent token the server's configuration holds: A, then B after 5.7.
    agent_token: str = "A"
    ca_hash: str = ""
    volumes: list[str] = field(default_factory=list)
    # The copy of the agent's kubelet credentials that stands for a lost disk.
    lost_disk: Path | None = None
    # The Docker network of the WireGuard underlay while it exists.
    underlay: str = ""
    rotation_workdir: Path | None = None
    rotation_since: str = ""
    initial_server_token: str = ""
    rotated_server_token: str = ""

    def flannel(self, backend: str) -> dict[str, Any]:
        """What the role derives for `backend`: its Type, device, port, the
        devices of the other backends, its overhead and the pod MTU."""

        return self.role["backends"][backend]


def tool_version(name: str) -> str:
    for line in TOOL_VERSIONS.read_text(encoding="utf-8").splitlines():
        key, _, value = line.partition("=")
        if key == name:
            return value.strip()
    raise RuntimeError(f"{name} is not pinned in {TOOL_VERSIONS}")


def render_role(workdir: Path) -> tuple[dict[str, Any], dict[str, Path]]:
    """The k3s role's flannel configuration for each backend and the values
    the checks expect, rendered by the pinned ansible-core from the role's
    template and defaults, so that no MTU, port, device or CIDR in this module
    is a copy of the role's.

    The rehearsal uses the role's k3s_flannel_mtu once it is set. While it is
    unset, before the rollout commit, it uses the smallest dedicated link the
    role declares, which is the value that commit sets."""

    values, play = workdir / "role-values.json", workdir / "render-role.yml"
    confs = {
        backend: workdir / f"flannel-net-conf-{backend}.json" for backend in (VXLAN, WIREGUARD)
    }
    for_each_backend = {"loop": list(confs), "vars": {"k3s_flannel_backend": "{{ item }}"}}
    play.write_text(
        yaml.safe_dump(
            [
                {
                    "hosts": "localhost",
                    "gather_facts": False,
                    "vars": {"ansible_python_interpreter": "{{ ansible_playbook_python }}"},
                    # Below task vars, so that each backend's task names its own backend.
                    "vars_files": [str(ROLE / "defaults/main.yml")],
                    "tasks": [
                        {
                            "ansible.builtin.set_fact": {
                                "k3s_role_default_flannel_mtu": "{{ k3s_flannel_mtu }}"
                            }
                        },
                        {
                            "ansible.builtin.set_fact": {
                                "k3s_flannel_mtu": (
                                    "{{ k3s_role_default_flannel_mtu if k3s_role_default_flannel_mtu is not none"
                                    " else [k3s_vswitch_mtu, k3s_wireguard_mtu] | min }}"
                                )
                            }
                        },
                        {
                            "ansible.builtin.template": {
                                "src": str(ROLE / "templates/flannel-net-conf.json.j2"),
                                "dest": str(workdir / "flannel-net-conf-{{ item }}.json"),
                                "mode": "0644",
                            },
                            **for_each_backend,
                        },
                        {
                            "ansible.builtin.set_fact": {
                                "k3s_rehearsal_backends": (
                                    "{{ k3s_rehearsal_backends | default({}) | combine({item: {"
                                    "'type': k3s_flannel_backends[item].type, 'device': k3s_flannel_device,"
                                    " 'other_devices': k3s_flannel_other_devices, 'port': k3s_flannel_port | int,"
                                    " 'overhead': k3s_flannel_backends[item].overhead | int,"
                                    " 'pod_mtu': k3s_flannel_pod_mtu | int}}) }}"
                                )
                            },
                            **for_each_backend,
                        },
                        {
                            "ansible.builtin.copy": {
                                "dest": str(values),
                                "mode": "0644",
                                "content": (
                                    "{{ {'k3s_version': k3s_version, 'cluster_cidr': k3s_cluster_cidr,"
                                    " 'role_default_flannel_mtu': k3s_role_default_flannel_mtu,"
                                    " 'flannel_mtu': k3s_flannel_mtu | int, 'conf_path': k3s_flannel_conf_path,"
                                    " 'server_token_file': k3s_server_token_file, 'agent_token_file': k3s_agent_token_file,"
                                    " 'join_token_file': k3s_join_token_file,"
                                    " 'wireguard_interface': k3s_wireguard_interface, 'wireguard_port': k3s_wireguard_port | int,"
                                    " 'wireguard_mtu': k3s_wireguard_mtu | int, 'backends': k3s_rehearsal_backends} | to_json }}"
                                ),
                            }
                        },
                    ],
                }
            ]
        ),
        encoding="utf-8",
    )
    run(
        [
            "uvx",
            "--from",
            f"ansible-core=={tool_version('ANSIBLE_CORE_VERSION')}",
            "ansible-playbook",
            "-i",
            "localhost,",
            "-c",
            "local",
            str(play),
        ],
        cwd=workdir,
        timeout=600,
    )
    return json.loads(values.read_text(encoding="utf-8")), confs


def image_k3s_version(labels: list[str]) -> str:
    """The version the pinned K3s image's binary reports, e.g. v1.35.6+k3s1."""

    printed = run(
        ["docker", "run", "--rm", *labels, "--entrypoint", "/bin/k3s", images.K3S, "--version"]
    ).stdout
    # "k3s version v1.35.6+k3s1 (87243446)"
    return printed.split()[2]


def require_role_k3s_version(image_version: str, role_version: str) -> None:
    """The image is pinned by digest in the K3s gate contract and the role pins
    its binary by version: a rehearsal on another K3s proves nothing about the
    reconcile and token behaviour of the one the nodes run."""

    if image_version != role_version:
        raise RuntimeError(
            f"the rehearsal's K3s image reports {image_version}, but the k3s role pins {role_version}"
        )


def build_tools_image(run_id: str, workdir: Path, image_labels: list[str]) -> str:
    context = workdir / "tools-image"
    context.mkdir(parents=True, exist_ok=True)
    (context / "Dockerfile").write_text(
        TOOLS_DOCKERFILE.format(alpine=images.ALPINE), encoding="utf-8"
    )
    tag = f"rehearsal.local/k3s-link-tools:{run_id}"
    run(["docker", "build", *image_labels, "--tag", tag, str(context)], timeout=900)
    return tag


def create_network(link: Link) -> None:
    network = f"exo-link-{link.stack.run_id}"
    run(
        [
            "docker",
            "network",
            "create",
            *link.labels,
            "--subnet",
            SUBNET,
            "--ip-range",
            DYNAMIC_RANGE,
            "--opt",
            f"com.docker.network.driver.mtu={CLOUD_MTU}",
            network,
        ]
    )
    link.stack.network = network


def node_volumes(link: Link, node: str) -> dict[str, str]:
    """A labelled volume on each path the K3s image declares a VOLUME, so Docker
    makes no anonymous volume, and a stopped node's data stays reachable."""

    declared = json.loads(
        run(
            ["docker", "image", "inspect", "--format", "{{json .Config.Volumes}}", images.K3S]
        ).stdout
    )
    volumes: dict[str, str] = {}
    for path in sorted(declared or {}):
        name = f"exo-link-{link.stack.run_id}-{node}-{path.strip('/').replace('/', '-')}"
        run(["docker", "volume", "create", *link.labels, name])
        link.volumes.append(name)
        volumes[name] = path
    return volumes


def node_mounts(link: Link, node: Node) -> list[str]:
    mounts = ["--mount", infra.containerd_mount(link.stack)]
    for name, path in node.volumes.items():
        mounts += ["--mount", f"type=volume,src={name},dst={path}"]
    token_mounts: list[str] = []
    for source, key in (
        (node.server_token_file, "server_token_file"),
        (node.agent_token_file, "agent_token_file"),
        (node.join_token_file, "join_token_file"),
    ):
        if source is not None:
            token_mounts += ["--mount", f"type=bind,source={source},target={link.role[key]}"]
    return mounts + [
        "--mount",
        f"type=bind,source={node.config},target=/etc/rancher/k3s/config.yaml,readonly",
        "--mount",
        f"type=bind,source={node.flannel_conf},target={link.role['conf_path']},readonly",
        *token_mounts,
    ]


def write_flannel_conf(link: Link, node: Node, backend: str) -> None:
    # In place, as write_config: the running container holds this inode.
    node.flannel_conf.write_text(link.confs[backend].read_text(encoding="utf-8"), encoding="utf-8")
    node.backend = backend


def node_command(k3s: list[str], before: str = "") -> list[str]:
    """The container's entrypoint and arguments: `before`, then K3s under the
    shell that restarts it in place (supervisor_script)."""

    return [
        "--entrypoint",
        "/bin/sh",
        images.K3S,
        "-c",
        before + supervisor_script(HELD, K3S_PID),
        "k3s-node",
        "/bin/k3s",
        *k3s,
    ]


def flannel_args(link: Link) -> list[str]:
    return ["--flannel-iface=eth0", f"--flannel-conf={link.role['conf_path']}"]


def write_config(path: Path, settings: dict[str, str]) -> None:
    # In place: a running container holds this inode through its bind mount.
    path.write_text(yaml.safe_dump(settings), encoding="utf-8")
    path.chmod(0o600)


def write_token_file(path: Path, token: str) -> None:
    # In place: a running container holds this inode through its bind mount.
    path.write_text(token + "\n", encoding="utf-8")
    path.chmod(0o600)


def write_server_token(link: Link, token: str) -> None:
    assert link.server is not None and link.server.server_token_file is not None
    write_token_file(link.server.server_token_file, token)
    link.server_token = token


def write_server_config(link: Link, agent_token: str) -> None:
    assert link.server is not None
    assert link.server.server_token_file is not None and link.server.agent_token_file is not None
    settings = {
        "token-file": link.role["server_token_file"],
        "agent-token-file": link.role["agent_token_file"],
    }
    # As the role's config.yaml.j2: the backend only when it is not K3s's default.
    if link.server.backend != VXLAN:
        settings["flannel-backend"] = link.server.backend
    write_config(link.server.config, settings)
    write_token_file(link.server.server_token_file, link.server_token)
    write_token_file(link.server.agent_token_file, link.agent_tokens[agent_token])
    link.agent_token = agent_token


def write_agent_config(link: Link, agent_token: str) -> None:
    assert link.agent is not None and link.agent.join_token_file is not None
    # The CA-pinned secure format the k3s role composes (tasks/agent.yml).
    token = f"K10{link.ca_hash}::node:{link.agent_tokens[agent_token]}"
    write_config(
        link.agent.config,
        {"server": f"https://{SERVER_IP}:6443", "token-file": link.role["join_token_file"]},
    )
    write_token_file(link.agent.join_token_file, token)


def start_server(link: Link) -> None:
    stack = link.stack
    container = f"exo-link-server-{stack.run_id}"
    link.server = Node(
        SERVER_NAME,
        SERVER_IP,
        container,
        stack.workdir / "server-config.yaml",
        node_volumes(link, "server"),
        stack.workdir / "server-flannel-net-conf.json",
    )
    link.server.server_token_file = stack.workdir / "server-token"
    link.server.agent_token_file = stack.workdir / "agent-token"
    write_flannel_conf(link, link.server, VXLAN)
    link.server_token = secrets.token_hex(24)
    link.agent_tokens = {"A": secrets.token_hex(24), "B": secrets.token_hex(24)}
    write_server_config(link, "A")
    run(
        [
            "docker",
            "run",
            "--privileged",
            "--detach",
            "--name",
            container,
            "--hostname",
            SERVER_NAME,
            *link.labels,
            "--network",
            stack.network,
            "--ip",
            SERVER_IP,
            *node_mounts(link, link.server),
            "--mount",
            f"type=bind,source={RESAVE_SOURCE},target={RESAVE},readonly",
            *node_command(
                [
                    "server",
                    "--cluster-init",
                    f"--node-name={SERVER_NAME}",
                    f"--tls-san={SERVER_IP}",
                    "--disable=traefik",
                    "--disable=servicelb",
                    "--disable=metrics-server",
                    "--disable=local-storage",
                    "--write-kubeconfig-mode=600",
                    f"--cluster-cidr={link.role['cluster_cidr']}",
                    *flannel_args(link),
                    *infra.node_args(stack),
                ]
            ),
        ]
    )
    stack.containers.append(container)
    stack.k3s = link.server.k3s
    infra.wait_api_server(container, timeout=300)
    infra.import_images(container, [*images.K3S_SYSTEM_IMAGES, link.tools_image])
    wait_ready(link, link.server)
    ca = run(
        ["docker", "exec", container, "sha256sum", f"{K3S_DATA}/server/tls/server-ca.crt"]
    ).stdout
    link.ca_hash = ca.split()[0]


def start_agent(link: Link) -> None:
    stack = link.stack
    container = f"exo-link-agent-{stack.run_id}"
    link.agent = Node(
        AGENT_NAME,
        AGENT_IP,
        container,
        stack.workdir / "agent-config.yaml",
        node_volumes(link, "agent"),
        stack.workdir / "agent-flannel-net-conf.json",
    )
    link.agent.join_token_file = stack.workdir / "join-token"
    write_flannel_conf(link, link.agent, VXLAN)
    write_agent_config(link, "A")
    run(
        [
            "docker",
            "run",
            "--privileged",
            "--detach",
            "--name",
            container,
            "--hostname",
            AGENT_NAME,
            *link.labels,
            "--network",
            stack.network,
            "--ip",
            AGENT_IP,
            *node_mounts(link, link.agent),
            # Every container start, before K3s: the container's interface returns at 1450.
            *node_command(
                [
                    "agent",
                    f"--node-name={AGENT_NAME}",
                    *flannel_args(link),
                    *infra.node_args(stack),
                ],
                before=f"ip link set dev eth0 mtu {VSWITCH_MTU} || exit 1\n",
            ),
        ]
    )
    stack.containers.append(container)
    wait_ready(link, link.agent)
    infra.import_images(container, [*images.K3S_SYSTEM_IMAGES, link.tools_image])


def wait_ready(link: Link, node: Node, timeout: float = 300) -> None:
    assert link.server is not None
    server = link.server.k3s
    wait_for(
        lambda: node_ready(server, node.name),
        timeout=timeout,
        interval=2,
        description=f"node {node.name} to be Ready",
    )


def running(node: Node) -> bool:
    state = run(
        ["docker", "inspect", "--format", "{{.State.Running}}", node.container], check=False
    ).stdout.strip()
    return state == "true"


def server_outcome(link: Link, timeout: float = 300) -> str:
    """'ready' once the restarted server's API answers ready and its node is
    Ready, 'exited' if K3s stopped first. The reconcile runs before the API
    server starts, so a server that stops on it is never ready first."""

    assert link.server is not None
    server = link.server

    def probe() -> str | None:
        if not running(server):
            return "exited"
        ready = run(
            ["docker", "exec", server.container, "kubectl", "get", "--raw=/readyz"], check=False
        )
        if ready.stdout.strip() == "ok" and node_ready(server.k3s, server.name):
            return "ready"
        return None

    return wait_for(probe, timeout=timeout, interval=2, description="the restarted K3s server")


def fatal_line(node: Node, since: str) -> str | None:
    logs = run(["docker", "logs", "--since", since, node.container], check=False)
    lines = [
        line for line in (logs.stdout + logs.stderr).splitlines() if NEWER_THAN_DATASTORE in line
    ]
    # The line names files, never their content.
    return lines[-1].split("msg=", 1)[-1][:400] if lines else None


def remove_from_volume(link: Link, node: Node, relative: str) -> None:
    """Delete a file under the node's K3s data while the node is stopped."""

    volume = node.volume_at(K3S_DATA)
    run(
        [
            "docker",
            "run",
            "--rm",
            *link.labels,
            "--mount",
            f"type=volume,src={volume},dst=/data",
            images.BUSYBOX,
            "rm",
            "-f",
            f"/data/{relative}",
        ]
    )


def restart(node: Node) -> str:
    """Restart the node's container; returns the time to read its logs from."""

    since = f"{time.time():.3f}"
    run(["docker", "restart", "--time", "60", node.container], timeout=180)
    return since


def stop_k3s(node: Node) -> None:
    """Stop K3s and keep its container, network namespace and pods, as
    `systemctl stop` does with KillMode=process."""

    run(
        [
            "docker",
            "exec",
            node.container,
            "sh",
            "-c",
            f'touch {HELD} && kill -TERM "$(cat {K3S_PID})"',
        ]
    )

    def stopped() -> bool | None:
        alive = run(
            ["docker", "exec", node.container, "sh", "-c", f'kill -0 "$(cat {K3S_PID})"'],
            check=False,
        )
        return alive.returncode != 0 or None

    wait_for(stopped, timeout=120, interval=1, description=f"K3s on {node.name} to stop")


def start_k3s(node: Node) -> dt.datetime:
    """Start K3s again after stop_k3s; returns when it was started."""

    started = _now()
    run(["docker", "exec", node.container, "rm", "-f", HELD])
    return started


def ping_from_node(link: Link, node: Node, address: str, packet_bytes: int) -> bool:
    """A ping of exactly `packet_bytes` with fragmentation forbidden, sent
    from the node's own network namespace."""

    result = run(
        [
            "docker",
            "run",
            "--rm",
            *link.labels,
            "--network",
            f"container:{node.container}",
            link.tools_image,
            "ping",
            "-M",
            "do",
            "-c",
            "2",
            "-W",
            "2",
            "-s",
            str(packet_bytes - IP_ICMP_HEADERS),
            address,
        ],
        check=False,
        timeout=60,
    )
    return result.returncode == 0


def flannel_state(node: Node, device: str) -> dict[str, int] | None:
    """The flannel device's MTU and the FLANNEL_MTU K3s's CNI gives new pods,
    read where the k3s role's handler reads them."""

    result = run(
        [
            "docker",
            "exec",
            node.container,
            "cat",
            f"/sys/class/net/{device}/mtu",
            "/run/flannel/subnet.env",
        ],
        check=False,
    )
    lines = result.stdout.splitlines()
    if result.returncode != 0 or not lines:
        return None
    subnet_env = dict(line.split("=", 1) for line in lines[1:] if "=" in line)
    if "FLANNEL_MTU" not in subnet_env:
        return None
    return {device: int(lines[0]), "FLANNEL_MTU": int(subnet_env["FLANNEL_MTU"])}


def ping_pod(name: str, node: str, image: str) -> dict[str, Any]:
    # Serves /www over HTTP for the 1.2 cross-node requests.
    serve = f"mkdir -p /www && busybox-extras httpd -p {HTTP_PORT} -h /www && exec sleep 86400"
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": name, "namespace": "default"},
        "spec": {
            "nodeName": node,
            "terminationGracePeriodSeconds": 0,
            "containers": [
                {
                    "name": "ping",
                    "image": image,
                    "imagePullPolicy": "Never",
                    "command": ["sh", "-c", serve],
                }
            ],
        },
    }


def pod_status(link: Link, name: str) -> dict[str, Any]:
    assert link.server is not None
    return json.loads(
        link.server.k3s.kubectl("get", "pod", name, "--namespace", "default", "-o", "json").stdout
    )["status"]


def server_tls(link: Link, credentials: Path | None = None) -> ssl.SSLContext:
    """A client TLS context that trusts only the server's CA. With
    `credentials`, it presents the kubelet client certificate kept there."""

    assert link.server is not None
    ca = link.stack.workdir / "server-ca.crt"
    ca.write_text(
        run(
            ["docker", "exec", link.server.container, "cat", f"{K3S_DATA}/server/tls/server-ca.crt"]
        ).stdout,
        encoding="utf-8",
    )
    context = ssl.create_default_context(cafile=str(ca))
    if credentials is not None:
        context.load_cert_chain(
            credentials / "client-kubelet.crt", credentials / "client-kubelet.key"
        )
    return context


def pod_running_since(status: dict[str, Any], since: dt.datetime) -> bool:
    containers = status.get("containerStatuses") or []
    started = [(c.get("state") or {}).get("running", {}).get("startedAt") for c in containers]
    return (
        bool(started)
        and all(
            value is not None and dt.datetime.fromisoformat(value.replace("Z", "+00:00")) > since
            for value in started
        )
        and all(c.get("ready") for c in containers)
    )


# --- 6.5 ------------------------------------------------------------------


async def check_link(link: Link, record: StepRecord) -> None:
    """The agent's link carries 1400-byte packets and drops 1450-byte ones.
    Catches a rehearsal link that does not model the vSwitch, on which the pod
    check would pass and prove nothing."""

    assert link.server is not None and link.agent is not None
    evidence: dict[str, dict[str, bool]] = {}
    for source, target in ((link.server, link.agent), (link.agent, link.server)):
        evidence[f"{source.name} -> {target.name}"] = {
            str(size): ping_from_node(link, source, target.ip, size)
            for size in (CLOUD_MTU, VSWITCH_MTU)
        }
    record.evidence["node_df_ping_passed_by_packet_bytes"] = evidence
    for direction, passed in evidence.items():
        if passed[str(CLOUD_MTU)] or not passed[str(VSWITCH_MTU)]:
            raise StepFailure(
                f"{direction}: the link does not carry exactly {VSWITCH_MTU}-byte packets: {passed}"
            )


async def check_flannel_devices(link: Link, record: StepRecord) -> None:
    """Each node's flannel.1 and FLANNEL_MTU equal the role's pod MTU, the
    values the role's handler asserts. Catches a node that ignores the role's
    configuration and runs flannel at its interface's MTU."""

    assert link.server is not None and link.agent is not None
    flannel = link.flannel(VXLAN)
    expected = {flannel["device"]: flannel["pod_mtu"], "FLANNEL_MTU": flannel["pod_mtu"]}
    observed = {
        node.name: wait_for(
            lambda node=node: flannel_state(node, flannel["device"]),
            timeout=180,
            interval=3,
            description=f"flannel on {node.name}",
        )
        for node in (link.server, link.agent)
    }
    record.evidence["flannel_mtu_by_node"] = observed
    record.evidence["expected_from_role"] = expected
    wrong = {name: state for name, state in observed.items() if state != expected}
    if wrong:
        raise StepFailure(f"flannel is not at the role's pod MTU {flannel['pod_mtu']}: {wrong}")


def ping_pods(link: Link) -> dict[str, str]:
    """The pod each node runs for the cross-node checks, by node name."""

    return {name: f"link-ping-{name}" for name in (SERVER_NAME, AGENT_NAME)}


def start_ping_pods(link: Link) -> None:
    assert link.server is not None
    manifest = {
        "apiVersion": "v1",
        "kind": "List",
        "items": [ping_pod(pod, node, link.tools_image) for node, pod in ping_pods(link).items()],
    }
    link.server.k3s.kubectl("apply", "-f", "-", input_text=json.dumps(manifest))
    for pod in ping_pods(link).values():
        link.server.k3s.kubectl(
            "wait",
            "--namespace",
            "default",
            "--for=condition=Ready",
            f"pod/{pod}",
            "--timeout=180s",
        )


def in_pod(link: Link, pod: str, *command: str) -> subprocess.CompletedProcess[str]:
    assert link.server is not None
    return link.server.k3s.kubectl(
        "exec", "--namespace", "default", pod, "--", *command, check=False
    )


def pod_df_pings(link: Link, packet_bytes: int) -> dict[str, bool]:
    """Whether a ping of exactly `packet_bytes`, fragmentation forbidden,
    crosses from each ping pod to the other."""

    first, second = ping_pods(link).values()
    addresses = {pod: pod_status(link, pod)["podIP"] for pod in (first, second)}
    return {
        f"{source} -> {target}": in_pod(
            link,
            source,
            "ping",
            "-M",
            "do",
            "-c",
            "3",
            "-W",
            "2",
            "-s",
            str(packet_bytes - IP_ICMP_HEADERS),
            addresses[target],
        ).returncode
        == 0
        for source, target in ((first, second), (second, first))
    }


def require_pod_traffic(link: Link, record: StepRecord, pod_mtu: int) -> None:
    """Each ping pod's eth0 is at `pod_mtu`, and a ping of that full size with
    fragmentation forbidden crosses between the nodes both ways."""

    mtus = {
        pod: in_pod(link, pod, "cat", "/sys/class/net/eth0/mtu").stdout.strip()
        for pod in ping_pods(link).values()
    }
    pings = pod_df_pings(link, pod_mtu)
    record.evidence.update(
        {"pod_eth0_mtu": mtus, "df_ping_packet_bytes": pod_mtu, "df_ping_passed": pings}
    )
    if set(mtus.values()) != {str(pod_mtu)} or not all(pings.values()):
        raise StepFailure(
            f"pods are not at the role's pod MTU {pod_mtu}, or full-size traffic does not "
            f"cross the link: mtu {mtus}, ping {pings}"
        )


async def check_pods(link: Link, record: StepRecord) -> None:
    """A pod on each node has eth0 at the role's pod MTU, and a ping of that
    full size with fragmentation forbidden crosses the 1400-byte link both
    ways. Catches pod traffic whose VXLAN packets overflow the private link."""

    start_ping_pods(link)
    require_pod_traffic(link, record, link.flannel(VXLAN)["pod_mtu"])


# --- 5.7 ------------------------------------------------------------------


async def check_restart_hazard(link: Link, record: StepRecord) -> None:
    """The server's agent token changes from A to B; the server restarts, then
    restarts again without the re-save. Records whether the second restart
    stops on K3s's reconcile fatal, which decides whether the runbook needs the
    re-save, and recovers as K3s's message directs."""

    assert link.server is not None
    write_server_config(link, "B")
    restart(link.server)
    first = server_outcome(link)
    if first != "ready":
        raise StepFailure("the first restart after the agent-token change did not come up")
    since = restart(link.server)
    second = server_outcome(link)
    record.evidence["first_restart"], record.evidence["second_restart_without_resave"] = (
        first,
        second,
    )
    if second == "exited":
        message = fatal_line(link.server, since)
        if message is None:
            raise StepFailure("the second restart stopped without the reconcile fatal")
        record.evidence["fatal"] = message
        # K3s's message: remove the file from disk and restart.
        remove_from_volume(link, link.server, "server/cred/passwd")
        run(["docker", "start", link.server.container])
        if server_outcome(link) != "ready":
            raise StepFailure("the server did not start after cred/passwd was removed")
        record.evidence["recovered_by_removing"] = "server/cred/passwd"
    link.report.measurements["second_restart_after_an_agent_token_change"] = {
        "observed": "stopped on the reconcile fatal" if second == "exited" else "ready",
        "source": f"check {record.number}, the server container's state and log",
    }


async def check_resave(link: Link, record: StepRecord) -> None:
    """The role's re-save helper leaves the server token file unchanged, and
    the server then restarts ready. Catches a re-save that rotates the real
    server token, and one that does not clear the reconcile fatal."""

    assert link.server is not None
    token_file = f"{K3S_DATA}/server/token"

    def digest() -> str:
        return run(
            ["docker", "exec", link.server.container, "sha256sum", token_file]
        ).stdout.split()[0]

    before = digest()
    resave = run(["docker", "exec", link.server.container, "sh", RESAVE], check=False, timeout=120)
    after = digest()
    record.evidence["resave"] = {
        "exit": resave.returncode,
        "stdout": resave.stdout.strip()[-300:],
        "token_file_sha256_unchanged": before == after,
    }
    if resave.returncode != 0 or before != after:
        raise StepFailure(
            f"the re-save failed or changed the server token: {record.evidence['resave']}"
        )
    since = restart(link.server)
    outcome = server_outcome(link)
    record.evidence["restart_after_resave"] = outcome
    if outcome != "ready":
        raise StepFailure(
            f"the server did not restart ready after the re-save: {fatal_line(link.server, since)}"
        )


async def check_token_probe(link: Link, record: StepRecord) -> None:
    """The supervisor refuses the old agent token and admits the new one, each
    presented alone. Catches a rotation that leaves the old token valid, which
    no Ready node shows: joined agents authenticate with their kubelet client
    certificate."""

    context = server_tls(link)
    attempts: list[dict[str, int]] = []

    def probe() -> dict[str, int] | None:
        # The runbook's probe, from the runner instead of the server's loopback.
        with httpx.Client(verify=context, trust_env=False, timeout=15) as client:
            codes = {
                label: client.get(
                    f"https://{SERVER_IP}:6443/v1-k3s/readyz",
                    auth=("node", link.agent_tokens[label]),
                ).status_code
                for label in ("A", "B")
            }
        attempts.append(codes)
        # 503 comes from the readyz handler, past authentication: the server
        # is still starting its core controllers.
        return None if 503 in codes.values() else codes

    codes = wait_for(
        probe, timeout=180, interval=3, description="the supervisor to answer past 503"
    )
    record.evidence["readyz_status"] = {
        "old agent token (A)": codes["A"],
        "new agent token (B)": codes["B"],
    }
    record.evidence["probes_until_past_503"] = len(attempts)
    if codes != {"A": 401, "B": 200}:
        raise StepFailure(f"expected 401 for the old agent token and 200 for the new one: {codes}")


async def check_agent_rejoin(link: Link, record: StepRecord) -> None:
    """The agent, moved to the new token and stripped of its kubelet client
    certificate, rejoins and runs its pod again. Catches a new token that a
    joining agent cannot use: with its certificate the agent would rejoin on
    that alone."""

    assert link.agent is not None
    write_agent_config(link, "B")
    run(["docker", "stop", "--time", "60", link.agent.container], timeout=120)
    for name in ("client-kubelet.crt", "client-kubelet.key"):
        remove_from_volume(link, link.agent, f"agent/{name}")
    since = _now()
    run(["docker", "start", link.agent.container])
    pod = f"link-ping-{AGENT_NAME}"
    wait_for(
        lambda: pod_running_since(pod_status(link, pod), since),
        timeout=300,
        interval=3,
        description=f"{pod} to run again on {AGENT_NAME}",
    )
    issued = run(
        [
            "docker",
            "exec",
            link.agent.container,
            "stat",
            "-c",
            "%Y",
            f"{K3S_DATA}/agent/client-kubelet.crt",
        ]
    )
    record.evidence.update(
        {
            "node_ready": node_ready(link.server.k3s, AGENT_NAME) if link.server else None,
            "kubelet_client_certificate_reissued": int(issued.stdout.strip())
            >= int(since.timestamp()),
            "pod_running_since_restart": True,
        }
    )
    if (
        not record.evidence["node_ready"]
        or not record.evidence["kubelet_client_certificate_reissued"]
    ):
        raise StepFailure(f"the agent did not rejoin on the new token: {record.evidence}")


# --- 5.8 ------------------------------------------------------------------


def copy_kubelet_credentials(link: Link, directory: Path) -> Path:
    """The agent's kubelet client certificate and key and its node password,
    the credentials an agent's disk holds, copied to the runner. Nothing
    prints their contents."""

    assert link.agent is not None
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    sources = {
        "client-kubelet.crt": f"{K3S_DATA}/agent/client-kubelet.crt",
        "client-kubelet.key": f"{K3S_DATA}/agent/client-kubelet.key",
        "node-password": "/etc/rancher/node/password",
    }
    for name, source in sources.items():
        target = directory / name
        target.touch(mode=0o600)
        target.write_text(
            run(["docker", "exec", link.agent.container, "cat", source]).stdout, encoding="utf-8"
        )
    return directory


def throwaway_csr() -> bytes:
    """A certificate request for a key made here and then dropped. The
    supervisor signs it as it signs an agent's own request, and returns no key."""

    key = ec.generate_private_key(ec.SECP256R1())
    request = (
        x509.CertificateSigningRequestBuilder()
        .subject_name(x509.Name([]))
        .sign(key, hashes.SHA256())
    )
    return request.public_bytes(serialization.Encoding.DER)


def kubelet_credential_status(link: Link, credentials: Path) -> dict[str, int]:
    """The status of three requests made from the runner with the kubelet
    credentials in `credentials`, as a lost disk's holder would make them:
    the agent's own Node from the API server, which the node authorizer admits;
    a kube-proxy certificate from the supervisor, which needs the certificate
    alone; and a kubelet certificate, which also needs the node password."""

    password = (credentials / "node-password").read_text(encoding="utf-8").strip()
    base = f"https://{SERVER_IP}:6443"
    with httpx.Client(verify=server_tls(link, credentials), trust_env=False, timeout=15) as client:
        return {
            "api_server_own_node": client.get(f"{base}/api/v1/nodes/{AGENT_NAME}").status_code,
            "supervisor_kube_proxy_certificate": client.post(
                f"{base}/v1-k3s/client-kube-proxy.crt", content=throwaway_csr()
            ).status_code,
            "supervisor_kubelet_certificate_with_node_password": client.post(
                f"{base}/v1-k3s/client-kubelet.crt",
                content=throwaway_csr(),
                headers={"K3s-Node-Name": AGENT_NAME, "K3s-Node-Password": password},
            ).status_code,
        }


def settled_status(link: Link, credentials: dict[str, Path]) -> dict[str, dict[str, int]]:
    """kubelet_credential_status for each set of credentials, once no request
    gets 503, which means the server is still starting."""

    def probe() -> dict[str, dict[str, int]] | None:
        codes = {
            label: kubelet_credential_status(link, path) for label, path in credentials.items()
        }
        return None if any(503 in by_request.values() for by_request in codes.values()) else codes

    return wait_for(probe, timeout=120, interval=3, description="the server to answer past 503")


def public_key(certificate_pem: str) -> bytes:
    certificate = x509.load_pem_x509_certificates(certificate_pem.encode())[0]
    return certificate.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )


def renewed_lease_since(link: Link, node: Node, since: dt.datetime) -> bool:
    """Whether the node's kubelet renewed its lease after `since`. A Ready
    condition alone can be one the kubelet posted before a restart."""

    assert link.server is not None
    renewed = link.server.k3s.kubectl(
        "get",
        "lease",
        node.name,
        "--namespace",
        "kube-node-lease",
        "--output=jsonpath={.spec.renewTime}",
        check=False,
    ).stdout.strip()
    return bool(renewed) and dt.datetime.fromisoformat(renewed.replace("Z", "+00:00")) > since


def node_file(node: Node, path: str) -> str:
    return run(["docker", "exec", node.container, "cat", path]).stdout


def fingerprint(pem: str) -> str:
    """The SHA-256 fingerprint of a bundle's first certificate, as openssl prints it."""

    return (
        x509.load_pem_x509_certificates(pem.encode())[0]
        .fingerprint(hashes.SHA256())
        .hex(":")
        .upper()
    )


def run_client_ca_helper(link: Link) -> subprocess.CompletedProcess[str]:
    """The role's client-CA helper, run as the runbook runs it on the server:
    as root, on the server's data, with its k3s binary and its API on the
    loopback address."""

    assert link.server is not None
    k3s = link.stack.workdir / "k3s"
    run(["docker", "cp", "--follow-link", f"{link.server.container}:/bin/k3s", str(k3s)])
    return run(
        [
            "docker",
            "run",
            "--rm",
            *link.labels,
            "--network",
            f"container:{link.server.container}",
            "--mount",
            f"type=volume,src={link.server.volume_at(K3S_DATA)},dst={K3S_DATA}",
            "--mount",
            f"type=bind,source={k3s},target=/usr/local/bin/k3s,readonly",
            "--mount",
            f"type=bind,source={ROTATE_CLIENT_CA_SOURCE},target={ROTATE_CLIENT_CA},readonly",
            link.tools_image,
            "sh",
            ROTATE_CLIENT_CA,
        ],
        check=False,
        timeout=300,
    )


async def check_lost_disk_before(link: Link, record: StepRecord) -> None:
    """Copies the agent's kubelet credentials, as a lost disk holds them, and
    presents them before the rotation: the API server and the supervisor admit
    them. Catches probes that would read as refused whatever the rotation did."""

    link.lost_disk = copy_kubelet_credentials(link, link.stack.workdir / "lost-disk")
    codes = settled_status(link, {"lost disk": link.lost_disk})["lost disk"]
    record.evidence["status_before_rotation"] = codes
    if set(codes.values()) != {200}:
        raise StepFailure(
            f"the agent's own credentials were not admitted before the rotation: {codes}"
        )


async def check_client_ca_rotation(link: Link, record: StepRecord) -> None:
    """Runs the role's client-CA helper against the server, then restarts the
    server, and the agent as soon as the server is ready, as the runbook does.
    Both nodes are Ready again, the server serves the CA the helper made, and
    the agent holds it. Catches a CA that K3s does not load, and a node that
    does not come back on it."""

    assert link.server is not None and link.agent is not None
    server_ca_path, agent_ca_path = (
        f"{K3S_DATA}/server/tls/client-ca.crt",
        f"{K3S_DATA}/agent/client-ca.crt",
    )
    before = node_file(link.server, server_ca_path)
    helper = run_client_ca_helper(link)
    made = next(
        (
            line.removeprefix("new client CA: ")
            for line in helper.stdout.splitlines()
            if line.startswith("new client CA: ")
        ),
        None,
    )
    record.evidence["helper"] = {
        "exit": helper.returncode,
        "stdout": helper.stdout.strip()[-600:],
        "stderr": helper.stderr.strip()[-600:],
    }
    if helper.returncode != 0 or made is None:
        raise StepFailure(f"the client-CA helper failed: {record.evidence['helper']}")
    restart(link.server)
    restarted = {link.server.name: _now()}
    if server_outcome(link) != "ready":
        raise StepFailure(
            "the server did not restart ready on the new client CA; its log is in the diagnostics"
        )
    # The agent stands for the host whose disk left custody: as the runbook
    # directs for that host, its new certificates take new keys.
    run(
        ["docker", "exec", link.agent.container, "sh", "-c", f"rm -f {K3S_DATA}/agent/client-*.key"]
    )
    restart(link.agent)
    restarted[link.agent.name] = _now()
    seconds_to_ready = {}
    for node in (link.server, link.agent):
        since = restarted[node.name]
        try:
            wait_for(
                lambda node=node, since=since: (
                    node_ready(link.server.k3s, node.name)
                    and renewed_lease_since(link, node, since)
                ),
                timeout=300,
                interval=2,
                description=f"{node.name} to be Ready on a lease renewed since its restart",
            )
        except TimeoutError as error:
            raise StepFailure(f"{node.name} is not Ready on the new client CA: {error}") from error
        seconds_to_ready[node.name] = round((_now() - since).total_seconds(), 1)
    after = node_file(link.server, server_ca_path)
    record.evidence.update(
        {
            "client_ca_sha256_before": fingerprint(before),
            "client_ca_sha256_after": fingerprint(after),
            "client_ca_sha256_the_helper_made": made,
            "agent_holds_the_server_client_ca": node_file(link.agent, agent_ca_path) == after,
            "seconds_from_restart_to_ready_by_node": seconds_to_ready,
        }
    )
    if (
        fingerprint(after) != made
        or after == before
        or not record.evidence["agent_holds_the_server_client_ca"]
    ):
        raise StepFailure(
            f"the cluster does not run on the client CA the helper made: {record.evidence}"
        )


async def check_lost_disk_refused(link: Link, record: StepRecord) -> None:
    """Presents the lost disk's credentials again: the API server and the
    supervisor refuse its certificate, with the node password too. The agent's
    certificate issued after the rotation, on a new key, gets 200 for the same
    requests. Catches a rotation that leaves the old certificate valid, as
    K3s's cross-signed rotation does."""

    assert link.lost_disk is not None
    current = copy_kubelet_credentials(link, link.stack.workdir / "issued-after-rotation")
    codes = settled_status(
        link, {"lost disk": link.lost_disk, "issued after the rotation": current}
    )
    new_key = public_key(
        (current / "client-kubelet.crt").read_text(encoding="utf-8")
    ) != public_key((link.lost_disk / "client-kubelet.crt").read_text(encoding="utf-8"))
    record.evidence.update(
        {"status_after_rotation": codes, "kubelet_certificate_on_a_new_key": new_key}
    )
    if set(codes["lost disk"].values()) != {401} or set(
        codes["issued after the rotation"].values()
    ) != {200}:
        raise StepFailure(
            f"expected 401 for every request with the lost disk's certificate and 200 with "
            f"the certificate issued after the rotation: {codes}"
        )
    if not new_key:
        raise StepFailure(
            "the agent's certificate issued after the rotation is on the lost disk's key"
        )


async def check_workload_after_rotation(link: Link, record: StepRecord) -> None:
    """A new pod that the scheduler places on the agent runs, and the API
    server execs into it through the agent's kubelet. Catches a scheduler left
    on a certificate the new CA refuses, and a kubelet that still trusts only
    the old client CA."""

    assert link.server is not None
    name = "link-after-client-ca"
    pod = {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": name, "namespace": "default"},
        "spec": {
            "nodeSelector": {"kubernetes.io/hostname": AGENT_NAME},
            "terminationGracePeriodSeconds": 0,
            "containers": [
                {
                    "name": "tools",
                    "image": link.tools_image,
                    "imagePullPolicy": "Never",
                    "command": ["sleep", "86400"],
                }
            ],
        },
    }
    kubectl = link.server.k3s.kubectl
    kubectl("apply", "-f", "-", input_text=json.dumps(pod))
    ready = kubectl(
        "wait",
        "--namespace",
        "default",
        "--for=condition=Ready",
        f"pod/{name}",
        "--timeout=180s",
        check=False,
    )
    placed = kubectl(
        "get",
        "pod",
        name,
        "--namespace",
        "default",
        "--output=jsonpath={.spec.nodeName}",
        check=False,
    ).stdout.strip()
    execed = kubectl("exec", "--namespace", "default", name, "--", "true", check=False)
    record.evidence.update(
        {
            "pod_ready": ready.returncode == 0,
            "scheduled_on": placed,
            "exec_exit": execed.returncode,
            "exec_stderr": execed.stderr.strip()[-300:],
        }
    )
    if not record.evidence["pod_ready"] or placed != AGENT_NAME or execed.returncode != 0:
        raise StepFailure(
            f"a new pod on the agent did not run or could not be reached: {record.evidence}"
        )


# --- 1.2 ------------------------------------------------------------------


def device_exists(node: Node, device: str) -> bool:
    return (
        run(
            ["docker", "exec", node.container, "test", "-e", f"/sys/class/net/{device}"],
            check=False,
        ).returncode
        == 0
    )


def in_namespace(
    link: Link, node: Node, script: str, input_text: str | None = None, check: bool = True
) -> subprocess.CompletedProcess[str]:
    """Runs `script` in the node's network namespace with the tools image's
    iproute2 and wg, which the K3s image lacks."""

    return run(
        [
            "docker",
            "run",
            "--rm",
            "--interactive",
            *link.labels,
            "--network",
            f"container:{node.container}",
            "--cap-add",
            "NET_ADMIN",
            link.tools_image,
            "sh",
            "-c",
            script,
        ],
        input_text=input_text,
        check=check,
        timeout=60,
    )


def switch_backend(link: Link, backend: str) -> dict[str, Any]:
    """The runbook's switch or rollback to `backend`: the server first, then
    the agent, each by the steps of the role's handler that recreates the
    flannel device. Returns what each node showed and how long its K3s was
    out."""

    assert link.server is not None and link.agent is not None
    flannel = link.flannel(backend)
    expected = {flannel["device"]: flannel["pod_mtu"], "FLANNEL_MTU": flannel["pod_mtu"]}
    shown: dict[str, Any] = {}
    for node in (link.server, link.agent):
        write_flannel_conf(link, node, backend)
        if node is link.server:
            write_server_config(link, link.agent_token)
        since = f"{time.time():.3f}"
        stop_k3s(node)
        deleted = [
            device
            for device in [flannel["device"], *flannel["other_devices"]]
            if device_exists(node, device)
        ]
        for device in deleted:
            run(["docker", "exec", node.container, "ip", "link", "delete", device])
        started = start_k3s(node)
        if node is link.server and server_outcome(link) != "ready":
            raise StepFailure(
                f"the server did not start on {backend}: "
                f"{fatal_line(node, since) or 'its log is in the diagnostics'}"
            )
        try:
            wait_for(
                lambda node=node, started=started: (
                    flannel_state(node, flannel["device"]) == expected
                    and renewed_lease_since(link, node, started)
                ),
                timeout=300,
                interval=3,
                description=f"{node.name} to run flannel on {backend} on a renewed lease",
            )
        except TimeoutError as error:
            raise StepFailure(
                f"{node.name} does not run flannel on {backend} at {expected}: read "
                f"{flannel_state(node, flannel['device'])}"
            ) from error
        left = [device for device in flannel["other_devices"] if device_exists(node, device)]
        shown[node.name] = {
            "devices_deleted": deleted,
            "flannel": expected,
            "other_backend_devices_left": left,
            "seconds_from_k3s_stop_to_a_renewed_lease": round(time.time() - float(since), 1),
        }
        if left:
            raise StepFailure(f"{node.name} still has {left} after the switch to {backend}")
    return shown


def backend_annotations(link: Link) -> dict[str, str | None]:
    assert link.server is not None
    items = json.loads(link.server.k3s.kubectl("get", "nodes", "--output=json").stdout)["items"]
    return {
        item["metadata"]["name"]: (item["metadata"].get("annotations") or {}).get(
            BACKEND_TYPE_ANNOTATION
        )
        for item in items
    }


def wireguard_device(link: Link, node: Node, device: str) -> dict[str, Any]:
    """`wg show` for the device: the port it listens on and its peers' endpoints."""

    port = in_namespace(link, node, f"wg show {device} listen-port").stdout.strip()
    # wg prints one line per peer: its public key, a tab and its endpoint.
    endpoints = in_namespace(link, node, f"wg show {device} endpoints").stdout.split()[1::2]
    return {"listen_port": int(port), "endpoints": sorted(endpoints)}


def require_backend(link: Link, record: StepRecord, backend: str) -> None:
    """The runbook's outcome checks: every Node's flannel annotation names the
    backend's Type, and on WireGuard each node's flannel device listens on the
    role's port with the other node as its one peer."""

    assert link.server is not None and link.agent is not None
    flannel = link.flannel(backend)
    annotated = {SERVER_NAME: flannel["type"], AGENT_NAME: flannel["type"]}
    try:
        wait_for(
            lambda: backend_annotations(link) == annotated,
            timeout=120,
            interval=3,
            description=f"every Node's {BACKEND_TYPE_ANNOTATION} to read {flannel['type']}",
        )
    except TimeoutError as error:
        raise StepFailure(
            f"the Nodes' {BACKEND_TYPE_ANNOTATION} is not {flannel['type']}: "
            f"{backend_annotations(link)}"
        ) from error
    record.evidence["backend_annotation_by_node"] = annotated
    if backend != WIREGUARD:
        return
    port = flannel["port"]
    peered = {
        link.server.name: {"listen_port": port, "endpoints": [f"{AGENT_IP}:{port}"]},
        link.agent.name: {"listen_port": port, "endpoints": [f"{SERVER_IP}:{port}"]},
    }

    def shown() -> dict[str, Any]:
        return {
            node.name: wireguard_device(link, node, flannel["device"])
            for node in (link.server, link.agent)
        }

    try:
        wait_for(
            lambda: shown() == peered,
            timeout=120,
            interval=3,
            description=f"each {flannel['device']} to peer with the other node",
        )
    except TimeoutError as error:
        raise StepFailure(
            f"{flannel['device']} does not listen on {port} with the other node as its peer: "
            f"{shown()}"
        ) from error
    record.evidence["wg_show_by_node"] = peered


def ping_pod_containers(link: Link) -> dict[str, list[str | None]]:
    return {
        pod: [
            status.get("containerID")
            for status in pod_status(link, pod).get("containerStatuses") or []
        ]
        for pod in ping_pods(link).values()
    }


def restart_ping_pods(link: Link) -> None:
    """The runbook's restart of the workloads on the pod network, for the ping pods."""

    assert link.server is not None
    link.server.k3s.kubectl(
        "delete",
        "pod",
        "--namespace",
        "default",
        "--wait=true",
        "--timeout=120s",
        *ping_pods(link).values(),
    )
    start_ping_pods(link)


@contextmanager
def capture(link: Link, node: Node, interface: str, name: str, expression: str) -> Iterator[Path]:
    """Captures the packets `expression` matches on the node's `interface`
    while the block runs, with tcpdump in the node's network namespace.
    tcpdump's closing counts land beside the capture (tcpdump_counts)."""

    directory = link.stack.workdir / "captures"
    directory.mkdir(exist_ok=True)
    container = f"exo-link-capture-{link.stack.run_id}-{name}"
    run(
        [
            "docker",
            "run",
            "--detach",
            "--name",
            container,
            *link.labels,
            "--network",
            f"container:{node.container}",
            "--cap-add",
            "NET_ADMIN",
            "--cap-add",
            "NET_RAW",
            "--mount",
            f"type=bind,source={directory},target=/captures",
            # Immediate mode: by default libpcap hands packets over a block at a time, after up to a second, and
            # tcpdump drops the unfinished block when it stops, which can be every packet of a short exchange.
            link.tools_image,
            "tcpdump",
            "-i",
            interface,
            "-nn",
            "--immediate-mode",
            "-U",
            "-Z",
            "root",
            "-w",
            f"/captures/{name}.pcap",
            expression,
        ]
    )
    try:

        def listening() -> bool:
            logs = run(["docker", "logs", container], check=False)
            # tcpdump's own notice once it captures.
            return "listening on" in logs.stdout + logs.stderr

        try:
            wait_for(
                listening, timeout=30, interval=1, description=f"tcpdump on {node.name} {interface}"
            )
        except TimeoutError as error:
            logs = run(["docker", "logs", container], check=False)
            raise StepFailure(
                f"tcpdump did not start on {node.name} {interface}: "
                f"{(logs.stdout + logs.stderr)[-400:]}"
            ) from error
        yield directory / f"{name}.pcap"
    finally:
        run(["docker", "stop", "--time", "10", container], check=False, timeout=60)
        logs = run(["docker", "logs", container], check=False)
        (directory / f"{name}.tcpdump.txt").write_text(logs.stdout + logs.stderr, encoding="utf-8")
        run(["docker", "rm", "--force", container], check=False, timeout=60)


def tcpdump_counts(pcap: Path) -> list[str]:
    """tcpdump's own counts when the capture stopped: packets captured,
    received by the filter and dropped by the kernel."""

    log = pcap.with_suffix(".tcpdump.txt")
    lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return [line.strip() for line in lines if "packets" in line]


def read_capture(link: Link, pcap: Path, *arguments: str) -> str:
    mount = f"type=bind,source={pcap.parent},target=/captures,readonly"
    return run(
        [
            "docker",
            "run",
            "--rm",
            *link.labels,
            "--mount",
            mount,
            link.tools_image,
            "tcpdump",
            "-nn",
            "-r",
            f"/captures/{pcap.name}",
            *arguments,
        ]
    ).stdout


def packet_counts(link: Link, pcap: Path, filters: dict[str, str]) -> dict[str, int]:
    """How many packets in `pcap` each BPF filter matches, by tcpdump's own
    count: tcpdump prints a VXLAN packet and the frame inside it on two lines."""

    return {
        category: int(read_capture(link, pcap, "--count", expression).split()[0])
        for category, expression in filters.items()
    }


def first_packets(link: Link, pcap: Path, expression: str) -> list[str]:
    """The first five packets `expression` matches, as tcpdump prints them."""

    return read_capture(link, pcap, "-c", "5", expression).splitlines()


def link_filters(link: Link) -> dict[str, str]:
    """Each flannel backend's port, the host network's and everything else."""

    vxlan, wireguard = (
        f"udp port {link.flannel(backend)['port']}" for backend in (VXLAN, WIREGUARD)
    )
    return {
        VXLAN: vxlan,
        WIREGUARD: wireguard,
        "host network": HOST_NETWORK_FILTER,
        "other": f"not ({vxlan} or {wireguard} or {HOST_NETWORK_FILTER})",
    }


def capture_findings(packets: dict[str, int], marker_seen: bool, backend: str) -> list[str]:
    """What a capture on the link during a cross-node HTTP exchange shows
    wrong for pods on `backend`. On VXLAN the response must cross in clear,
    which proves the capture sees pod traffic at all. On WireGuard it must
    cross only inside flannel's WireGuard."""

    other_backend = WIREGUARD if backend == VXLAN else VXLAN
    findings = []
    if not packets[backend]:
        findings.append(f"no {backend} packet, so the capture did not see the pod traffic")
    if packets[other_backend]:
        findings.append(f"{packets[other_backend]} {other_backend} packets")
    if backend == VXLAN and not marker_seen:
        findings.append(
            "the HTTP response is not in clear inside VXLAN, so this capture would miss a leak"
        )
    if backend == WIREGUARD and marker_seen:
        findings.append("the HTTP response crossed the link in clear")
    if backend == WIREGUARD and packets["other"]:
        findings.append(
            f"{packets['other']} packets outside flannel's WireGuard and the host network"
        )
    return findings


def latency_summary(seconds: list[float]) -> dict[str, float | int]:
    ordered = sorted(seconds)
    return {
        "requests": len(ordered),
        "median_ms": round(statistics.median(ordered) * 1000, 2),
        "p95_ms": round(ordered[math.ceil(0.95 * len(ordered)) - 1] * 1000, 2),
    }


def cross_node_http(link: Link, record: StepRecord, backend: str) -> list[str]:
    """Captures on the agent's link while the server's ping pod fetches a
    random marker from the agent's over HTTP, once for the body and
    TIMED_REQUESTS times for the latency. Records the capture summary and the
    timings, and returns the capture's findings."""

    assert link.agent is not None
    pods = ping_pods(link)
    client, served = pods[SERVER_NAME], pods[AGENT_NAME]
    start_ping_pods(link)
    marker = secrets.token_hex(16)
    if in_pod(link, served, "sh", "-c", f"printf %s {marker} > /www/probe").returncode != 0:
        raise StepFailure(f"could not write the marker in {served}")
    url = f"http://{pod_status(link, served)['podIP']}:{HTTP_PORT}/probe"
    between_nodes = f"ip and host {SERVER_IP} and host {AGENT_IP}"
    with capture(link, link.agent, "eth0", f"http-{backend}", between_nodes) as pcap:
        body = in_pod(link, client, "curl", "-sS", "--max-time", "10", url)
        timed = in_pod(
            link,
            client,
            "sh",
            "-c",
            f"for i in $(seq {TIMED_REQUESTS}); do curl -sS --max-time 10 "
            f'-o /dev/null -w "%{{http_code}} %{{time_total}}\\n" {url}; done',
        )
    filters = link_filters(link)
    packets = packet_counts(link, pcap, filters)
    marker_seen = marker.encode() in pcap.read_bytes()
    answers = [line.split() for line in timed.stdout.splitlines() if line.strip()]
    seconds = [float(answer[1]) for answer in answers if answer[0] == "200"]
    other_first = first_packets(link, pcap, filters["other"]) if packets["other"] else []
    record.evidence.update(
        {
            "capture": {
                "interface": f"{AGENT_NAME} eth0",
                "filter": between_nodes,
                "packets_by_port": packets,
                "http_marker_in_clear": marker_seen,
                "other_packets_first": other_first,
                "tcpdump": tcpdump_counts(pcap),
            },
            "http_body_is_the_marker": body.stdout == marker,
            "timed_requests_answered_200": f"{len(seconds)} of {TIMED_REQUESTS}",
        }
    )
    if body.stdout != marker or len(seconds) != TIMED_REQUESTS:
        raise StepFailure(
            f"the HTTP request between the pods failed: {body.stderr.strip()[-300:]} "
            f"{timed.stderr.strip()[-300:]}"
        )
    latency = link.report.measurements.setdefault(
        "cross_node_http_request",
        {
            "source": f"curl time_total of {TIMED_REQUESTS} sequential requests from {client} to {served}",
            "scope": "both nodes share one runner's kernel and CPU: compares the backends on this runner, "
            "not a production figure",
        },
    )
    latency[backend] = {"check": record.number, **latency_summary(seconds)}
    return capture_findings(packets, marker_seen, backend)


async def check_vxlan_capture(link: Link, record: StepRecord) -> None:
    """On VXLAN, a capture on the agent's link holds the cross-node HTTP
    response in clear inside VXLAN, and times the requests before the switch.
    Catches a capture that cannot see pod traffic, on which the WireGuard
    capture would pass and prove nothing."""

    findings = cross_node_http(link, record, VXLAN)
    if findings:
        raise StepFailure("; ".join(findings))


async def check_switch_to_wireguard(link: Link, record: StepRecord) -> None:
    """The runbook's switch, server first: each node runs flannel-wg at the
    role's WireGuard pod MTU with no flannel.1, every Node's annotation names
    WireGuard, and each flannel-wg listens on the role's port with the other
    node as its one peer. The ping pods run on, at their old MTU, until the
    workload restart. Catches a switch that leaves a node on VXLAN or on
    flannel.1's routes, and a K3s restart that recreates pods, which would
    hide why the runbook restarts the workloads."""

    before = ping_pod_containers(link)
    record.evidence["nodes"] = switch_backend(link, WIREGUARD)
    require_backend(link, record, WIREGUARD)
    kept = ping_pod_containers(link) == before
    record.evidence.update(
        {
            "ping_pods_kept_their_containers": kept,
            "ping_pod_eth0_mtu_before_the_workload_restart": {
                pod: in_pod(link, pod, "cat", "/sys/class/net/eth0/mtu").stdout.strip()
                for pod in ping_pods(link).values()
            },
        }
    )
    if not kept:
        raise StepFailure(
            "the K3s restarts recreated the ping pods, so the rehearsal does not keep pods on "
            "their old MTU as a host does"
        )


async def check_wireguard_pods(link: Link, record: StepRecord) -> None:
    """After the runbook's workload restart, a pod on each node has eth0 at
    the role's WireGuard pod MTU, and a ping of that full size with
    fragmentation forbidden crosses between the nodes both ways. Catches pod
    traffic between the nodes that flannel-wg drops."""

    restart_ping_pods(link)
    require_pod_traffic(link, record, link.flannel(WIREGUARD)["pod_mtu"])


async def check_wireguard_capture(link: Link, record: StepRecord) -> None:
    """A capture on the agent's link while the pods exchange HTTP holds
    flannel's WireGuard UDP and host-network traffic only: no VXLAN packet,
    no other packet and no HTTP in clear. Times the requests after the
    switch. Catches pod traffic that leaves a node unencrypted."""

    findings = cross_node_http(link, record, WIREGUARD)
    if findings:
        raise StepFailure("; ".join(findings))


def underlay_up(link: Link, node: Node, peer: Node, private_key: str, peer_public_key: str) -> None:
    """The role's private-link WireGuard interface in the node's namespace,
    peered with `peer` over the underlay, and every packet to the peer's node
    address routed into it."""

    interface, port = link.role["wireguard_interface"], link.role["wireguard_port"]
    in_namespace(
        link,
        node,
        "\n".join(
            [
                "set -e",
                f"ip link add {interface} type wireguard",
                f"wg set {interface} listen-port {port} fwmark {UNDERLAY_MARK} private-key /dev/stdin peer "
                f"{peer_public_key} endpoint {UNDERLAY_IPS[peer.name]}:{port} allowed-ips {peer.ip}/32",
                f"ip link set dev {interface} mtu {link.role['wireguard_mtu']} up",
                f"ip route add {peer.ip}/32 dev {interface} src {node.ip} table {UNDERLAY_TABLE}",
                f"ip rule add not fwmark {UNDERLAY_MARK} table {UNDERLAY_TABLE} priority {UNDERLAY_PRIORITY}",
            ]
        ),
        input_text=private_key + "\n",
    )


def underlay_down(link: Link) -> None:
    interface = link.role["wireguard_interface"]
    for node in (link.server, link.agent):
        if node is None:
            continue
        in_namespace(
            link,
            node,
            f"ip rule del not fwmark {UNDERLAY_MARK} table {UNDERLAY_TABLE} "
            f"priority {UNDERLAY_PRIORITY}; ip link delete {interface}",
            check=False,
        )
        run(
            ["docker", "network", "disconnect", "--force", link.underlay, node.container],
            check=False,
        )
    run(["docker", "network", "rm", link.underlay], check=False)
    link.underlay = ""


def wireguard_keys() -> tuple[str, str]:
    """A private key and its public key, base64 as wg reads them."""

    key = x25519.X25519PrivateKey.generate()
    private = key.private_bytes(
        serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption()
    )
    public = key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    return base64.b64encode(private).decode(), base64.b64encode(public).decode()


async def check_wireguard_underlay(link: Link, record: StepRecord) -> None:
    """With every packet between the node addresses inside a WireGuard
    private link at the role's port and MTU, as on a host outside the
    provider's network: both WireGuard devices listen in one namespace, a pod
    ping at the pod MTU with fragmentation forbidden crosses both layers both
    ways, one a byte larger is refused, and no packet inside the private link
    is fragmented. Catches a flannel port that collides with the private
    link's, and a pod MTU that leaves no room for flannel's WireGuard inside
    the private link's."""

    assert link.server is not None and link.agent is not None
    flannel, interface = link.flannel(WIREGUARD), link.role["wireguard_interface"]
    # WireGuard's default MTU is the Internet's 1500 less its own worst-case
    # overhead, the same kernel WireGuard's 80 bytes flannel's backend allows.
    underlay_mtu = link.role["wireguard_mtu"] + flannel["overhead"]
    keys = {node.name: wireguard_keys() for node in (link.server, link.agent)}
    # Internal: no gateway, so the nodes keep their default route.
    link.underlay = f"{link.stack.network}-wg"
    run(
        [
            "docker",
            "network",
            "create",
            *link.labels,
            "--internal",
            "--subnet",
            UNDERLAY_SUBNET,
            "--ip-range",
            UNDERLAY_DYNAMIC_RANGE,
            "--opt",
            f"com.docker.network.driver.mtu={underlay_mtu}",
            link.underlay,
        ]
    )
    try:
        pairs = ((link.server, link.agent), (link.agent, link.server))
        for node, _ in pairs:
            run(
                [
                    "docker",
                    "network",
                    "connect",
                    "--ip",
                    UNDERLAY_IPS[node.name],
                    link.underlay,
                    node.container,
                ]
            )
        for node, peer in pairs:
            underlay_up(link, node, peer, keys[node.name][0], keys[peer.name][1])
        routes = {
            node.name: json.loads(in_namespace(link, node, f"ip -json route get {peer.ip}").stdout)[
                0
            ]["dev"]
            for node, peer in pairs
        }
        # wg prints one line per device: its name, a tab and its port.
        ports = {
            node.name: dict(
                line.split()
                for line in in_namespace(link, node, "wg show all listen-port").stdout.splitlines()
            )
            for node, _ in pairs
        }
        pod_mtu = link.flannel(WIREGUARD)["pod_mtu"]
        with capture(link, link.agent, interface, "underlay", "ip") as pcap:
            at_pod_mtu, one_byte_larger = (
                pod_df_pings(link, pod_mtu),
                pod_df_pings(link, pod_mtu + 1),
            )
        inside = {
            "flannel WireGuard": f"udp port {flannel['port']}",
            "fragments": "ip[6:2] & 0x3fff != 0",
        }
        packets = packet_counts(link, pcap, inside)
        fragments_first = (
            first_packets(link, pcap, inside["fragments"]) if packets["fragments"] else []
        )
        record.evidence.update(
            {
                "underlay_mtu": underlay_mtu,
                "route_to_the_other_node_by_node": routes,
                "wireguard_listen_port_by_node": ports,
                "df_ping_passed_by_packet_bytes": {
                    str(pod_mtu): at_pod_mtu,
                    str(pod_mtu + 1): one_byte_larger,
                },
                "capture": {
                    "interface": f"{AGENT_NAME} {interface}",
                    "packets": packets,
                    "fragments_first": fragments_first,
                    "tcpdump": tcpdump_counts(pcap),
                },
            }
        )
    finally:
        underlay_down(link)
    expected_ports = {
        flannel["device"]: str(flannel["port"]),
        interface: str(link.role["wireguard_port"]),
    }
    findings = [
        f"{name} routes the other node through {device}"
        for name, device in routes.items()
        if device != interface
    ]
    findings += [
        f"{name} listens on {shown}, not {expected_ports}"
        for name, shown in ports.items()
        if shown != expected_ports
    ]
    if not all(at_pod_mtu.values()):
        findings.append(f"a {pod_mtu}-byte pod ping did not cross both layers: {at_pod_mtu}")
    if any(one_byte_larger.values()):
        findings.append(f"a {pod_mtu + 1}-byte pod ping crossed: {one_byte_larger}")
    if not packets["flannel WireGuard"]:
        findings.append(
            "no flannel WireGuard packet inside the private link, so the pings did not cross it"
        )
    if packets["fragments"]:
        findings.append(f"{packets['fragments']} fragmented packets inside the private link")
    if findings:
        raise StepFailure("; ".join(findings))


async def check_rollback(link: Link, record: StepRecord) -> None:
    """The runbook's rollback by the same steps: each node runs flannel.1 at
    the role's VXLAN pod MTU with no flannel-wg, every Node's annotation names
    VXLAN, and after the workload restart a full-size pod ping crosses both
    ways. Catches a rollback that leaves a node on WireGuard or on
    flannel-wg's routes, which would cut pod traffic between the nodes."""

    record.evidence["nodes"] = switch_backend(link, VXLAN)
    require_backend(link, record, VXLAN)
    restart_ping_pods(link)
    require_pod_traffic(link, record, link.flannel(VXLAN)["pod_mtu"])


# --- 4.1 ------------------------------------------------------------------


def copy_server_token_state(link: Link, target: Path) -> Path:
    """The server-token state K3s writes, copied for the role's guard."""

    assert link.server is not None
    target.touch(mode=0o600)
    target.write_text(
        run(["docker", "exec", link.server.container, "cat", f"{K3S_DATA}/server/token"]).stdout,
        encoding="utf-8",
    )
    target.chmod(0o600)
    return target


def run_server_token_guard(
    link: Link, state_file: Path, selected_token: str, workdir: Path
) -> subprocess.CompletedProcess[str]:
    """The validate.yml guard's three tasks, taken by name and run by the pinned ansible-core."""

    validate = yaml.safe_load((ROLE / "tasks/validate.yml").read_text(encoding="utf-8"))
    names = {
        "Read the digest of the server token K3s runs on",
        "Hash the selected server token",
        "Refuse a server token change outside a rotation",
    }
    tasks = [task for task in validate if task.get("name") in names]
    if len(tasks) != 3:
        raise RuntimeError("validate.yml no longer carries the three server-token guard tasks")
    play = workdir / "server-token-guard.yml"
    play.write_text(
        yaml.safe_dump(
            [
                {
                    "hosts": "localhost",
                    "gather_facts": False,
                    "vars": {
                        "ansible_python_interpreter": "{{ ansible_playbook_python }}",
                        "k3s_server_token": selected_token,
                        "k3s_server_token_state_file": str(state_file),
                    },
                    "vars_files": [str(ROLE / "defaults/main.yml")],
                    "tasks": tasks,
                }
            ]
        ),
        encoding="utf-8",
    )
    return run(
        [
            "uvx",
            "--from",
            f"ansible-core=={tool_version('ANSIBLE_CORE_VERSION')}",
            "ansible-playbook",
            "-i",
            "localhost,",
            "-c",
            "local",
            str(play),
        ],
        cwd=workdir,
        check=False,
        timeout=600,
    )


def rotation_workdir(link: Link) -> Path:
    if link.rotation_workdir is None:
        root = Path("/dev/shm")
        if not root.is_dir():
            raise StepFailure(
                "/dev/shm is unavailable; the rotation script requires a tmpfs workdir"
            )
        path = root / f"exomem-k3s-link-rotation-{link.stack.run_id}"
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        link.rotation_workdir = path
    return link.rotation_workdir


def rotation_transport(link: Link) -> list[str]:
    """The tools image in the server's network namespace, with the server's own
    data, binary, admin kubeconfig and re-save helper, ending in `sh -c`."""

    assert link.server is not None
    workdir = rotation_workdir(link)
    k3s = link.stack.workdir / "k3s"
    if not k3s.exists():
        run(["docker", "cp", "--follow-link", f"{link.server.container}:/bin/k3s", str(k3s)])
    kubeconfig = workdir / "k3s.yaml"
    if not kubeconfig.exists():
        run(
            [
                "docker",
                "cp",
                "--follow-link",
                f"{link.server.container}:/etc/rancher/k3s/k3s.yaml",
                str(kubeconfig),
            ]
        )
        kubeconfig.chmod(0o600)
    return [
        "docker",
        "run",
        "--rm",
        "-i",
        *link.labels,
        "--network",
        f"container:{link.server.container}",
        "--mount",
        f"type=volume,src={link.server.volume_at(K3S_DATA)},dst={K3S_DATA}",
        "--mount",
        f"type=bind,source={k3s},target=/usr/local/bin/k3s,readonly",
        "--mount",
        f"type=bind,source={kubeconfig},target=/etc/rancher/k3s/k3s.yaml,readonly",
        "--mount",
        f"type=bind,source={RESAVE_SOURCE},target={RESAVE},readonly",
        link.tools_image,
        "sh",
        "-c",
    ]


def rotation_escrow(link: Link) -> Path:
    escrow = rotation_workdir(link) / "escrow"
    escrow.mkdir(mode=0o700, exist_ok=True)
    if not link.initial_server_token:
        link.initial_server_token = link.server_token
    if not link.rotated_server_token:
        link.rotated_server_token = secrets.token_hex(24)
    for version, token in (("v1", link.initial_server_token), ("v2", link.rotated_server_token)):
        path = escrow / f"k3s-server-token.{version}"
        path.write_text(token + "\n", encoding="utf-8")
        path.chmod(0o600)
    return escrow


def run_rotation_step(link: Link, step: str) -> subprocess.CompletedProcess[str]:
    """One operator-script step through the rehearsal transport. Its stdout is
    contractually content-free and is the only output recorded."""

    workdir = rotation_workdir(link)
    if not link.rotation_since:
        link.rotation_since = _now().isoformat()
    command = [
        sys.executable,
        str(images.REPO_ROOT / "infra/scripts/rotate_k3s_credentials.py"),
        "step",
        step,
        "--version",
        "v2",
        "--previous-version",
        "v1",
        "--server",
        SERVER_IP,
        "--since",
        link.rotation_since,
        "--work-dir",
        str(workdir),
        "--repo-root",
        str(images.REPO_ROOT),
        "--node-command",
        json.dumps(rotation_transport(link)),
        "--escrow-source",
        f"plain-dir:{rotation_escrow(link)}",
        "--group-vars",
        str(images.REPO_ROOT / "infra/ansible/group_vars/hosted_nodes.example.yml"),
    ]
    return run(command, check=False, timeout=600)


def require_rotation_step(link: Link, step: str, record: StepRecord, expected: str) -> str:
    result = run_rotation_step(link, step)
    lines = result.stdout.splitlines()
    record.evidence[f"rotation_{step}"] = {"exit": result.returncode, "stdout": lines}
    if result.returncode != 0 or not any(expected in line for line in lines):
        raise StepFailure(
            f"rotation step {step} did not complete as expected: exit {result.returncode}, {lines}"
        )
    return result.stdout


async def check_guard_accepts_running_server_token(link: Link, record: StepRecord) -> None:
    """The role's guard accepts the token the server runs. Catches a guard
    whose full-token or bare-token handling refuses every healthy converge."""

    workdir = rotation_workdir(link)
    state = copy_server_token_state(link, workdir / "server-token-state.v1")
    result = run_server_token_guard(link, state, link.server_token, workdir)
    record.evidence["guard"] = {
        "exit": result.returncode,
        "state_read_from": f"{K3S_DATA}/server/token",
    }
    if result.returncode != 0:
        raise StepFailure("the guard refused the token the server runs")


async def check_rotation_rotates_server_token(link: Link, record: StepRecord) -> None:
    """The rotation script rotates the server token; the token file then holds
    it and the server starts on it. Catches a token-file server that never uses
    the rotated token, or a rotation transport that cannot reach K3s."""

    assert link.server is not None
    require_rotation_step(
        link, "14-rotate-server-token", record, "step 14-rotate-server-token: done"
    )
    write_server_token(link, link.rotated_server_token)
    since = restart(link.server)
    outcome = server_outcome(link)
    record.evidence["first_restart_after_rotation"] = outcome
    if outcome != "ready":
        raise StepFailure(
            f"the server did not start on the rotated token: {fatal_line(link.server, since)}"
        )


async def check_resave_after_server_token_rotation(link: Link, record: StepRecord) -> None:
    """After the script's re-save, a second restart is ready and logs no
    newer-than-datastore fatal. Catches bootstrap data still encrypted or
    formatted for the old server token."""

    assert link.server is not None
    require_rotation_step(link, "16a-resave", record, "step 16a-resave: done")
    since = restart(link.server)
    outcome = server_outcome(link)
    fatal = fatal_line(link.server, since)
    record.evidence["second_restart_after_resave"] = outcome
    record.evidence["newer_than_datastore_since_restart"] = fatal is not None
    if outcome != "ready" or fatal is not None:
        raise StepFailure(f"the second restart did not prove the re-save: {outcome}, {fatal}")


async def check_server_token_probe(link: Link, record: StepRecord) -> None:
    """The rotation script and an independent probe both see the old server
    token refused and the new one admitted. Catches a rotation that leaves the
    old server token valid."""

    stdout = require_rotation_step(link, "17-probe-tokens", record, "old 401, new 200")
    context = server_tls(link)

    def probe() -> dict[str, int] | None:
        with httpx.Client(verify=context, trust_env=False, timeout=15) as client:
            codes = {
                version: client.get(
                    f"https://{SERVER_IP}:6443/v1-k3s/readyz", auth=("server", token)
                ).status_code
                for version, token in (
                    (
                        "v1",
                        rotation_escrow(link)
                        .joinpath("k3s-server-token.v1")
                        .read_text(encoding="utf-8")
                        .strip(),
                    ),
                    ("v2", link.rotated_server_token),
                )
            }
        return None if 503 in codes.values() else codes

    codes = wait_for(
        probe, timeout=180, interval=3, description="the supervisor to answer past 503"
    )
    record.evidence["script_stdout"] = stdout.splitlines()
    record.evidence["runner_readyz_status"] = codes
    if codes != {"v1": 401, "v2": 200}:
        raise StepFailure(f"the runner probe did not prove old refusal and new admission: {codes}")


async def check_guard_refuses_stale_server_token(link: Link, record: StepRecord) -> None:
    """After rotation, the guard refuses the stale v1 selection without printing
    either token, and accepts v2. Catches a guard that compares the wrong value
    or leaks the tokens it is given."""

    workdir = rotation_workdir(link)
    state = copy_server_token_state(link, workdir / "server-token-state.rotated")
    old = rotation_escrow(link).joinpath("k3s-server-token.v1").read_text(encoding="utf-8").strip()
    stale = run_server_token_guard(link, state, old, workdir)
    current = run_server_token_guard(link, state, link.rotated_server_token, workdir)
    output = stale.stdout + stale.stderr + current.stdout + current.stderr
    record.evidence["stale_selection_exit"] = stale.returncode
    record.evidence["current_selection_exit"] = current.returncode
    record.evidence["refusal_names_correction"] = (
        "rotate first with infra/scripts/rotate_k3s_credentials.py" in output
    )
    record.evidence["tokens_in_guard_output"] = old in output or link.rotated_server_token in output
    if (
        stale.returncode == 0
        or current.returncode != 0
        or not record.evidence["refusal_names_correction"]
    ):
        raise StepFailure("the guard did not refuse the stale selection and accept the running one")
    if record.evidence["tokens_in_guard_output"]:
        raise StepFailure("the guard printed a token")


CHECKS: list[tuple[str, str, Callable[[Link, StepRecord], Awaitable[None]]]] = [
    ("6.5", "the agent's link carries 1400 bytes and drops 1450", check_link),
    ("6.5", "flannel.1 and FLANNEL_MTU at the role's pod MTU on both nodes", check_flannel_devices),
    ("6.5", "full-MTU pod traffic crosses the link both ways", check_pods),
    ("5.7", "a second server restart after an agent-token change", check_restart_hazard),
    ("5.7", "the re-save keeps the server token and clears the fatal", check_resave),
    ("5.7", "the old agent token is refused, the new one admitted", check_token_probe),
    ("5.7", "the agent rejoins on the new token alone", check_agent_rejoin),
    (
        "5.8",
        "a lost disk's kubelet certificate and node password work before the rotation",
        check_lost_disk_before,
    ),
    (
        "5.8",
        "the client-CA rotation loads a new CA, and both nodes are Ready on it",
        check_client_ca_rotation,
    ),
    (
        "5.8",
        "the lost disk's certificate is refused, one issued after the rotation admitted",
        check_lost_disk_refused,
    ),
    (
        "5.8",
        "a new pod schedules on the agent, and the API server execs into it",
        check_workload_after_rotation,
    ),
    ("1.2", "on VXLAN, a capture on the link holds pod HTTP in clear", check_vxlan_capture),
    (
        "1.2",
        "the switch to wireguard-native, server first, keeps the pods",
        check_switch_to_wireguard,
    ),
    ("1.2", "after the workload restart, full-MTU pod traffic crosses", check_wireguard_pods),
    ("1.2", "a capture on the link holds only flannel's WireGuard", check_wireguard_capture),
    (
        "1.2",
        "inside a WireGuard link, pod-MTU probes cross, one byte more refused",
        check_wireguard_underlay,
    ),
    ("1.2", "the rollback to VXLAN, and full-MTU pod traffic crosses again", check_rollback),
    (
        "4.1",
        "the role's guard accepts the token the server runs",
        check_guard_accepts_running_server_token,
    ),
    (
        "4.1",
        "the rotation script rotates the server token and the server starts on it",
        check_rotation_rotates_server_token,
    ),
    ("4.1", "a second start after the re-save works", check_resave_after_server_token_rotation),
    ("4.1", "the old server token is refused, the new one admitted", check_server_token_probe),
    ("4.1", "the role's guard refuses the stale selection", check_guard_refuses_stale_server_token),
]


async def run_check(
    link: Link,
    number: int,
    task: str,
    name: str,
    body: Callable[[Link, StepRecord], Awaitable[None]],
) -> None:
    record = StepRecord(number=number, name=f"{task} {name}")
    tasks = sorted({task, BUILDS_ON.get(task, task)})
    earlier = [check for check in link.report.checks if check.name.split(" ", 1)[0] in tasks]
    link.report.checks.append(record)
    if any(check.status != PASSED for check in earlier):
        record.failure = {
            "message": f"blocked: an earlier {' or '.join(tasks)} check did not pass, and this one runs "
            "on the state it leaves"
        }
        print(f"[k3s-link] check {number} {record.name}: blocked", flush=True)
        return
    record.started_at = _now().isoformat()
    began = time.monotonic()
    print(f"[k3s-link] check {number} {record.name}: start", flush=True)
    try:
        await body(link, record)
        record.status = PASSED
    except Exception as error:  # noqa: BLE001 - recorded as the check's failure
        record.status = FAILED
        record.failure = failure_record(error)
    record.seconds = round(time.monotonic() - began, 1)
    print(
        f"[k3s-link] check {number} {record.name}: {record.status} in {record.seconds}s "
        f"{(record.failure or {}).get('message', '')[:1500]}",
        flush=True,
    )


async def run_link(args: argparse.Namespace) -> int:
    run_id = secrets.token_hex(4)
    workdir = (
        args.workdir or Path(os.environ.get("RUNNER_TEMP", "/tmp")) / f"exomem-k3s-link-{run_id}"
    )
    workdir.mkdir(parents=True, exist_ok=True)
    labels = ["--label", args.label] if args.label else []
    image_labels = ["--label", args.image_label] if args.image_label else []
    report = DrillReport(run_id=run_id, schema=SCHEMA)
    report.adaptations.extend(ADAPTATIONS)
    report.inputs = {
        "exomem_commit": run(
            ["git", "-C", str(images.REPO_ROOT), "rev-parse", "HEAD"]
        ).stdout.strip(),
        "exomem_worktree_clean": run(
            ["git", "-C", str(images.REPO_ROOT), "status", "--porcelain"]
        ).stdout.strip()
        == "",
        "k3s_image": images.K3S,
        "environment": infra.environment_facts(),
    }
    stack = infra.Stack(
        run_id=run_id,
        workdir=workdir,
        network="",
        subnet=SUBNET,
        k3s=None,
        postgres=None,
        object_store=None,
    )  # type: ignore[arg-type]
    link = Link(report=report, stack=stack, labels=labels)
    code = 2
    try:
        with stage(report, "inputs"):
            link.role, link.confs = render_role(workdir)
            version = image_k3s_version(labels)
            report.inputs.update(
                {
                    "k3s_image_version": version,
                    "role_values": link.role,
                    "role_values_source": "infra/ansible/roles/k3s/defaults/main.yml, evaluated by ansible-core "
                    + tool_version("ANSIBLE_CORE_VERSION"),
                    "flannel_conf": {
                        backend: json.loads(conf.read_text(encoding="utf-8"))
                        for backend, conf in link.confs.items()
                    },
                }
            )
            require_role_k3s_version(version, link.role["k3s_version"])
        with stage(report, "images"):
            link.tools_image = build_tools_image(run_id, workdir, image_labels)
            report.inputs["tools_image"] = link.tools_image
        with stage(report, "cluster"):
            create_network(link)
            start_server(link)
            start_agent(link)
        report.adaptations.extend(
            item for item in stack.adaptations if item not in report.adaptations
        )
        for number, (task, name, body) in enumerate(CHECKS, start=1):
            await run_check(link, number, task, name, body)
        harness_errors = [c.number for c in report.checks if c.failure and "traceback" in c.failure]
        code = 2 if harness_errors else (0 if report.passed() else 1)
    except StageFailed:
        code = 2
    except Exception as error:  # noqa: BLE001 - recorded in the report
        report.stages.setdefault("harness", {})["failure"] = failure_record(error)
        code = 2
    finally:
        if stack.containers and not args.keep:
            guarded(report, "diagnostics", lambda: collect_diagnostics(link))
        if not guarded(report, "report", lambda: report.write(args.report)):
            code = 2
        if not args.keep:
            guarded(report, "teardown", lambda: teardown(link))
            if args.workdir is None:
                shutil.rmtree(workdir, ignore_errors=True)
    print(f"[k3s-link] report: {args.report}")
    for check in report.checks:
        print(f"[k3s-link]   {check.number} {check.name:<70} {check.status}")
    return code


def teardown(link: Link) -> None:
    if link.rotation_workdir is not None:
        shutil.rmtree(link.rotation_workdir, ignore_errors=True)
    if link.underlay:
        underlay_down(link)
    infra.teardown(link.stack if link.stack.network else None, keep=False)
    for volume in link.volumes:
        run(["docker", "volume", "rm", "--force", volume], check=False)
    if link.tools_image:
        run(["docker", "rmi", "--force", link.tools_image], check=False)


def collect_diagnostics(link: Link) -> None:
    out = link.stack.workdir / "diagnostics"
    out.mkdir(exist_ok=True)
    if link.server is not None and running(link.server):
        for name, command in {
            "nodes": ["get", "nodes", "-o", "wide"],
            "pods": ["get", "pods", "--all-namespaces", "-o", "wide"],
            "events": ["get", "events", "--all-namespaces", "--sort-by=.lastTimestamp"],
        }.items():
            result = link.server.k3s.kubectl(*command, check=False)
            (out / f"{name}.txt").write_text(result.stdout + result.stderr, encoding="utf-8")
    for container in link.stack.containers:
        logs = run(["docker", "logs", "--tail", "400", container], check=False)
        (out / f"{container}.log").write_text(logs.stdout + logs.stderr, encoding="utf-8")
        state = run(
            ["docker", "inspect", "--format", "{{.State.Status}} {{.State.ExitCode}}", container],
            check=False,
        ).stdout.strip()
        if not state.startswith("running"):
            # A node that stopped is the usual cause of a failed stage; show why in the job log itself.
            tail = (logs.stdout + logs.stderr).splitlines()[-30:]
            print(
                f"[rehearsal] {container} is {state or 'gone'}; last log lines:",
                *tail,
                sep="\n",
                flush=True,
            )
    artifacts = os.environ.get("REHEARSAL_DIAGNOSTICS_DIR")
    if artifacts:
        shutil.copytree(out, Path(artifacts), dirs_exist_ok=True)
