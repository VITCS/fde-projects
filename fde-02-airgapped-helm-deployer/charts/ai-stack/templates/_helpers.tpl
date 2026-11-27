{{/* Reusable snippets. `include "name" .` pastes one in. */}}

{{/* Resource name for a component: "<release>-<component>", e.g. demo-postgres */}}
{{- define "ai-stack.name" -}}
{{- printf "%s-%s" .ctx.Release.Name .component | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/* Labels that identify which release/component a pod belongs to. NetworkPolicies select on these. */}}
{{- define "ai-stack.selectorLabels" -}}
app.kubernetes.io/name: ai-stack
app.kubernetes.io/instance: {{ .ctx.Release.Name }}
app.kubernetes.io/component: {{ .component }}
{{- end -}}

{{- define "ai-stack.labels" -}}
{{ include "ai-stack.selectorLabels" . }}
app.kubernetes.io/managed-by: {{ .ctx.Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .ctx.Chart.Name .ctx.Chart.Version }}
{{- end -}}

{{/*
Full image reference, always from the private registry:
  global.imageRegistry=localhost:5001 + images.postgres → localhost:5001/ai-stack/postgres:17.12-alpine3.24
*/}}
{{- define "ai-stack.image" -}}
{{- $reg := .ctx.Values.global.imageRegistry -}}
{{- if $reg -}}{{ printf "%s/%s:%s" (trimSuffix "/" $reg) .img.repository .img.tag }}{{- else -}}{{ printf "%s:%s" .img.repository .img.tag }}{{- end -}}
{{- end -}}

{{/* Pod-level hardening shared by every workload (Pod Security Standard: restricted). */}}
{{- define "ai-stack.podSecurity" -}}
automountServiceAccountToken: false
{{- with .ctx.Values.global.imagePullSecrets }}
imagePullSecrets: {{ toYaml . | nindent 2 }}
{{- end }}
securityContext:
  runAsNonRoot: true
  runAsUser: {{ .uid }}
  runAsGroup: {{ .uid }}
  fsGroup: {{ .uid }}
  seccompProfile: { type: RuntimeDefault }
{{- end -}}

{{/* Container-level hardening: no root, no privilege escalation, no Linux capabilities. */}}
{{- define "ai-stack.containerSecurity" -}}
securityContext:
  allowPrivilegeEscalation: false
  readOnlyRootFilesystem: true
  capabilities: { drop: ["ALL"] }
{{- end -}}
