{{- /*
The name of a cell namespace: exo-cell-<16 lowercase base32 cell id>. Admission policies
that confine a controller to cell namespaces include this one pattern, so the cellctl scope
and the key custodian scope cannot drift apart. The shared renderer constant
(keycustodian.cells.NAMESPACE_PREFIX) names namespaces the same way.
*/ -}}
{{- define "exomem.cellNamespacePattern" -}}
^{{ include "exomem.cellNamespacePrefix" . }}[a-z2-7]{16}$
{{- end -}}

{{- /* The prefix of a cell namespace. The protected executor reads it to name a cell's namespace from its ID. */ -}}
{{- define "exomem.cellNamespacePrefix" -}}
exo-cell-
{{- end -}}
