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

# A copied .env.example keeps "change-me" placeholders: the executor refuses them and the brain
# would run without auth (D-083). Existing values are never rewritten (a new POSTGRES_PASSWORD would
# lock the brain out of an initialised database), so stop and say which keys to fix. Values are
# never printed.
placeholders=$(grep -E '^[A-Z0-9_]+=change-me' .env | cut -d= -f1 | tr '\n' ' ' || true)
if [ -n "$placeholders" ]; then
  echo "ERROR: .env still has placeholder values for: ${placeholders}" >&2
  echo "  Fresh install (no data yet): delete .env and run 'make up' again to generate secrets." >&2
  echo "  Otherwise set each key to a random value, e.g. \$(openssl rand -hex 24)." >&2
  exit 1
fi
