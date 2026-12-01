{{/*
Whether the gateway holds the private half of its artifact signing pair: with artifact
transport or a non-empty upload list. The gateway then signs a proof for every cell, so
cellctl must hold the public half to give every cell its proof key. One helper, so the
two templates cannot disagree on who signs. Argument: the chart root. Renders "true" or
nothing.
*/}}
{{- define "exomem.gatewaySigns" -}}
{{- if or .Values.cloudGateway.artifactTransportEnabled .Values.cloudGateway.uploadCellIds -}}
true
{{- end -}}
{{- end -}}
