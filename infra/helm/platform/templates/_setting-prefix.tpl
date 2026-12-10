{{- /*
The prefix of every Evermatter setting name that this chart writes into a platform workload.
Every reader accepts EXOMEM_ and EVERMATTER_ from v0.206.0, and the pinned gateway reads both.
cellctl names a cell's settings from that cell's own image (cellctl setting_alias.emitted_prefix).
The scheduler's secret name keeps EXOMEM_: the control-plane contract file fixes it.
*/ -}}
{{- define "exomem.settingPrefix" -}}EVERMATTER_{{- end -}}
{{- /*
A CEL map of the settings in the dict `.`, keyed by setting suffix, under the admitted pod's prefix (the policy's
settingPrefix variable), so one map holds a pod written with either prefix.
*/ -}}
{{- define "exomem.celSettings" -}}
{{- $entries := list }}
{{- range $suffix, $value := . }}
{{- $entries = append $entries (printf "variables.settingPrefix + %s: %s" (squote $suffix) (toJson $value)) }}
{{- end }}
{{- printf "{%s}" (join ", " $entries) }}
{{- end -}}
{{- /* A CEL list of every name of each setting suffix in .suffixes, one per prefix in .prefixes. */ -}}
{{- define "exomem.celSpellings" -}}
{{- $names := list }}
{{- range $suffix := .suffixes }}
{{- range $prefix := $.prefixes }}
{{- $names = append $names (printf "%s%s" $prefix $suffix) }}
{{- end }}
{{- end }}
{{- $names | toJson }}
{{- end -}}
