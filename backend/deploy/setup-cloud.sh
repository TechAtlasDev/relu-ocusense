#!/usr/bin/env bash
# Prepara Google Cloud, una sola vez: una cuenta de servicio para CuVo y el bucket donde guarda tus proyectos.
# La cuenta solo puede usar ese bucket: el agente ejecuta comandos y no debe alcanzar el resto del proyecto.
# Uso: bash deploy/setup-cloud.sh ID_DEL_PROYECTO_DE_GOOGLE_CLOUD
set -euo pipefail

project=${1:?Indica el ID de tu proyecto de Google Cloud}
region=us-central1
account="cuvo-agent@$project.iam.gserviceaccount.com"
bucket="gs://$project-cuvo"

if ! gcloud iam service-accounts describe "$account" --project="$project" >/dev/null 2>&1; then
  gcloud iam service-accounts create cuvo-agent --project="$project" --display-name="CuVo (Cloud Run)"
fi
if ! gcloud storage buckets describe "$bucket" --project="$project" >/dev/null 2>&1; then
  gcloud storage buckets create "$bucket" --project="$project" --location="$region" \
    --uniform-bucket-level-access --public-access-prevention
fi
# Una cuenta recién creada tarda unos segundos en poder recibir permisos.
for attempt in 1 2 3 4 5 6; do
  if gcloud storage buckets add-iam-policy-binding "$bucket" \
    --member="serviceAccount:$account" --role=roles/storage.objectUser >/dev/null; then
    echo "Listo: CuVo usará $account, con acceso solo a $bucket"
    exit 0
  fi
  echo "Reintento en 5 segundos ($attempt/6)…"
  sleep 5
done
echo "No se pudo dar acceso al bucket. Vuelve a ejecutar este comando." >&2
exit 1
