{{/*
Generate a full name using the release name and chart name
*/}}
{{- define "codestructure.fullname" -}}
{{- printf "%s-%s" .Release.Name .Chart.Name | trunc 63 | trimSuffix "-" -}}
{{- end }}

{{/*
Generate chart name
*/}}
{{- define "codestructure.name" -}}
{{- .Chart.Name -}}
{{- end }}

