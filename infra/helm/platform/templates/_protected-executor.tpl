{{- /*
The protected executor's address, in one place. The executor's own environment, cellctl's import registration
URL and the pin on the cell namespaces' import registration policy all read it, so they cannot drift apart.
The listen port is also the constant LISTEN_PORT in exomem.cloud_executor_service; a chart test keeps the two
in step.
*/ -}}
{{- define "exomem.protectedExecutorName" -}}
exomem-protected-executor
{{- end -}}

{{- define "exomem.protectedExecutorPort" -}}
8770
{{- end -}}

{{- /*
The ConfigMap that holds the executor's CA bundle under the key ca.pem: in the observers' namespace, where the
executor publishes it, and in a cell namespace, where an import registration mounts it. The code reads the same
name from CA_CONFIGMAP (cloud_observer_directory) and IMPORT_EXECUTOR_CA_CONFIGMAP (cellctl.manifests).
*/ -}}
{{- define "exomem.protectedExecutorCaConfigMap" -}}
exomem-protected-executor-ca
{{- end -}}

{{- /* The origin: https://<service>.<namespace>.svc:<port>, with no path. */ -}}
{{- define "exomem.protectedExecutorUrl" -}}
{{- printf "https://%s.%s.svc:%s" (include "exomem.protectedExecutorName" .) .Values.protectedExecutor.namespace (include "exomem.protectedExecutorPort" .) -}}
{{- end -}}
