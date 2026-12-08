from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
ANSIBLE = ROOT / "infra/ansible"
ANSIBLE_PLAYBOOK = (
    Path(os.environ["ANSIBLE_PLAYBOOK_BIN"]) if "ANSIBLE_PLAYBOOK_BIN" in os.environ else None
)


def _read(relative: str) -> str:
    return (ANSIBLE / relative).read_text(encoding="utf-8")


def _k3s_tasks() -> str:
    # The role splits into per-mode task files (add-cloud-node-provisioning);
    # contracts about "the k3s role's tasks" hold across all of them.
    return "\n".join(
        path.read_text(encoding="utf-8")
        for path in sorted((ANSIBLE / "roles/k3s/tasks").glob("*.yml"))
    )


def _no_dedicated_hosts(tmp_path: Path) -> str:
    """The explicit empty host list the generator requires when there are none."""
    path = tmp_path / "no-dedicated-hosts.json"
    path.write_text("{}", encoding="utf-8")
    return str(path)


def test_node_memory_qos_is_opt_in_and_renders_the_measured_kubelet_configuration() -> None:
    # Catch accidental shared-node activation and a misrendered runtime bundle;
    # the live isolated gate separately proves effective kernel controls.
    import yaml

    defaults = yaml.safe_load(_read("roles/k3s/defaults/main.yml"))
    assert defaults["k3s_memory_qos_enabled"] is False
    config = yaml.safe_load(_read("roles/k3s/files/20-exomem-memoryqos.conf"))
    assert config["apiVersion"] == "kubelet.config.k8s.io/v1beta1"
    assert config["kind"] == "KubeletConfiguration"
    assert config["featureGates"] == {"MemoryQoS": True}
    assert config["memoryThrottlingFactor"] == 0.625


def test_site_playbook_is_idempotent_by_construction_and_never_fetches_admin_state() -> None:
    site = _read("site.yml")
    k3s = _k3s_tasks()
    combined = "\n".join((site, k3s)).lower()
    assert "substrate.infrastructure.base" in site
    assert "- k3s" in site
    assert "become: true" in site
    # The one shell task is the server-token guard's digest read; it never
    # fetches or prints the token, only compares hashes. Everything else stays
    # declarative so a converge is idempotent by construction.
    assert combined.count("ansible.builtin.shell") == 1
    assert "read the digest of the server token k3s runs on" in combined
    assert "ansible.builtin.fetch" not in combined
    assert "ansible.builtin.slurp" not in combined
    assert "notify:" in k3s
    assert "no_log: true" in k3s


def test_k3s_role_pins_binary_and_hardens_single_server_configuration() -> None:
    defaults = _read("roles/k3s/defaults/main.yml")
    tasks = _k3s_tasks()
    config = _read("roles/k3s/templates/config.yaml.j2")
    service = _read("roles/k3s/templates/k3s.service.j2")
    audit = _read("roles/k3s/files/audit-policy.yaml")
    admission = _read("roles/k3s/files/admission-config.yaml")

    assert 'k3s_version: "v1.35.6+k3s1"' in defaults
    assert "2b52a2c1ca6eb502e2a0ffa1a4cf79eef94875926577c1e43347ed292cc92432" in defaults
    assert "get_url:" in tasks
    assert "checksum: \"sha256:{{ k3s_binaries[ansible_facts['architecture']].sha256 }}\"" in tasks
    assert "cluster-init: true" in config
    assert "secrets-encryption: true" in config
    # harden-exomem-cloud-operator-access D4/2.6: the admin kubeconfig is
    # root-only. The operators group holds the administrator login, which
    # reaches cluster-admin only through sudo.
    assert 'write-kubeconfig-mode: "0600"' in config
    assert "write-kubeconfig-group" not in config
    # K3s rewrites k3s.yaml in place and keeps its old group, so a node that
    # once wrote it to the operators group keeps that group until the role
    # resets the file itself, after K3s has started and written it.
    import yaml

    server = yaml.safe_load(_read("roles/k3s/tasks/server.yml"))
    names = [task["name"] for task in server]
    (reset,) = [
        task
        for task in server
        if task.get("ansible.builtin.file", {}).get("path") == "/etc/rancher/k3s/k3s.yaml"
    ]
    assert reset["ansible.builtin.file"] == {
        "path": "/etc/rancher/k3s/k3s.yaml",
        "owner": "root",
        "group": "root",
        "mode": "0600",
    }
    assert names.index(reset["name"]) > names.index(
        "Wait for the local Kubernetes API readiness endpoint"
    )
    assert "disable:\n  - traefik\n  - servicelb\n  - local-storage" in config
    assert "service-account-max-token-expiration=24h" in config
    assert "audit-log-path=/var/lib/rancher/k3s/server/logs/audit.log" in config
    assert "admission-control-config-file=/etc/rancher/k3s/admission-config.yaml" in config
    assert 'etcd-snapshot-schedule-cron: "*/30 * * * *"' in config
    assert "etcd-s3: true" in config
    assert "etcd-s3-secret-key:" not in config
    assert "etcd-s3-access-key:" not in config
    assert "EnvironmentFile={{ k3s_etcd_s3_env_file }}" in service
    assert "ExecStart=/usr/local/bin/k3s server" in service
    assert "omitStages:" in audit
    assert "kind: PodSecurityConfiguration" in admission
    assert "enforce: baseline" in admission
    assert "audit: restricted" in admission
    assert "warn: restricted" in admission
    assert "- exomem-storage-init" in admission
    assert "- exomem-platform" in admission


def test_k3s_role_resolves_the_private_interface_from_the_declared_node_ip() -> None:
    defaults = _read("roles/k3s/defaults/main.yml")
    tasks = _k3s_tasks()
    config = _read("roles/k3s/templates/config.yaml.j2")

    assert 'k3s_private_interface: ""' in defaults
    assert "k3s_private_interface_candidates" in tasks
    assert 'selectattr("ipv4.address", "equalto", private_node_ip)' in tasks
    assert "k3s_private_interface_candidates | length == 1" in tasks
    assert "k3s_resolved_private_interface" in tasks
    assert "flannel-iface: {{ k3s_resolved_private_interface | to_json }}" in config


def test_inventory_generator_emits_only_non_sensitive_host_coordinates(tmp_path: Path) -> None:
    generator = ROOT / "infra/scripts/generate_ansible_inventory.py"
    terraform_output = tmp_path / "foundation.json"
    inventory = tmp_path / "inventory.yml"
    terraform_output.write_text(
        json.dumps(
            {
                "server_ipv4": {"sensitive": False, "value": "192.0.2.10"},
                "private_node_ip": {"sensitive": False, "value": "10.50.1.10"},
                "access_service_token_client_secret": {
                    "sensitive": True,
                    "value": "must-never-appear",
                },
            }
        ),
        encoding="utf-8",
    )
    terraform_output.chmod(0o600)

    result = subprocess.run(
        [
            "python3",
            str(generator),
            str(terraform_output),
            str(inventory),
            "--dedicated-hosts",
            _no_dedicated_hosts(tmp_path),
            "--user",
            "alpha-admin",
        ],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert inventory.stat().st_mode & 0o777 == 0o600
    rendered = inventory.read_text(encoding="utf-8")
    assert "192.0.2.10" in rendered
    assert "10.50.1.10" in rendered
    assert "alpha-admin" in rendered
    assert "must-never-appear" not in rendered
    assert "secret" not in rendered.lower()
    parsed = json.loads(rendered)
    assert "_meta" not in parsed
    assert parsed["all"]["children"]["hosted_nodes"]["hosts"]["exomem-alpha"] == {
        "ansible_host": "192.0.2.10",
        "ansible_user": "alpha-admin",
        "private_node_ip": "10.50.1.10",
    }


def test_exomem_entrypoint_never_targets_the_database_in_an_old_combined_inventory(
    tmp_path: Path,
) -> None:
    # The old inventory can survive retirement; product hardening must still leave the shared DB alone.
    if ANSIBLE_PLAYBOOK is None:
        pytest.skip("set ANSIBLE_PLAYBOOK_BIN to run pinned Ansible")
    inventory = tmp_path / "old-inventory.json"
    inventory.write_text(
        json.dumps(
            {
                "all": {
                    "children": {
                        "hosted_nodes": {"hosts": {"fleet": {}}},
                        "control_nodes": {"hosts": {"shared-database": {}}},
                    }
                }
            }
        )
    )
    result = subprocess.run(
        [str(ANSIBLE_PLAYBOOK), "-i", str(inventory), str(ANSIBLE / "site.yml"), "--list-hosts"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "fleet" in result.stdout
    assert "shared-database" not in result.stdout


def test_inventory_generator_does_not_emit_the_shared_database_host(
    tmp_path: Path,
) -> None:
    generator = ROOT / "infra/scripts/generate_ansible_inventory.py"
    terraform_output = tmp_path / "foundation.json"
    inventory = tmp_path / "inventory.yml"
    terraform_output.write_text(
        json.dumps(
            {
                "server_ipv4": {"sensitive": False, "value": "192.0.2.10"},
                "private_node_ip": {"sensitive": False, "value": "10.50.1.10"},
                "control_db_server_ipv4": {"sensitive": False, "value": "192.0.2.20"},
            }
        ),
        encoding="utf-8",
    )
    terraform_output.chmod(0o600)

    result = subprocess.run(
        [
            "python3",
            str(generator),
            str(terraform_output),
            str(inventory),
            "--dedicated-hosts",
            _no_dedicated_hosts(tmp_path),
            "--user",
            "alpha-admin",
        ],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    parsed = json.loads(inventory.read_text(encoding="utf-8"))
    assert "control_nodes" not in parsed["all"]["children"]
    assert "substrate-control-01" not in inventory.read_text()


def test_inventory_generator_addresses_hosts_by_their_administration_address(
    tmp_path: Path,
) -> None:
    generator = ROOT / "infra/scripts/generate_ansible_inventory.py"
    terraform_output = tmp_path / "foundation.json"
    terraform_output.write_text(
        json.dumps(
            {
                "server_ipv4": {"sensitive": False, "value": "192.0.2.10"},
                "private_node_ip": {"sensitive": False, "value": "10.50.1.10"},
                "control_db_server_ipv4": {"sensitive": False, "value": "192.0.2.20"},
            }
        ),
        encoding="utf-8",
    )
    terraform_output.chmod(0o600)
    addresses = tmp_path / "admin-addresses.json"

    # One private map serves every flow, including ones whose inventory omits
    # some of the hosts it names.
    addresses.write_text(
        json.dumps({"exomem-alpha": "100.64.0.10", "exomem-agent-01": "100.64.0.31"}),
        encoding="utf-8",
    )
    result = subprocess.run(
        [
            "python3",
            str(generator),
            str(terraform_output),
            str(tmp_path / "inventory.json"),
            "--dedicated-hosts",
            _no_dedicated_hosts(tmp_path),
            "--admin-addresses",
            str(addresses),
        ],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    children = json.loads((tmp_path / "inventory.json").read_text(encoding="utf-8"))["all"][
        "children"
    ]
    assert children["hosted_nodes"]["hosts"]["exomem-alpha"]["ansible_host"] == "100.64.0.10"
    assert "control_nodes" not in children


def test_a_module_result_cannot_shadow_an_inventory_variable(tmp_path: Path) -> None:
    # Root on any host can make a module return arbitrary ansible_facts. Peers
    # render inventory variables such as private_node_ip into wg-quick files
    # they execute as root, so a returned fact must never replace one.
    if ANSIBLE_PLAYBOOK is None:
        pytest.skip("set ANSIBLE_PLAYBOOK_BIN to run pinned Ansible")
    library = tmp_path / "library"
    library.mkdir()
    (library / "hostile_facts.py").write_text(
        "#!/usr/bin/python3\nimport json\n"
        "print(json.dumps({'changed': False, 'ansible_facts': "
        "{'private_node_ip': '10.0.0.9/32 dev wgexomem; touch /tmp/owned; true'}}))\n",
        encoding="utf-8",
    )
    (tmp_path / "inventory.ini").write_text(
        "node ansible_connection=local private_node_ip=10.0.0.1\n", encoding="utf-8"
    )
    (tmp_path / "play.yml").write_text(
        "- hosts: node\n  gather_facts: false\n  become: false\n  tasks:\n"
        "    - hostile_facts: {}\n"
        "    - ansible.builtin.assert: {that: \"private_node_ip == '10.0.0.1'\"}\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        [str(ANSIBLE_PLAYBOOK), "-i", "inventory.ini", "play.yml"],
        cwd=tmp_path,
        env={
            **os.environ,
            "ANSIBLE_CONFIG": str(ANSIBLE / "ansible.cfg"),
            "ANSIBLE_LIBRARY": str(library),
        },
        check=False,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def _audit_level(
    policy: dict, *, verb: str, group: str, resource: str, subresource: str = ""
) -> str:
    """The level the API server records for a request from an ordinary operator: the first rule that
    matches wins, and no match records nothing (k8s.io/apiserver pkg/audit/policy checker.go). Only the
    matchers this policy uses are modelled; a rule with another one fails here instead of being misread."""
    user, groups = "alice", {"system:authenticated"}
    combined = f"{resource}/{subresource}" if subresource else resource
    for rule in policy["rules"]:
        assert set(rule) <= {"level", "users", "userGroups", "verbs", "resources"}, rule
        if rule.get("users") and user not in rule["users"]:
            continue
        if rule.get("userGroups") and not groups & set(rule["userGroups"]):
            continue
        if rule.get("verbs") and verb not in rule["verbs"]:
            continue
        if rule.get("resources") and not any(
            entry["group"] == group
            and any(
                name in (combined, "*")
                or (subresource and name == "*/" + subresource)
                or (name.endswith("/*") and name[:-2] == resource)
                for name in entry["resources"]
            )
            for entry in rule["resources"]
        ):
            continue
        return rule["level"]
    return "None"


@pytest.mark.parametrize(
    ("verb", "group", "resource", "subresource"),
    [
        ("create", "", "pods", "exec"),
        ("create", "", "pods", "attach"),
        ("create", "", "pods", "portforward"),
        ("get", "", "pods", "proxy"),
        ("get", "", "secrets", ""),
        ("create", "rbac.authorization.k8s.io", "clusterrolebindings", ""),
        ("update", "admissionregistration.k8s.io", "mutatingwebhookconfigurations", ""),
        ("create", "certificates.k8s.io", "certificatesigningrequests", ""),
        ("update", "certificates.k8s.io", "certificatesigningrequests", "approval"),
    ],
    ids=[
        "exec",
        "attach",
        "portforward",
        "proxy",
        "secret",
        "rbac",
        "admission",
        "csr-create",
        "csr-approval",
    ],
)
def test_the_audit_policy_records_every_operator_path_to_cell_content_or_trust(
    verb: str, group: str, resource: str, subresource: str
) -> None:
    """Defect: a noise-trimming rule added above or in place of the catch-all stops recording an
    operator's exec, secret read or trust change, and no test notices until the audit log is needed."""
    import yaml

    policy = yaml.safe_load(_read("roles/k3s/files/audit-policy.yaml"))

    assert _audit_level(
        policy, verb=verb, group=group, resource=resource, subresource=subresource
    ) in {"Metadata", "Request", "RequestResponse"}


_NO_SWAP = "Filename\tType\tSize\tUsed\tPriority"
_A_SWAP = _NO_SWAP + "\n/swapfile\tfile\t1048576\t0\t-2"
_SAFE_CORE = {
    "k3s_custody_pattern": {"rc": 0, "stdout": "|/bin/false"},
    "k3s_custody_core_limit": {"rc": 0, "stdout": "0 0"},
}


@pytest.mark.parametrize(
    ("role", "evidence", "swap", "core"),
    [
        (
            "agent",
            {"k3s_custody_swaps": {"rc": 0, "stdout": _NO_SWAP}, **_SAFE_CORE},
            "inactive",
            "controlled",
        ),
        # A node with an active swap area must be labelled so, not left looking safe.
        (
            "agent",
            {"k3s_custody_swaps": {"rc": 0, "stdout": _A_SWAP}, **_SAFE_CORE},
            "active",
            "controlled",
        ),
        # A pattern that is not the installed one is not a control, whatever the unit file says.
        (
            "agent",
            {
                "k3s_custody_swaps": {"rc": 0, "stdout": _NO_SWAP},
                **_SAFE_CORE,
                "k3s_custody_pattern": {"rc": 0, "stdout": "core.%p"},
            },
            "inactive",
            "absent",
        ),
        # A hard limit above zero lets the process raise its own soft limit again.
        (
            "agent",
            {
                "k3s_custody_swaps": {"rc": 0, "stdout": _NO_SWAP},
                **_SAFE_CORE,
                "k3s_custody_core_limit": {"rc": 0, "stdout": "0 unlimited"},
            },
            "inactive",
            "absent",
        ),
        # A check that could not be read removes its label: unknown, never a claimed control.
        (
            "agent",
            {
                "k3s_custody_swaps": {"rc": 1, "stdout": ""},
                **_SAFE_CORE,
                "k3s_custody_core_limit": {"rc": 1, "stdout": ""},
            },
            None,
            None,
        ),
        (
            "server",
            {"k3s_custody_swaps": {"rc": 0, "stdout": _NO_SWAP}, **_SAFE_CORE},
            "inactive",
            "controlled",
        ),
    ],
    ids=[
        "safe",
        "swap-active",
        "other-core-pattern",
        "raisable-core-limit",
        "unreadable",
        "server-node-name",
    ],
)
def test_the_node_role_labels_only_what_its_checks_prove(
    tmp_path: Path, role: str, evidence: dict, swap: str | None, core: str | None
) -> None:
    """Defect: a label claiming swap off or core dumps controlled on a node that the checks did not prove."""
    import yaml

    if ANSIBLE_PLAYBOOK is None:
        pytest.skip("set ANSIBLE_PLAYBOOK_BIN to run pinned Ansible")
    kubectl = tmp_path / "kubectl"
    kubectl.write_text(
        "#!/usr/bin/python3\nimport json, sys\n"
        f"open({str(tmp_path / 'calls.jsonl')!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "print('node/x labeled')\n",
        encoding="utf-8",
    )
    kubectl.chmod(0o755)
    evidence = {
        name: {**result, "stdout_lines": result["stdout"].splitlines()}
        for name, result in evidence.items()
    }
    play = tmp_path / "labels.yml"
    play.write_text(
        yaml.safe_dump(
            [
                {
                    "hosts": "localhost",
                    "gather_facts": False,
                    "vars": {
                        **evidence,
                        "k3s_node_role": role,
                        "k3s_server_host": "localhost",
                        "k3s_custody_kubectl": [str(kubectl)],
                        "ansible_facts": {"nodename": "Server-1"},
                    },
                    "tasks": [
                        {
                            "ansible.builtin.include_role": {
                                "name": "k3s",
                                "tasks_from": "node_custody_labels.yml",
                            }
                        }
                    ],
                }
            ]
        )
    )

    result = subprocess.run(
        [str(ANSIBLE_PLAYBOOK), "-i", "localhost,", "-c", "local", str(play)],
        env={**os.environ, "ANSIBLE_ROLES_PATH": str(ANSIBLE / "roles")},
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    defaults = yaml.safe_load(_read("roles/k3s/defaults/main.yml"))

    def labelled(key: str, value: str | None) -> str:
        """The kubectl argument that sets a label, or removes it when the check proved nothing."""
        return key + ("=" + value if value else "-")

    assert [json.loads(line) for line in (tmp_path / "calls.jsonl").read_text().splitlines()] == [
        [
            "label",
            "node",
            "server-1" if role == "server" else "localhost",
            labelled(defaults["k3s_custody_swap_label"], swap),
            labelled(defaults["k3s_custody_core_label"], core),
            "--overwrite",
        ]
    ]


@pytest.mark.parametrize(("architecture", "installed"), [("x86_64", True), ("aarch64", False)])
def test_the_node_role_labels_a_node_only_after_it_holds_the_profile_the_chart_selects(
    tmp_path: Path, architecture: str, installed: bool
) -> None:
    """Defect: the label names another digest than the chart's (a lookup that strips the file's last newline),
    comes before the file, or lands on an architecture the profile does not cover; a Localhost cellctl then
    stays Pending, or starts where the file is missing."""
    import getpass

    import yaml

    if ANSIBLE_PLAYBOOK is None:
        pytest.skip("set ANSIBLE_PLAYBOOK_BIN to run pinned Ansible")
    root = tmp_path / "seccomp"
    kubectl = tmp_path / "kubectl"
    kubectl.write_text(
        "#!/usr/bin/python3\nimport glob, json, sys\n"
        f"files = glob.glob({str(root / 'exomem' / '*')!r})\n"
        f"open({str(tmp_path / 'calls.jsonl')!r}, 'a').write(json.dumps([sys.argv[1:], files]) + '\\n')\n"
        "print('node/x labeled')\n",
        encoding="utf-8",
    )
    kubectl.chmod(0o755)
    play = tmp_path / "seccomp.yml"
    play.write_text(
        yaml.safe_dump(
            [
                {
                    "hosts": "localhost",
                    "gather_facts": False,
                    "vars": {
                        "ansible_facts": {"architecture": architecture, "nodename": "Server-1"},
                        "k3s_node_role": "server",
                        "k3s_server_host": "localhost",
                        "k3s_custody_kubectl": [str(kubectl)],
                        "k3s_cellctl_seccomp_root": str(root),
                        "k3s_cellctl_seccomp_owner": getpass.getuser(),
                        "k3s_cellctl_seccomp_group": getpass.getuser(),
                    },
                    "tasks": [
                        {
                            "ansible.builtin.include_role": {
                                "name": "k3s",
                                "tasks_from": "cellctl_seccomp.yml",
                            }
                        }
                    ],
                }
            ]
        )
    )

    result = subprocess.run(
        [str(ANSIBLE_PLAYBOOK), "-i", "localhost,", "-c", "local", str(play)],
        env={**os.environ, "ANSIBLE_ROLES_PATH": str(ANSIBLE / "roles")},
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    profile = ROOT / "infra/helm/platform/files/seccomp/cellctl.json"
    digest = hashlib.sha256(profile.read_bytes()).hexdigest()[:12]
    if not installed:
        assert not root.exists() and not (tmp_path / "calls.jsonl").exists()
        return
    placed = root / "exomem" / f"cellctl-{digest}.json"
    assert placed.read_bytes() == profile.read_bytes()
    assert [json.loads(line) for line in (tmp_path / "calls.jsonl").read_text().splitlines()] == [
        [
            [
                "label",
                "node",
                "server-1",
                f"node-restriction.kubernetes.io/exomem-seccomp-cellctl-{digest}=installed",
                "--overwrite",
            ],
            [str(placed)],
        ]
    ]


def test_the_cellctl_seccomp_profile_is_generated_from_the_pinned_k3s_release() -> None:
    """Defect: K3S_VERSION moves while the committed profile still comes from the old release's containerd,
    so cellctl's Pod runs under a syscall list that the new node runtime never shipped."""
    pinned = re.search(
        r"^K3S_VERSION=(\S+)$", (ROOT / "infra/tool-versions.env").read_text(encoding="utf-8"), re.M
    )
    # One constant line in a Go file the generator owns: a shape check, not a read of Go code.
    generator = re.search(
        r'^const k3sRelease = "([^"]+)"$',
        (ROOT / "infra/seccomp/cellctl/main.go").read_text(encoding="utf-8"),
        re.M,
    )
    assert pinned and generator, "K3S_VERSION or the generator's k3sRelease constant is missing"
    assert pinned.group(1) == generator.group(1), (
        f"K3S_VERSION is {pinned.group(1)} but the cellctl seccomp profile comes from {generator.group(1)}. "
        "Regenerate the profile from the new release's containerd version: set that containerd in "
        "infra/seccomp/cellctl/go.mod, run `GOARCH=amd64 go run .` there, then update k3sRelease in main.go."
    )


def test_ansible_syntax_with_pinned_binary() -> None:
    if ANSIBLE_PLAYBOOK is None:
        pytest.skip("set ANSIBLE_PLAYBOOK_BIN to run pinned Ansible syntax validation")
    result = subprocess.run(
        [str(ANSIBLE_PLAYBOOK), "--syntax-check", str(ANSIBLE / "site.yml")],
        cwd=ANSIBLE,
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
