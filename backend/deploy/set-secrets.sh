#!/usr/bin/env bash
# Guarda los secretos de CuVo en Secret Manager. Lo que pegas no se ve ni queda en el historial.
# Uso: bash deploy/set-secrets.sh ID_DEL_PROYECTO_DE_GOOGLE_CLOUD
set -euo pipefail

project=${1:?Indica el ID de tu proyecto de Google Cloud}
account="cuvo-agent@$project.iam.gserviceaccount.com"

save() { # save NOMBRE < valor
  if ! gcloud secrets describe "$1" --project="$project" >/dev/null 2>&1 </dev/null; then
    gcloud secrets create "$1" --project="$project" --replication-policy=automatic --quiet </dev/null
  fi
  gcloud secrets versions add "$1" --project="$project" --data-file=- --quiet
  gcloud secrets add-iam-policy-binding "$1" --project="$project" --quiet \
    --member="serviceAccount:$account" --role=roles/secretmanager.secretAccessor >/dev/null </dev/null
  echo "  ✓ $1"
}

ask() { # ask "pregunta" "patrón" -> $value; vacío = saltar
  while true; do
    read -rsp "$1: " value
    echo
    value=$(printf %s "$value" | tr -d '[:space:]')
    [[ -z $value || $value =~ $2 ]] && return
    echo "  No tiene el formato esperado. Prueba otra vez, o pulsa Enter para saltarlo."
  done
}

echo "Pega cada valor y pulsa Enter. No verás nada al pegar. Enter vacío = no cambiarlo."
ask "1/4 Tu clave de /auth (cuvo_…)" '^cuvo_[A-Za-z0-9_-]{43}$'
[[ -z $value ]] || printf %s "$value" | sha256sum | cut -d' ' -f1 | tr -d '\n' | save cuvo-access-key-hash
ask "2/4 Token de Claude (sk-ant-oat…)" '^sk-ant-oat[A-Za-z0-9_-]{20,}$'
[[ -z $value ]] || printf %s "$value" | save cuvo-claude-token
ask "3/4 Opcional: Cloudinary (cloudinary://…)" '^cloudinary://[^:]+:[^@]+@.+$'
[[ -z $value ]] || printf %s "$value" | save cuvo-cloudinary-url
ask "4/4 Opcional: token de GitHub (ghp_… o github_pat_…)" '^(ghp_|github_pat_)[A-Za-z0-9_]+$'
[[ -z $value ]] || printf %s "$value" | save cuvo-github-token
echo "Listo."
