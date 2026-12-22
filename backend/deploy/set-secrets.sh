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

ask() { # ask SECRETO "pregunta" "patrón" [required] -> $value; vacío = no cambiarlo
  while true; do
    read -rsp "$2: " value
    echo
    value=$(printf %s "$value" | tr -d '[:space:]')
    if [[ -z $value ]]; then
      if [[ ${4:-} == required ]] && ! grep -qx "$1" <<<"$saved"; then
        echo "  ✗ No llegó nada y este es obligatorio. Pega con Ctrl+Shift+V y pulsa Enter."
        continue
      fi
      echo "  – sin cambios"
      return
    fi
    [[ $value =~ $3 ]] && return
    echo "  ✗ Llegaron ${#value} caracteres, pero no con el formato esperado. Cópialo completo y prueba otra vez."
  done
}

saved=$(gcloud secrets list --project="$project" --format='value(name)' </dev/null)
echo "Pega cada valor con Ctrl+Shift+V y pulsa Enter. No se verá al pegarlo."
ask cuvo-access-key-hash "1/4 Tu clave de /auth (cuvo_…)" '^cuvo_[A-Za-z0-9_-]{43}$' required
[[ -z $value ]] || printf %s "$value" | sha256sum | cut -d' ' -f1 | tr -d '\n' | save cuvo-access-key-hash
ask cuvo-claude-token "2/4 Token de Claude (sk-ant-oat…)" '^sk-ant-oat[A-Za-z0-9_-]{20,}$' required
[[ -z $value ]] || printf %s "$value" | save cuvo-claude-token
ask cuvo-cloudinary-url "3/4 Opcional, Enter para saltar: Cloudinary (cloudinary://…)" '^cloudinary://[^:]+:[^@]+@.+$'
[[ -z $value ]] || printf %s "$value" | save cuvo-cloudinary-url
ask cuvo-github-token "4/4 Opcional, Enter para saltar: GitHub (ghp_… o github_pat_…)" '^(ghp_|github_pat_)[A-Za-z0-9_]+$'
[[ -z $value ]] || printf %s "$value" | save cuvo-github-token
echo "Listo: los secretos están guardados."
