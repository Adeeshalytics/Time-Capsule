{{- define "capsule.name" -}}
{{- if contains .Chart.Name .Release.Name }}{{ .Release.Name | trunc 40 | trimSuffix "-" }}{{ else }}{{ printf "%s-%s" .Release.Name .Chart.Name | trunc 40 | trimSuffix "-" }}{{ end }}
{{- end }}

{{- define "capsule.selector" -}}
app.kubernetes.io/name: {{ .Chart.Name }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{- define "capsule.labels" -}}
{{ include "capsule.selector" . }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" }}
{{- end }}

{{- define "capsule.image" -}}
{{- if .Values.image.digest }}{{ .Values.image.repository }}@{{ .Values.image.digest }}{{ else }}{{ .Values.image.repository }}:{{ .Values.image.tag | default .Chart.AppVersion }}{{ end }}
{{- end }}

{{- define "capsule.secret" -}}
{{- if .Values.existingSecret }}{{ .Values.existingSecret }}{{ else if .Values.demo.enabled }}{{ include "capsule.name" . }}-demo{{ else }}{{ fail "Set existingSecret, or demo.enabled=true to try it out" }}{{ end }}
{{- end }}

{{- define "capsule.pod" -}}
serviceAccountName: {{ include "capsule.name" . }}
automountServiceAccountToken: false
{{- with .Values.imagePullSecrets }}
imagePullSecrets: {{ toYaml . | nindent 2 }}
{{- end }}
securityContext:
  runAsNonRoot: true
  runAsUser: 10001
  runAsGroup: 10001
  seccompProfile: {type: RuntimeDefault}
volumes:
  - name: tmp
    emptyDir: {sizeLimit: 256Mi}
{{- end }}

{{- define "capsule.container" -}}
image: {{ include "capsule.image" . }}
imagePullPolicy: {{ .Values.image.pullPolicy }}
securityContext:
  allowPrivilegeEscalation: false
  readOnlyRootFilesystem: true
  capabilities: {drop: [ALL]}
volumeMounts:
  - {name: tmp, mountPath: /tmp}
{{- end }}

{{- define "capsule.env" -}}
{{- $secret := include "capsule.secret" . -}}
- name: HOME
  value: /tmp
- name: CAPSULE_MASTER_KEY
  valueFrom: {secretKeyRef: {name: {{ $secret }}, key: master-key}}
- name: CAPSULE_SIGNING_KEY
  valueFrom: {secretKeyRef: {name: {{ $secret }}, key: signing-key}}
- name: CAPSULE_S3_ACCESS_KEY
  valueFrom: {secretKeyRef: {name: {{ $secret }}, key: s3-access-key}}
- name: CAPSULE_S3_SECRET_KEY
  valueFrom: {secretKeyRef: {name: {{ $secret }}, key: s3-secret-key}}
- name: CAPSULE_S3_ENDPOINT
  value: {{ .Values.storage.endpoint | default (ternary (printf "http://%s-objects:8333" (include "capsule.name" .)) "" .Values.demo.enabled) | required "Set storage.endpoint" | quote }}
- name: CAPSULE_S3_REGION
  value: {{ .Values.storage.region | quote }}
- name: CAPSULE_ANCHOR_DAYS
  value: {{ .Values.storage.anchorDays | quote }}
- name: CAPSULE_ARCHIVE_DAYS
  value: {{ .Values.storage.archiveDays | quote }}
- name: CAPSULE_API
  value: http://{{ include "capsule.name" . }}-api:8000
- name: CAPSULE_MODEL
  value: {{ .Values.model | quote }}
- name: CAPSULE_REQUESTS_PER_MINUTE
  value: {{ .Values.requestsPerMinute | quote }}
{{- with .Values.noticeHosts }}
- name: CAPSULE_NOTICE_HOSTS
  value: {{ join "," . | quote }}
{{- end }}
{{- with .Values.signIn.issuer }}
- name: CAPSULE_ISSUER
  value: {{ . | quote }}
{{- end }}
{{- with .Values.signIn.keysUrl }}
- name: CAPSULE_ISSUER_KEYS
  value: {{ . | quote }}
{{- end }}
{{- with .Values.redisUrl }}
- name: CAPSULE_REDIS_URL
  value: {{ . | quote }}
{{- end }}
{{- with .Values.kafkaServers }}
- name: CAPSULE_KAFKA_SERVERS
  value: {{ . | quote }}
{{- end }}
{{- with .Values.tracingEndpoint }}
- name: OTEL_EXPORTER_OTLP_ENDPOINT
  value: {{ . | quote }}
{{- end }}
{{- end }}

{{- define "capsule.appEnv" -}}
{{ include "capsule.env" . }}
- name: CAPSULE_DATABASE_URL
  valueFrom: {secretKeyRef: {name: {{ include "capsule.secret" . }}, key: database-url}}
{{- end }}
