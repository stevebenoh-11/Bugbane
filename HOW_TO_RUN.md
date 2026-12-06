# How to run Project Sentinel

Step by step, from the submission zip to a self-healing incident on screen. Total time: about
15 minutes, most of it the first image build.

## 1. What you need

| Requirement | Notes |
|---|---|
| Linux, or Windows 10/11 with **WSL2** (Ubuntu 22.04 or 24.04) | macOS with Docker Desktop should work but was not tested |
| **Docker** with the Compose v2 plugin | Docker Desktop (with WSL integration turned on for your distro) or Docker Engine |
| `make`, `bash`, `openssl`, `python3`, `unzip` | Ubuntu: `sudo apt install make openssl python3 unzip` |
| About **10 GB free disk** and 8 GB RAM | The Flutter build image for the companion app is about 7 GB; the running stack uses under 1 GB of RAM |
| Free local ports **3000, 3001, 8000, 8080, 9090** | Or change them in `.env`, see [Troubleshooting](#6-troubleshooting) |

An LLM API key is **optional**. Without one, Sentinel runs its deterministic root-cause analysis
and shows a DEGRADED MODE banner; detection, remediation and verification work the same.

## 2. Unpack

On Windows, run every command in a **WSL terminal** (Ubuntu), not PowerShell, and unpack inside
the Linux home folder: it is much faster than `/mnt/c` and keeps the scripts executable.

```bash
cd ~
unzip /mnt/c/Users/<you>/Downloads/sentinel-submission.zip   # adjust the path to the zip
cd sentinel
```

If you extracted the zip with Windows Explorer instead, make the scripts executable once:
`chmod +x scripts/*.sh`.

## 3. Start

```bash
make up
```

The first run takes several minutes. It:

1. builds the demo shop images (`shoplite:v1` and the "bad deploy" `shoplite:v2`);
2. creates `.env` with random secrets (database passwords, login, signing keys). **Do not copy
   `.env.example` to `.env` yourself**: a copied file keeps the `change-me` placeholders and the
   executor refuses to start;
3. builds and starts 14 containers and waits until every one is healthy, then lists them.

Check the status at any time with `make ps`.

## 4. Open it

| What | URL |
|---|---|
| **Dashboard** (the full console) | http://127.0.0.1:3000 |
| **Companion app** (Flutter, phone-sized) | http://127.0.0.1:3001 (redirects to `/companion/`) |
| Brain API health | http://127.0.0.1:8000/api/health |

Log in as **`admin`** with the generated password:

```bash
grep ^ADMIN_PASSWORD .env
```

The same login works in both apps. To see the companion as on a phone, open it in Chrome or Edge,
press F12, then Ctrl+Shift+M.

Wait until the **LEARNING BASELINE** banner disappears (about 3 minutes): Sentinel first learns
what normal traffic looks like.

## 5. See it work

Open **Chaos Lab** in the dashboard and inject a scenario (or run `make chaos S=S4` in the
terminal). Then watch **Incidents**: Sentinel detects the fault, finds the root cause with evidence,
fixes it through its executor, verifies the fix and resolves the incident. Good first picks:

| Scenario | What happens |
|---|---|
| **S4** `inventory` crashes | Detected, diagnosed as a crash, restarted automatically, verified |
| **S1** memory leak in `orders` | Memory exhaustion is **predicted** before it happens; restarted before the limit |
| **S3** bad deploy of `payments` | A rollback is proposed and **waits for your approval** (Approvals page or the companion app) |
| **S7** prompt-injection attack in the logs | The forged log lines are quarantined; the real fault is still diagnosed |

Each takes a few minutes from injection to RESOLVED; the incident page shows every step live.

All nine scenarios are described in the [README](README.md#scenarios). `make chaos S=reset` clears
every fault.

For the full scripted 7-minute demo (wipes data first, asks before doing so):

```bash
make demo
```

### Optional: turn on the AI

Edit `.env`, set one provider and its key, then run `make up` again:

| Provider | Settings in `.env` |
|---|---|
| Anthropic Claude | `LLM_PROVIDER=anthropic` and `ANTHROPIC_API_KEY=...` |
| Google Gemini | `LLM_PROVIDER=gemini`, `GEMINI_API_KEY=...`, and empty `LLM_MODEL_RCA=` / `LLM_MODEL_FAST=` |
| Groq | `LLM_PROVIDER=groq`, `GROQ_API_KEY=...`, and empty `LLM_MODEL_RCA=` / `LLM_MODEL_FAST=` |
| Ollama (local models) | `LLM_PROVIDER=ollama` (Ollama running on the host) |

With a working key the DEGRADED MODE banner goes away (the companion's Health tab shows the
`llm` component; http://127.0.0.1:8000/api/health shows it too). Spending stops at
`LLM_DAILY_BUDGET_USD` (default 5), after which Sentinel falls back to the deterministic analysis.

## 6. Troubleshooting

| Problem | Fix |
|---|---|
| `make: command not found`, or scripts fail with `\r` errors | Run in WSL/Linux, not PowerShell; unpack with `unzip` inside WSL (step 2) |
| `Permission denied` on `./scripts/...` | `chmod +x scripts/*.sh` |
| A port is already in use | In `.env`, uncomment and change `DASHBOARD_PORT`, `COMPANION_PORT`, `BRAIN_PORT`, `GATEWAY_PORT` or `PROMETHEUS_PORT`, then `make up`. Open the apps on the new ports |
| The executor keeps restarting | `.env` still has `change-me`: delete `.env` and run `make up` again (a new one is generated) |
| Sentinel sees no containers, or actions fail | `DOCKER_SOCKET_GID` in `.env` must be the group of the Docker socket: `1001` on Docker Desktop; on native Linux use `stat -c %g /var/run/docker.sock` |
| Forgot the password | `grep ^ADMIN_PASSWORD .env` |
| Anything else | `make logs S=sentinel-brain` (or another service name from `make ps`) |

## 7. Stop, reset, test

```bash
make down     # stop everything; data is kept
make up       # start again
make reset    # wipe all data and start clean
```

Tests (optional): `make install` once (Python 3.12 virtualenv and Node.js 24 for the dashboard),
then `make test` and `make lint`; `make companion-test` runs the Flutter app's tests in Docker.

## More

- [README.md](README.md): what Sentinel is, architecture, all make targets, honest limits.
- [docs/DEMO_SCRIPT.md](docs/DEMO_SCRIPT.md): the 7-minute demo, click by click.
- [docs/CLOUD_DEPLOYMENT.md](docs/CLOUD_DEPLOYMENT.md): deploy to one cloud VM with HTTPS
  (`make deploy HOST=ubuntu@<vm-ip>`).
