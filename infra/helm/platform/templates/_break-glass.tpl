{{- /*
The names and shapes that the break-glass policies and the reaper share (make-cloud-cells-operator-resistant
D6 amendment). The values come from breakGlass in values.yaml. The reaper and cellctl's overdue check
read the same values through their environment (break-glass-reaper.yaml, cellctl.yaml), so no Python
module and no second template repeats them.

A cell id is 16 lowercase base32 characters, as exomem.cellNamespacePattern and the namespace name in
cellctl's manifests.py have it.
*/ -}}
{{- define "exomem.breakGlass.cellIdPattern" -}}
[a-z2-7]{16}
{{- end -}}

{{- /* A cell namespace of either name, or an export scratch namespace (exo-scratch-<cell id>-<8 hex>). */ -}}
{{- define "exomem.breakGlass.cellOrScratchNamespacePattern" -}}
^((exo|evm)-cell-{{ include "exomem.breakGlass.cellIdPattern" . }}|exo-scratch-{{ include "exomem.breakGlass.cellIdPattern" . }}-[0-9a-f]{8})$
{{- end -}}

{{- /*
The shape of an opening's user name: <prefix>:<cell id>:<opening id>. A regex over this platform's own
naming scheme checks a format, not a meaning, so it fires wrongly only if the scheme changes.
*/ -}}
{{- define "exomem.breakGlass.commonNamePattern" -}}
^{{ regexQuoteMeta .Values.breakGlass.commonNamePrefix }}:{{ include "exomem.breakGlass.cellIdPattern" . }}:[a-z0-9]{8,32}$
{{- end -}}

{{- /*
The TTL label's value: a whole number and one unit. The unit set (s, m, h) is a subset of the Go
durations that CEL's duration() reads, so admission and the reaper read every accepted value the
same way. This checks a format; duration() then checks the bound.
*/ -}}
{{- define "exomem.breakGlass.ttlPattern" -}}
^(0|[1-9][0-9]{0,5})[smh]$
{{- end -}}

{{- define "exomem.breakGlass.reaperName" -}}
exomem-break-glass-reaper
{{- end -}}

{{- define "exomem.breakGlass.reaperUser" -}}
system:serviceaccount:{{ .Values.cellctl.namespace }}:{{ include "exomem.breakGlass.reaperName" . }}
{{- end -}}
