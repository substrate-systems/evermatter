{{/*
Whether the gateway holds the private half of its artifact signing pair: with artifact
transport or a non-empty upload list. The gateway then signs a proof for every cell, so
cellctl must hold the public half to give every cell its proof key. One helper, so the
two templates cannot disagree on who signs. Argument: the chart root. Renders "true" or
nothing.
*/}}
{{- define "exomem.gatewaySigns" -}}
{{- if or .Values.cloudGateway.artifactTransportEnabled (include "exomem.uploadCells" .) -}}
true
{{- end -}}
{{- end -}}

{{/*
Whether any cell is selected for uploads: a non-empty cloudGateway.uploadCellIds, or
cloudGateway.uploadAllCells for every cell. One helper, so the gateway, cellctl and ingress
templates cannot disagree. Argument: the chart root. Renders "true" or nothing.
*/}}
{{- define "exomem.uploadCells" -}}
{{- if or .Values.cloudGateway.uploadCellIds .Values.cloudGateway.uploadAllCells -}}
true
{{- end -}}
{{- end -}}
