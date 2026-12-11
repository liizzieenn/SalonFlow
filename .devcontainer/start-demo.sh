#!/usr/bin/env bash
# Start the dev stack inside a Codespace (or any dev container) and seed the demo.
set -euo pipefail
cd "$(dirname "$0")/.."

if [ ! -f .env ]; then
    cp .env.example .env
    # Codespaces serves forwarded ports on https://<name>-8000.app.github.dev.
    sed -i 's/^DJANGO_ALLOWED_HOSTS=.*/DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1,.app.github.dev/' .env
    sed -i 's|^DJANGO_CSRF_TRUSTED_ORIGINS=.*|DJANGO_CSRF_TRUSTED_ORIGINS=https://*.app.github.dev|' .env
    sed -i 's/^DJANGO_SECURE_SSL_REDIRECT=.*/DJANGO_SECURE_SSL_REDIRECT=False/' .env
fi

docker compose up -d --build

echo "Waiting for the app to start..."
for _ in $(seq 1 90); do
    if curl -fsS http://localhost:8000/health/ >/dev/null 2>&1; then
        break
    fi
    sleep 2
done

docker compose exec -T web python manage.py seed_demo --if-missing

cat <<'MSG'

SalonFlow is running. Open the "Ports" tab and click the globe next to port 8000.
  Booking page:  /s/demo/book/      (English: /en/s/demo/book/)
  Dashboard:     /dashboard/        owner: demo / salonflow-demo
                                    staff: demo-staff / salonflow-demo
MSG
