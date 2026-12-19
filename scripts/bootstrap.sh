#!/usr/bin/env bash
# Create .env from .env.example and generate any blank secrets. Safe to re-run: never overwrites values.
set -euo pipefail
cd "$(dirname "$0")/.."

[ -f .env ] || { cp .env.example .env; echo "Created .env from .env.example"; }

fill() { # fill KEY "generated value": set only when the key is blank
  local key="$1" value="$2"
  if grep -Eq "^${key}=$" .env; then
    # '|' is not produced by hex/base64 output, so it is a safe sed delimiter
    sed -i.bak "s|^${key}=\$|${key}=${value}|" .env && rm -f .env.bak
    echo "Generated ${key}"
  fi
}

fill SECRET_KEY "$(openssl rand -hex 32)"
fill POSTGRES_PASSWORD "$(openssl rand -hex 16)"
fill DEMO_ACCOUNT_PASSWORD "$(openssl rand -hex 8)-Demo1"

echo
echo "Next:  docker compose up --build"
echo "Demo logins (development only) use the DEMO_ACCOUNT_PASSWORD value in .env:"
echo "  analyst@demo.example.com  reviewer@demo.example.com  admin@demo.example.com"
