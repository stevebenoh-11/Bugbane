#!/usr/bin/env bash
# Create .env from .env.example, or add keys that .env.example gained since .env was created.
# Every "change-me" value becomes a fresh random secret. Existing values are never changed.
set -euo pipefail
cd "$(dirname "$0")/.."

secret() { openssl rand -hex 24; }

render() { # one .env.example line -> the line to write
  local line=$1
  if [[ "$line" =~ ^([A-Z0-9_]+)=change-me ]]; then
    printf '%s=%s\n' "${BASH_REMATCH[1]}" "$(secret)"
  else
    printf '%s\n' "$line"
  fi
}

if [ ! -f .env ]; then
  while IFS= read -r line; do render "$line"; done < .env.example > .env
  chmod 600 .env
  echo "Created .env with random secrets. Add ANTHROPIC_API_KEY to it (or set LLM_PROVIDER=none)."
  exit 0
fi

while IFS= read -r line; do
  [[ "$line" =~ ^([A-Z0-9_]+)= ]] || continue
  key=${BASH_REMATCH[1]}
  grep -q "^${key}=" .env && continue
  render "$line" >> .env
  echo "Added missing ${key} to .env"
done < .env.example
