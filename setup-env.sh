#!/bin/sh
set -eu
cd "$(dirname "$0")"
umask 077

if [ -e .env ]; then
    printf '%s\n' '.env already exists.'
    exit 1
fi

django_key=$(openssl rand -hex 40)
fernet_key=$(openssl rand -base64 32 | tr '+/' '-_' | tr -d '\n')
postgres_password=$(openssl rand -hex 24)
(
    set -C
    sed -e "s/^DJANGO_SECRET_KEY=.*/DJANGO_SECRET_KEY=$django_key/" \
        -e "s/^TORRENTWATCH_ENCRYPTION_KEY=.*/TORRENTWATCH_ENCRYPTION_KEY=$fernet_key/" \
        -e "s/^POSTGRES_PASSWORD=.*/POSTGRES_PASSWORD=$postgres_password/" .env.example > .env
)
printf '%s\n' 'Created .env.'
