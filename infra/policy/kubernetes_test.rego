package main

import rego.v1

pinned := "registry.example/app:1@sha256:0000000000000000000000000000000000000000000000000000000000000000"

hcloud_node(containers) := {
  "kind": "DaemonSet",
  "metadata": {
    "name": "exomem-platform-hcloud-csi-node",
    "namespace": "exomem-platform",
    "labels": {"helm.sh/chart": approved_hcloud_csi_chart},
  },
  "spec": {"template": {"spec": {"initContainers": null, "containers": containers}}},
}

# Charts render `initContainers: null`; the checks must still see every container.
test_privileged_container_beside_null_init_containers_is_denied if {
  doc := {"kind": "Deployment", "metadata": {"name": "x"}, "spec": {"template": {"spec": {
    "initContainers": null,
    "containers": [{"name": "c", "image": pinned, "securityContext": {"privileged": true}}],
  }}}}
  "Deployment/x uses a privileged container" in deny with input as doc
}

test_privileged_init_container_beside_null_containers_is_denied if {
  doc := {"kind": "Deployment", "metadata": {"name": "x"}, "spec": {"template": {"spec": {
    "initContainers": [{"name": "i", "image": pinned, "securityContext": {"privileged": true}}],
    "containers": null,
  }}}}
  "Deployment/x uses a privileged container" in deny with input as doc
}

test_named_hcloud_csi_driver_may_be_privileged if {
  doc := hcloud_node([{
    "name": "hcloud-csi-driver",
    "image": approved_hcloud_csi_image("node"),
    "securityContext": {"privileged": true},
  }])
  count(deny) == 0 with input as doc
}

test_another_container_of_the_hcloud_node_cannot_be_privileged if {
  doc := hcloud_node([{"name": "csi-node-driver-registrar", "image": pinned, "securityContext": {"privileged": true}}])
  "DaemonSet/exomem-platform-hcloud-csi-node uses a privileged container" in deny with input as doc
}

test_the_hcloud_driver_name_elsewhere_cannot_be_privileged if {
  doc := {"kind": "Deployment", "metadata": {"name": "x", "namespace": "exomem-platform"}, "spec": {"template": {"spec": {
    "containers": [{
      "name": "hcloud-csi-driver",
      "image": approved_hcloud_csi_image("node"),
      "securityContext": {"privileged": true},
    }],
  }}}}
  "Deployment/x uses a privileged container" in deny with input as doc
}

test_the_hcloud_node_driver_from_another_image_cannot_be_privileged if {
  doc := hcloud_node([{"name": "hcloud-csi-driver", "image": pinned, "securityContext": {"privileged": true}}])
  "DaemonSet/exomem-platform-hcloud-csi-node uses a privileged container" in deny with input as doc
}

test_a_values_change_cannot_extend_privilege_to_another_publisher if {
  driver := {"name": "registry.example/untrusted-csi", "tag": "v1@sha256:0000000000000000000000000000000000000000000000000000000000000000"}
  doc := hcloud_node([{
    "name": "hcloud-csi-driver",
    "image": sprintf("%s:%s", [driver.name, driver.tag]),
    "securityContext": {"privileged": true},
  }])
  "DaemonSet/exomem-platform-hcloud-csi-node uses a privileged container" in deny
    with input as doc
    with data["hcloud-csi"].node.image.hcloudCSIDriver as driver
}

test_a_stale_hcloud_node_driver_cannot_be_privileged if {
  doc := hcloud_node([{
    "name": "hcloud-csi-driver",
    "image": "docker.io/hetznercloud/hcloud-csi-driver:v2.21.1@sha256:0000000000000000000000000000000000000000000000000000000000000000",
    "securityContext": {"privileged": true},
  }])
  "DaemonSet/exomem-platform-hcloud-csi-node uses a privileged container" in deny with input as doc
}

test_a_stale_hcloud_controller_driver_is_denied if {
  doc := object.union(
    hcloud_node([{"name": "hcloud-csi-driver", "image": pinned}]),
    {"kind": "Deployment", "metadata": {"name": "exomem-platform-hcloud-csi-controller"}},
  )
  "Deployment/exomem-platform-hcloud-csi-controller must use the release's CSI driver image; remove any hcloud-csi.controller image override" in deny with input as doc
}

test_the_hcloud_node_cannot_change_service_account if {
  doc := object.union(
    hcloud_node([{"name": "hcloud-csi-driver", "image": approved_hcloud_csi_image("node")}]),
    {"spec": {"template": {"spec": {"serviceAccountName": "alternate"}}}},
  )
  "DaemonSet/exomem-platform-hcloud-csi-node must use the default CSI node service account" in deny with input as doc
}

test_the_hcloud_node_requires_rolling_updates if {
  doc := object.union(
    hcloud_node([{"name": "hcloud-csi-driver", "image": approved_hcloud_csi_image("node")}]),
    {"spec": {"updateStrategy": {"type": "OnDelete"}}},
  )
  "DaemonSet/exomem-platform-hcloud-csi-node must use a rolling update" in deny with input as doc
}

test_the_hcloud_controller_cannot_be_scaled_to_zero if {
  doc := object.union(
    hcloud_node([{"name": "hcloud-csi-driver", "image": approved_hcloud_csi_image("controller")}]),
    {"kind": "Deployment", "metadata": {"name": "exomem-platform-hcloud-csi-controller"}, "spec": {"replicas": 0}},
  )
  "Deployment/exomem-platform-hcloud-csi-controller must have at least one CSI controller replica" in deny with input as doc
}

topolvm_node(overrides) := object.union({
  "kind": "DaemonSet",
  "metadata": {
    "name": "exomem-platform-topolvm-node",
    "namespace": "exomem-platform",
    "labels": {"helm.sh/chart": "topolvm-17.2.0"},
  },
  "spec": {"template": {"spec": {
    "containers": [{
      "name": "topolvm-node",
      "image": "ghcr.io/topolvm/topolvm-with-sidecar:0.41.1@sha256:70548dbe0c6addcccf79a557f29e95db2e6dc2cba2102988c91f30086004d0fc",
      "securityContext": {"privileged": true},
    }],
    "volumes": [{"name": "devices", "hostPath": {"path": "/dev"}}],
  }}},
}, overrides)

test_named_topolvm_node_may_be_privileged_with_its_paths if {
  count(deny) == 0 with input as topolvm_node({})
}

test_an_unnamed_privileged_pod_is_still_denied if {
  pod := {
    "kind": "Pod",
    "metadata": {"name": "rogue", "namespace": "exomem-platform"},
    "spec": {"containers": [{
      "name": "topolvm-node",
      "image": "ghcr.io/topolvm/topolvm-with-sidecar:0.41.1@sha256:70548dbe0c6addcccf79a557f29e95db2e6dc2cba2102988c91f30086004d0fc",
      "securityContext": {"privileged": true},
    }]},
  }
  "Pod/rogue uses a privileged container" in deny with input as pod
}

test_the_topolvm_name_in_another_namespace_is_denied if {
  renamed := topolvm_node({"metadata": {"namespace": "default"}})
  "DaemonSet/exomem-platform-topolvm-node uses a privileged container" in deny with input as renamed
}

test_a_named_daemonset_cannot_mount_another_host_path if {
  extra := topolvm_node({"spec": {"template": {"spec": {"volumes": [{"name": "root", "hostPath": {"path": "/"}}]}}}})
  "DaemonSet/exomem-platform-topolvm-node uses an unexpected TopoLVM hostPath" in deny with input as extra
}

test_the_named_daemonset_on_another_image_is_denied if {
  container := object.union(topolvm_node({}).spec.template.spec.containers[0], {
    "image": "ghcr.io/topolvm/topolvm-with-sidecar:0.41.1@sha256:0000000000000000000000000000000000000000000000000000000000000000",
  })
  other := topolvm_node({"spec": {"template": {"spec": {"containers": [container]}}}})
  "DaemonSet/exomem-platform-topolvm-node uses a privileged container" in deny with input as other
}

test_a_second_privileged_container_in_the_named_daemonset_is_denied if {
  sidecar := {"name": "sidecar", "image": "example.invalid/x@sha256:00", "securityContext": {"privileged": true}}
  two := topolvm_node({"spec": {"template": {"spec": {"containers": [
    topolvm_node({}).spec.template.spec.containers[0], sidecar,
  ]}}}})
  "DaemonSet/exomem-platform-topolvm-node uses a privileged container" in deny with input as two
}

test_an_unprivileged_container_on_another_image_in_the_named_daemonset_is_denied if {
  sidecar := {"name": "sidecar", "image": "example.invalid/x@sha256:00"}
  two := topolvm_node({"spec": {"template": {"spec": {"initContainers": [sidecar]}}}})
  "DaemonSet/exomem-platform-topolvm-node runs a container on an image other than the pinned TopoLVM image" in deny with input as two
}

test_missing_chart_data_is_named_not_reported_as_an_override if {
  doc := hcloud_node([{"name": "hcloud-csi-driver", "image": pinned}])
  messages := deny with input as doc with data.dependencies as []
  "DaemonSet/exomem-platform-hcloud-csi-node needs the chart data: pass --data infra/helm/platform/Chart.yaml --data infra/helm/platform/values.yaml to conftest" in messages
  not "DaemonSet/exomem-platform-hcloud-csi-node must use the release's CSI driver image; remove any hcloud-csi.node image override" in messages
}
