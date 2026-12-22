#!/usr/bin/env bash
# Construye la imagen en Google Cloud, la prueba y la publica en Cloud Run.
# Uso: bash deploy/deploy.sh ID_DEL_PROYECTO_DE_GOOGLE_CLOUD [imagen ya construida]
set -euo pipefail
cd "$(dirname "$0")/../.."

project=${1:?Indica el ID de tu proyecto de Google Cloud}
region=us-central1
service=relu-backend
image=${2:-"$region-docker.pkg.dev/$project/relu-repo/relu-backend:$(git rev-parse --short HEAD)-$(date +%s)"}

secrets="ACCESS_KEY_HASH=cuvo-access-key-hash:latest,CLAUDE_CODE_OAUTH_TOKEN=cuvo-claude-token:latest"
saved=$(gcloud secrets list --project="$project" --format='value(name)')
for name in cuvo-access-key-hash cuvo-claude-token; do
  grep -qx "$name" <<<"$saved" || { echo "Falta el secreto $name: ejecuta deploy/set-secrets.sh" >&2; exit 1; }
done
if grep -qx cuvo-cloudinary-url <<<"$saved"; then secrets+=",CLOUDINARY_URL=cuvo-cloudinary-url:latest"; fi

[ -n "${2:-}" ] || gcloud builds submit --project="$project" --config=backend/deploy/cloudbuild.yaml --substitutions="_IMAGE=$image,_CACHE=${image%:*}:latest" .

url=$(gcloud run services describe "$service" --project="$project" --region="$region" --format='value(status.url)')
vars="WEBHOOK_URL=$url,BACKUP_DIR=/bucket"
if gcloud tasks queues describe cuvo --project="$project" --location="$region" >/dev/null 2>&1; then
  vars+=",TASKS_QUEUE=projects/$project/locations/$region/queues/cuvo"
else
  echo "Aviso: sin la cola «cuvo» no habrá recordatorios. Créala con deploy/setup-cloud.sh" >&2
fi
# TELEGRAM_BOT_TOKEN ya está en el servicio y se conserva.
# max-instances=1: una sola instancia tiene los proyectos y las conversaciones.
# beta: los discos temporales aún no están en el comando estable.
gcloud beta run deploy "$service" --quiet --project="$project" --region="$region" --image="$image" \
  --service-account="cuvo-agent@$project.iam.gserviceaccount.com" \
  --update-env-vars="$vars" --update-secrets="$secrets" \
  --remove-env-vars=GEMINI_API_KEY,USE_WEBHOOK,WEBHOOK_SECRET_TOKEN \
  --allow-unauthenticated --execution-environment=gen2 --cpu=2 --memory=4Gi --cpu-boost \
  --min-instances=0 --max-instances=1 --max=1 --concurrency=80 --timeout=3600 --cpu-throttling \
  --clear-volumes --clear-volume-mounts \
  --add-volume="name=work,type=ephemeral-disk,size=10Gi" --add-volume-mount="volume=work,mount-path=/work" \
  --add-volume="name=bucket,type=cloud-storage,bucket=$project-cuvo,mount-options=uid=1000;gid=1000;file-mode=600;dir-mode=700" \
  --add-volume-mount="volume=bucket,mount-path=/bucket"
