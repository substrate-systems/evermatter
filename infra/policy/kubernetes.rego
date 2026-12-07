package main

import rego.v1

workload if {
  input.kind in {"Pod", "Deployment", "StatefulSet", "DaemonSet", "Job", "CronJob"}
}

pod_spec := input.spec if input.kind == "Pod"
pod_spec := input.spec.template.spec if input.kind in {"Deployment", "StatefulSet", "DaemonSet", "Job"}
pod_spec := input.spec.jobTemplate.spec.template.spec if input.kind == "CronJob"

deny contains message if {
  workload
  some volume in pod_spec.volumes
  volume.hostPath
  not approved_hcloud_csi_node
  not approved_topolvm_node
  message := sprintf("%s/%s uses hostPath", [input.kind, input.metadata.name])
}

approved_hcloud_csi_chart := sprintf("%s-%s", [chart.name, chart.version]) if {
  some chart in data.dependencies
  chart.name == "hcloud-csi"
}

# The official platform subchart renders exactly these two workloads.
hcloud_csi_workloads := {"node": "DaemonSet", "controller": "Deployment"}

hcloud_csi_workload(component) if {
  input.kind == hcloud_csi_workloads[component]
  input.metadata.name == sprintf("exomem-platform-hcloud-csi-%s", [component])
  input.metadata.namespace == "exomem-platform"
}

approved_hcloud_csi_node if {
  hcloud_csi_workload("node")
  input.metadata.labels["helm.sh/chart"] == approved_hcloud_csi_chart
}

deny contains message if {
  hcloud_csi_workload("node")
  object.get(pod_spec, "serviceAccountName", "default") != "default"
  message := sprintf("DaemonSet/%s must use the default CSI node service account", [input.metadata.name])
}

deny contains message if {
  hcloud_csi_workload("node")
  object.get(input.spec, ["updateStrategy", "type"], "RollingUpdate") != "RollingUpdate"
  message := sprintf("DaemonSet/%s must use a rolling update", [input.metadata.name])
}

deny contains message if {
  hcloud_csi_workload("controller")
  object.get(input.spec, "replicas", 1) < 1
  message := sprintf("Deployment/%s must have at least one CSI controller replica", [input.metadata.name])
}

approved_hcloud_csi_paths := {
  "/var/lib/kubelet",
  "/var/lib/kubelet/plugins/csi.hetzner.cloud/",
  "/var/lib/kubelet/plugins_registry/",
  "/dev",
}

deny contains message if {
  approved_hcloud_csi_node
  some volume in pod_spec.volumes
  volume.hostPath
  not volume.hostPath.path in approved_hcloud_csi_paths
  message := sprintf("%s/%s uses an unexpected CSI hostPath", [input.kind, input.metadata.name])
}

# Every container and init container. Charts render an absent list as `null`, which
# array.concat rejects; an evaluation error there would silently skip the checks below.
pod_containers contains container if {
  some container in pod_spec.containers
}

pod_containers contains container if {
  some container in pod_spec.initContainers
}

# TopoLVM's two privileged DaemonSets, named exactly as the platform chart's `topolvm`
# subchart renders them: the node plugin (mounts volumes for kubelet) and the managed
# lvmd (runs the host's LVM). Each entry names the one container that may be privileged
# and the only hostPaths the DaemonSet may mount. Nothing else is exempted: another
# workload, another container of these DaemonSets, or another path is still denied.
approved_topolvm_chart := "topolvm-17.2.0"

# The one image every container of those DaemonSets may run: the reference
# the platform chart pins in values.yaml (`topolvm.image.reference`).
approved_topolvm_image := "ghcr.io/topolvm/topolvm-with-sidecar:0.41.1@sha256:70548dbe0c6addcccf79a557f29e95db2e6dc2cba2102988c91f30086004d0fc"

approved_topolvm_daemonsets := {
  "exomem-platform-topolvm-node": {
    "container": "topolvm-node",
    "paths": {
      "/dev",
      "/run/topolvm",
      "/var/lib/kubelet/plugins_registry/",
      "/var/lib/kubelet/plugins/topolvm.io/node",
      "/var/lib/kubelet/plugins/kubernetes.io/csi",
      "/var/lib/kubelet/pods/",
    },
  },
  "exomem-platform-topolvm-lvmd-0": {
    "container": "lvmd",
    "paths": {"/dev", "/run/topolvm"},
  },
}

approved_topolvm_node if {
  input.kind == "DaemonSet"
  input.metadata.namespace == "exomem-platform"
  input.metadata.labels["helm.sh/chart"] == approved_topolvm_chart
  input.metadata.name in object.keys(approved_topolvm_daemonsets)
}

approved_topolvm_privileged(container) if {
  approved_topolvm_node
  container.name == approved_topolvm_daemonsets[input.metadata.name].container
  container.image == approved_topolvm_image
}

# Every container of the two exempted DaemonSets, its sidecars and init
# containers included, runs the pinned image: they share the host's devices.
deny contains message if {
  approved_topolvm_node
  some container in pod_containers
  container.image != approved_topolvm_image
  message := sprintf("%s/%s runs a container on an image other than the pinned TopoLVM image", [input.kind, input.metadata.name])
}

deny contains message if {
  approved_topolvm_node
  some volume in pod_spec.volumes
  volume.hostPath
  not volume.hostPath.path in approved_topolvm_daemonsets[input.metadata.name].paths
  message := sprintf("%s/%s uses an unexpected TopoLVM hostPath", [input.kind, input.metadata.name])
}

deny contains message if {
  workload
  some container in pod_containers
  not contains(container.image, "@sha256:")
  message := sprintf("%s/%s uses a mutable image", [input.kind, input.metadata.name])
}

# The hcloud CSI node plugin's driver container mounts volumes for kubelet and must be
# privileged. No other container of that DaemonSet, and no other workload, is exempted.
approved_hcloud_csi_image(component) := sprintf("%s:%s", [driver.name, driver.tag]) if {
  driver := data["hcloud-csi"][component].image.hcloudCSIDriver
  # Changing the chart values cannot extend host privileges to another publisher.
  driver.name == "docker.io/hetznercloud/hcloud-csi-driver"
}

uses_approved_hcloud_csi_image(component) if {
  some container in pod_spec.containers
  container.name == "hcloud-csi-driver"
  container.image == approved_hcloud_csi_image(component)
}

# The CSI rules compare the render with the chart's own Chart.yaml and values.yaml. Without them every
# CSI check fails with a misleading message, so name the missing input instead.
hcloud_csi_policy_data if {
  approved_hcloud_csi_chart
  data["hcloud-csi"].node.image.hcloudCSIDriver.name
  data["hcloud-csi"].controller.image.hcloudCSIDriver.name
}

deny contains message if {
  some component, kind in hcloud_csi_workloads
  hcloud_csi_workload(component)
  not hcloud_csi_policy_data
  message := sprintf("%s/%s needs the chart data: pass --data infra/helm/platform/Chart.yaml --data infra/helm/platform/values.yaml to conftest", [kind, input.metadata.name])
}

deny contains message if {
  some component, kind in hcloud_csi_workloads
  hcloud_csi_workload(component)
  hcloud_csi_policy_data
  not uses_approved_hcloud_csi_image(component)
  message := sprintf("%s/%s must use the release's CSI driver image; remove any hcloud-csi.%s image override", [kind, input.metadata.name, component])
}

approved_hcloud_csi_privileged(container) if {
  approved_hcloud_csi_node
  container.name == "hcloud-csi-driver"
  container.image == approved_hcloud_csi_image("node")
}

deny contains message if {
  workload
  some container in pod_containers
  object.get(container, ["securityContext", "privileged"], false)
  not approved_hcloud_csi_privileged(container)
  not approved_topolvm_privileged(container)
  message := sprintf("%s/%s uses a privileged container", [input.kind, input.metadata.name])
}

deny contains message if {
  input.kind == "Service"
  input.spec.type in {"NodePort", "LoadBalancer"}
  object.get(input.metadata.labels, "app.kubernetes.io/part-of", "") == "exomem-hosted"
  message := sprintf("Service/%s exposes hosted infrastructure publicly", [input.metadata.name])
}

deny contains message if {
  input.kind == "Namespace"
  # Either spelling marks a tenant namespace; a conflicting pair still counts.
  object.get(input.metadata.labels, "exomem.io/tenant-cell", "") == "true" or
    object.get(input.metadata.labels, "evermatter.ai/tenant-cell", "") == "true"
  object.get(input.metadata.labels, "pod-security.kubernetes.io/enforce", "") != "restricted"
  message := sprintf("Namespace/%s is not restricted", [input.metadata.name])
}
