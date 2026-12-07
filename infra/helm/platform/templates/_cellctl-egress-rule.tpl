{{- /*
The CEL conditions that pin one runtime-ingress egress rule: a single peer, the
named service pod in the platform namespace, on one TCP port. `index` is the
rule's position in the policy's egress list. It prints no closing parenthesis.
*/ -}}
{{- define "exomem.cellctl.egressRule" -}}
size(variables.np.egress[{{ .index }}].to) == 1 &&
              !has(variables.np.egress[{{ .index }}].to[0].ipBlock) &&
              variables.np.egress[{{ .index }}].to[0].namespaceSelector.matchLabels ==
                {'kubernetes.io/metadata.name': {{ .namespace | quote }}} &&
              !has(variables.np.egress[{{ .index }}].to[0].namespaceSelector.matchExpressions) &&
              variables.np.egress[{{ .index }}].to[0].podSelector.matchLabels ==
                {'app.kubernetes.io/name': '{{ .pod }}'} &&
              !has(variables.np.egress[{{ .index }}].to[0].podSelector.matchExpressions) &&
              size(variables.np.egress[{{ .index }}].ports) == 1 &&
              variables.np.egress[{{ .index }}].ports[0].protocol == 'TCP' &&
              variables.np.egress[{{ .index }}].ports[0].port == {{ .port }} &&
              !has(variables.np.egress[{{ .index }}].ports[0].endPort)
{{- end }}

{{- /*
D7 stored-identifier readers: the exomem.io -> evermatter.ai rename. Writers still
emit the exomem.io spellings; every CEL label read accepts the evermatter.ai
spelling too. `exomem.celDualValue` emits the new-spelling-first read of `key` on
the labels-map CEL expression `labels` (empty when both spellings are absent);
`exomem.celNoConflict` emits the refusal clause: both spellings present must
agree, the way a malformed label is refused.
*/ -}}
{{- define "exomem.celDualValue" -}}
{{ .labels }}[?'{{ .key | replace "exomem.io/" "evermatter.ai/" }}'].orValue({{ .labels }}[?'{{ .key }}'].orValue(''))
{{- end -}}
{{- define "exomem.celNoConflict" -}}
!('{{ .key }}' in {{ .labels }} && '{{ .key | replace "exomem.io/" "evermatter.ai/" }}' in {{ .labels }} && {{ .labels }}['{{ .key }}'] != {{ .labels }}['{{ .key | replace "exomem.io/" "evermatter.ai/" }}'])
{{- end -}}

{{- /* A workload can resolve an internal service through the cluster DNS pods. */ -}}
{{- define "exomem.cellctl.dnsEgressRule" -}}
{{- $rule := printf "variables.np.egress[%d]" .index -}}
size({{ $rule }}.to) == 1 &&
              !has({{ $rule }}.to[0].ipBlock) &&
              {{ $rule }}.to[0].namespaceSelector.matchLabels == {'kubernetes.io/metadata.name': 'kube-system'} &&
              !has({{ $rule }}.to[0].namespaceSelector.matchExpressions) &&
              {{ $rule }}.to[0].podSelector.matchLabels == {'k8s-app': 'kube-dns'} &&
              !has({{ $rule }}.to[0].podSelector.matchExpressions) &&
              size({{ $rule }}.ports) == 2 &&
              {{ $rule }}.ports.all(p, p.protocol in ['UDP', 'TCP'] && p.port == 53 && !has(p.endPort))
{{- end }}
