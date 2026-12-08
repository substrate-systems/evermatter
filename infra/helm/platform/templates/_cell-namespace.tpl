{{- /*
The names of a cell namespace: exo-cell-<16 lowercase base32 cell id> for a cell
created before the namespace-name flip, or evm-cell-<16 lowercase base32 cell
id> after it. Admission policies that confine a controller to cell namespaces
include this one pattern, so the cellctl scope and the key custodian scope
cannot drift apart. The shared renderer constants (keycustodian.cells) name
namespaces the same way. Both prefixes are nine characters, so substring(9)
reads the cell id from either name.
*/ -}}
{{- define "exomem.cellNamespacePattern" -}}
^({{ include "exomem.cellNamespacePrefix" . }}|{{ include "exomem.newCellNamespacePrefix" . }})[a-z2-7]{16}$
{{- end -}}

{{- /* The legacy prefix of a cell namespace. The protected executor reads it to name a cell's namespace from its ID. */ -}}
{{- define "exomem.cellNamespacePrefix" -}}
exo-cell-
{{- end -}}

{{- /* The prefix of cells created after D7's later cutover; readers accept it now, no cell takes it yet. */ -}}
{{- define "exomem.newCellNamespacePrefix" -}}
evm-cell-
{{- end -}}
