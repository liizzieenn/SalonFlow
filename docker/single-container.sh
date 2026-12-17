#!/bin/bash
# Run the whole app in ONE container: migrations, optional bootstrap, then gunicorn
# plus a Celery worker with embedded beat. Used on free PaaS plans (render.yaml)
# where separate worker services cost money. docker-compose.prod.yml does NOT use
# this; it runs web, celery and beat as separate services.
set -euo pipefail

python manage.py migrate --noinput

# Admin login from DJANGO_SUPERUSER_USERNAME / _EMAIL / _PASSWORD (Django reads them
# with --noinput). Free plans have no shell, so this is the way to create it.
if [ -n "${DJANGO_SUPERUSER_USERNAME:-}" ] && [ -n "${DJANGO_SUPERUSER_PASSWORD:-}" ]; then
    python manage.py shell -c "
import os
from django.contrib.auth import get_user_model
User = get_user_model()
name = os.environ['DJANGO_SUPERUSER_USERNAME']
if User.objects.filter(username=name).exists():
    print(f'Superuser {name!r} already exists.')
else:
    User.objects.create_superuser(
        username=name,
        email=os.environ.get('DJANGO_SUPERUSER_EMAIL', ''),
        password=os.environ['DJANGO_SUPERUSER_PASSWORD'],
    )
    print(f'Created superuser {name!r}.')
"
fi

if [ "${SEED_DEMO:-0}" = "1" ]; then
    python manage.py seed_demo --if-missing
fi

# --pool=solo keeps the worker to one process (free plans have 512 MB of RAM).
# No gossip/mingle/heartbeat: there is only one worker, and they cost Redis traffic
# (the free Redis Cloud plan allows 100 ops/s and 30 connections).
celery -A config worker --beat --pool=solo --loglevel=info \
    --without-gossip --without-mingle --without-heartbeat \
    --schedule /tmp/celerybeat-schedule &
celery_pid=$!
gunicorn config.wsgi:application -c "$(dirname "$0")/gunicorn.conf.py" &
web_pid=$!

trap 'kill -TERM "$web_pid" "$celery_pid" 2>/dev/null' TERM INT
# If either process dies, stop the other and exit so the platform restarts us.
wait -n "$web_pid" "$celery_pid" || true
kill -TERM "$web_pid" "$celery_pid" 2>/dev/null || true
wait
exit 1
