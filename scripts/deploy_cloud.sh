#!/usr/bin/env bash
# Deploy Sentinel to one Ubuntu VM (Phase 11, docs/CLOUD_DEPLOYMENT.md). Idempotent: run it again
# after every code change. You run it; nothing here runs from CI.
#
# From your machine (copies the repo over SSH, then runs the VM half there):
#   ADMIN_IP=203.0.113.7 ./scripts/deploy_cloud.sh ubuntu@198.51.100.20
# On the VM itself, from a copy of the repo:
#   ./scripts/deploy_cloud.sh --remote
#
# Settings (environment variables, all optional unless marked):
#   SENTINEL_DOMAIN  public name for HTTPS; default <vm-ip>.sslip.io (needs the host as an IPv4)
#   ADMIN_IP         the only source allowed to SSH (ufw); default: the IP of the current SSH client
#   ADMIN_USERNAME   dashboard admin login (default: keep .env's value, `admin` on first deploy)
#   ADMIN_PASSWORD   dashboard admin password (default: keep .env's; first deploy: random)
#   ANTHROPIC_API_KEY  LLM key (default: keep .env's). None at all -> the LLM stays disabled and
#                    RCA runs in degraded mode; set LLM_PROVIDER=mock for the scripted provider
#   GEMINI_API_KEY   key for LLM_PROVIDER=gemini (default: keep .env's), handled like ANTHROPIC_API_KEY
#   GROQ_API_KEY     key for LLM_PROVIDER=groq (default: keep .env's), handled like ANTHROPIC_API_KEY
#   LLM_PROVIDER     anthropic | gemini | groq | ollama | mock | none (default: keep .env's)
#   CHAOS_ENABLED    true (default, the demo needs the Chaos Lab) | false
#   REMOTE_DIR       where the repo lives on the VM (default: ~/sentinel)
#   SSH_OPTS         extra ssh options, e.g. "-i $HOME/.ssh/sentinel -p 22" (key auth required)
# The VM user needs passwordless sudo (the default on cloud images).
#
# Secrets never go on a command line or into the output: ADMIN_PASSWORD and the LLM API keys
# travel over the SSH session's stdin and are written straight into the VM's .env (mode 600).
# The VM's .env is generated there by scripts/init_env.sh; your local .env is never copied.
set -euo pipefail

REPO_DIR=$(cd "$(dirname "$0")/.." && pwd)
COMPOSE_FILES=docker-compose.yml:docker-compose.cloud.yml
SECRET_KEYS=(ADMIN_PASSWORD ANTHROPIC_API_KEY GEMINI_API_KEY GROQ_API_KEY)

log() { printf '\033[36m==>\033[0m %s\n' "$*"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

is_ipv4() { [[ $1 =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]]; }

# ------------------------------------------------------------------------------------ local half
local_main() {
  local target=$1 host
  host=${target#*@}
  command -v rsync >/dev/null || die "rsync is required on this machine"
  command -v ssh >/dev/null || die "ssh is required on this machine"
  local remote_dir=${REMOTE_DIR:-sentinel}
  # shellcheck disable=SC2206  # SSH_OPTS is a list of options on purpose
  local ssh_opts=(-o BatchMode=yes ${SSH_OPTS:-})
  local domain=${SENTINEL_DOMAIN:-}
  if [ -z "$domain" ]; then
    is_ipv4 "$host" || die "set SENTINEL_DOMAIN (the host '$host' is not an IPv4 address)"
    domain="$host.sslip.io"
  fi

  log "Preparing $target (rsync)"
  # shellcheck disable=SC2029  # remote_dir expands locally on purpose
  ssh "${ssh_opts[@]}" "$target" "command -v rsync >/dev/null || \
    (sudo apt-get update -qq && sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq rsync)"

  log "Copying the repo to $target:$remote_dir (no .git, no .env, no local caches)"
  rsync -az --delete -e "ssh ${ssh_opts[*]}" \
    --include .env.example --exclude .git/ --exclude '.env' --exclude '.env.*' \
    --exclude .venv/ --exclude node_modules/ --exclude dashboard/dist/ --exclude __pycache__/ \
    --exclude .mypy_cache/ --exclude .ruff_cache/ --exclude .pytest_cache/ --exclude eval/runs/ \
    --exclude playwright-report/ --exclude test-results/ --exclude '*.log' \
    "$REPO_DIR/" "$target:$remote_dir/"

  log "Running the VM half on $target"
  local env_args=() key
  for key in SENTINEL_DOMAIN ADMIN_IP ADMIN_USERNAME LLM_PROVIDER CHAOS_ENABLED; do
    local value=${!key:-}
    [ "$key" = SENTINEL_DOMAIN ] && value=$domain
    [ -n "$value" ] && env_args+=("$(printf '%s=%q' "$key" "$value")")
  done
  # Secrets: stdin only (one KEY=value line each), never argv.
  {
    for key in "${SECRET_KEYS[@]}"; do
      [ -n "${!key:-}" ] && printf '%s=%s\n' "$key" "${!key}"
    done
    true
  } | ssh "${ssh_opts[@]}" "$target" \
    "cd $(printf '%q' "$remote_dir") && env ${env_args[*]} SECRETS_ON_STDIN=1 bash scripts/deploy_cloud.sh --remote"
}

# --------------------------------------------------------------------------------------- VM half
set_env() { # set_env KEY VALUE: replace or append in .env without echoing the value
  local key=$1 value=$2 tmp
  # Compose interpolates $ and cuts at " #" in unquoted .env values: single-quote anything unusual.
  if [[ ! $value =~ ^[A-Za-z0-9_.:/@+,=-]*$ ]]; then
    [[ $value != *"'"* ]] || die "$key must not contain a single quote"
    value="'$value'"
  fi
  tmp=$(mktemp .env.XXXXXX)
  chmod 600 "$tmp"
  local found=0 line
  while IFS= read -r line || [ -n "$line" ]; do
    if [[ $line == "$key="* ]]; then
      printf '%s=%s\n' "$key" "$value"
      found=1
    else
      printf '%s\n' "$line"
    fi
  done < .env > "$tmp"
  [ "$found" = 1 ] || printf '%s=%s\n' "$key" "$value" >> "$tmp"
  mv "$tmp" .env
}

env_value() { # env_value KEY: the current value in .env (used for checks, never printed)
  local line
  line=$(grep -E "^$1=" .env | tail -n1 || true)
  line=${line#*=}
  printf '%s' "${line%%#*}" | sed -e 's/[[:space:]]*$//'
}

as_docker() { # run a command with docker access, even before a re-login picks up the group
  if docker info >/dev/null 2>&1; then
    "$@"
  else
    sg docker -c "$(printf '%q ' "$@")"
  fi
}

remote_main() {
  cd "$REPO_DIR"
  [ -f docker-compose.cloud.yml ] || die "run this from the Sentinel repo"
  command -v sudo >/dev/null || die "sudo is required"
  [ "$(id -u)" != 0 ] || die "run as a sudo-capable user, not root (files must belong to you)"

  # Secrets from the SSH session (never argv); then detach stdin so nothing else consumes it.
  local -A secrets=()
  if [ "${SECRETS_ON_STDIN:-0}" = 1 ]; then
    local line key
    while IFS= read -r line; do
      key=${line%%=*}
      case " ${SECRET_KEYS[*]} " in *" $key "*) secrets[$key]=${line#*=} ;; esac
    done
    exec </dev/null
  else
    for key in "${SECRET_KEYS[@]}"; do
      [ -n "${!key:-}" ] && secrets[$key]=${!key}
    done
  fi

  log "Packages (docker, make, openssl, ufw)"
  local missing=()
  command -v make >/dev/null || missing+=(make)
  command -v openssl >/dev/null || missing+=(openssl)
  command -v ufw >/dev/null || missing+=(ufw)
  command -v curl >/dev/null || missing+=(curl)
  if [ ${#missing[@]} -gt 0 ]; then
    sudo apt-get update -qq
    sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "${missing[@]}"
  fi
  if ! sudo docker compose version >/dev/null 2>&1; then
    log "Installing Docker Engine + Compose plugin (get.docker.com)"
    curl -fsSL https://get.docker.com | sudo sh
  fi
  sudo systemctl enable --now docker >/dev/null
  id -nG "$USER" | grep -qw docker || sudo usermod -aG docker "$USER"

  log "Generating .env on the VM (random secrets for every change-me)"
  ./scripts/init_env.sh
  chmod 600 .env
  set_env COMPOSE_FILE "$COMPOSE_FILES"
  set_env SENTINEL_ENV cloud
  local domain=${SENTINEL_DOMAIN:-$(env_value SENTINEL_DOMAIN)}
  if [ -z "$domain" ]; then
    local ip
    ip=$(curl -4 -fsS --max-time 10 https://api.ipify.org || true)
    is_ipv4 "$ip" || die "set SENTINEL_DOMAIN (could not find this VM's public IPv4)"
    domain="$ip.sslip.io"
  fi
  set_env SENTINEL_DOMAIN "$domain"
  set_env CHAOS_ENABLED "${CHAOS_ENABLED:-$(env_value CHAOS_ENABLED)}"
  [ -n "$(env_value CHAOS_ENABLED)" ] || set_env CHAOS_ENABLED true
  [ -n "${ADMIN_USERNAME:-}" ] && set_env ADMIN_USERNAME "$ADMIN_USERNAME"
  [ -n "${secrets[ADMIN_PASSWORD]:-}" ] && set_env ADMIN_PASSWORD "${secrets[ADMIN_PASSWORD]}"
  [ -n "${secrets[ANTHROPIC_API_KEY]:-}" ] && set_env ANTHROPIC_API_KEY "${secrets[ANTHROPIC_API_KEY]}"
  [ -n "${secrets[GEMINI_API_KEY]:-}" ] && set_env GEMINI_API_KEY "${secrets[GEMINI_API_KEY]}"
  [ -n "${secrets[GROQ_API_KEY]:-}" ] && set_env GROQ_API_KEY "${secrets[GROQ_API_KEY]}"
  [ -n "${LLM_PROVIDER:-}" ] && set_env LLM_PROVIDER "$LLM_PROVIDER"
  # Native Linux: the socket's real group (Docker Desktop's 1001 is wrong here).
  set_env DOCKER_SOCKET_GID "$(stat -c %g /var/run/docker.sock)"
  if [ "$(env_value LLM_PROVIDER)" = anthropic ] && [ -z "$(env_value ANTHROPIC_API_KEY)" ]; then
    log "WARNING: no ANTHROPIC_API_KEY: the LLM is disabled and RCA runs in degraded mode"
  fi
  if [ "$(env_value LLM_PROVIDER)" = gemini ] && [ -z "$(env_value GEMINI_API_KEY)" ]; then
    log "WARNING: no GEMINI_API_KEY: the LLM is disabled and RCA runs in degraded mode"
  fi
  if [ "$(env_value LLM_PROVIDER)" = groq ] && [ -z "$(env_value GROQ_API_KEY)" ]; then
    log "WARNING: no GROQ_API_KEY: the LLM is disabled and RCA runs in degraded mode"
  fi

  log "Firewall: 80/443 open, SSH only from the admin IP"
  local admin_ip=${ADMIN_IP:-${SSH_CLIENT%% *}}
  [ -n "$admin_ip" ] || die "set ADMIN_IP (the address you SSH from); refusing to lock SSH blindly"
  sudo ufw default deny incoming >/dev/null
  sudo ufw default allow outgoing >/dev/null
  sudo ufw allow from "$admin_ip" to any port 22 proto tcp comment 'sentinel: admin ssh' >/dev/null
  sudo ufw allow 80/tcp comment 'sentinel: http (acme + redirect)' >/dev/null
  sudo ufw allow 443/tcp comment 'sentinel: https' >/dev/null
  sudo ufw allow 443/udp comment 'sentinel: http/3' >/dev/null
  # Drop any earlier open-to-all SSH rules (cloud images often add one).
  local rule
  for rule in OpenSSH 22/tcp 22; do sudo ufw delete allow "$rule" >/dev/null 2>&1 || true; done
  sudo ufw --force enable >/dev/null
  log "ufw: SSH from $admin_ip only (also restrict it in your cloud provider's firewall)"

  log "Starting the stack (make up with the cloud override; the first build pulls the Flutter build image, about 7 GB unpacked, and takes several minutes)"
  as_docker docker volume create sentinel-caddy-data >/dev/null
  as_docker make up # .env's COMPOSE_FILE adds docker-compose.cloud.yml

  log "Waiting for https://$domain/api/health (certificate issuance can take a minute)"
  local i code=""
  for i in $(seq 1 60); do
    code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 "https://$domain/api/health" || true)
    [ "$code" = 200 ] && break
    sleep 5
  done
  [ "$code" = 200 ] || die "https://$domain/api/health answered '$code' after 5 min: \
check DNS, ports 80/443 in the cloud firewall, and 'docker compose logs caddy'"

  log "Sentinel is up: https://$domain"
  echo "  Companion app (phone): https://$domain/companion/"
  echo "  Login: the ADMIN_USERNAME / ADMIN_PASSWORD you passed, or read them on the VM with"
  echo "    grep -E '^ADMIN_(USERNAME|PASSWORD)=' $REPO_DIR/.env"
  echo "  Resilience check (on the VM): SENTINEL_URL=https://$domain python3 scripts/verify_resilience.py"
}

case "${1:-}" in
  --remote) remote_main ;;
  "" | -h | --help) awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$0" ;;
  -*) die "unknown option $1" ;;
  *) local_main "$1" ;;
esac
