#!/usr/bin/env bash
# Create .env from .env.example, replacing every "change-me" with a fresh random secret.
# Never overwrites an existing .env.
set -euo pipefail
cd "$(dirname "$0")/.."

if [ -f .env ]; then
  echo ".env already exists, leaving it alone."
  exit 0
fi

while IFS= read -r line; do
  if [[ "$line" =~ ^([A-Z0-9_]+)=change-me ]]; then
    printf '%s=%s\n' "${BASH_REMATCH[1]}" "$(openssl rand -hex 24)"
  else
    printf '%s\n' "$line"
  fi
done < .env.example > .env
chmod 600 .env

echo "Created .env with random secrets. Add ANTHROPIC_API_KEY to it (or set LLM_PROVIDER=none)."
echo "Dashboard login: $(grep '^ADMIN_USERNAME=' .env | cut -d= -f2) / see ADMIN_PASSWORD in .env"
