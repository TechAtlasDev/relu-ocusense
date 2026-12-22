#!/usr/bin/env bash
# Prepara Google Cloud: una cuenta de servicio para CuVo, el bucket donde guarda tus proyectos y la cola que lo
# despierta para los recordatorios. Se puede repetir sin problema.
# La cuenta solo puede usar ese bucket y esa cola: el agente ejecuta comandos y no debe alcanzar el resto del proyecto.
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
gcloud services enable cloudtasks.googleapis.com --project="$project"
if ! gcloud tasks queues describe cuvo --project="$project" --location="$region" >/dev/null 2>&1; then
  # Si el bot falla al recibir un aviso, se reintenta cada vez más espaciado durante un día.
  gcloud tasks queues create cuvo --project="$project" --location="$region" \
    --max-attempts=-1 --max-retry-duration=86400s --min-backoff=10s --max-backoff=600s --max-concurrent-dispatches=1
fi
# Una cuenta recién creada tarda unos segundos en poder recibir permisos.
for attempt in 1 2 3 4 5 6; do
  if gcloud storage buckets add-iam-policy-binding "$bucket" \
    --member="serviceAccount:$account" --role=roles/storage.objectUser >/dev/null &&
    gcloud tasks queues add-iam-policy-binding cuvo --project="$project" --location="$region" \
      --member="serviceAccount:$account" --role=roles/cloudtasks.enqueuer >/dev/null; then
    echo "Listo: CuVo usará $account, con acceso solo a $bucket y a su cola de avisos"
    exit 0
  fi
  echo "Reintento en 5 segundos ($attempt/6)…"
  sleep 5
done
echo "No se pudieron dar los permisos. Vuelve a ejecutar este comando." >&2
exit 1
