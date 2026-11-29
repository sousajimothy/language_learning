# Hosting on a Raspberry Pi

The practice API and the phone app run all the time on a Raspberry Pi in Docker Compose (epic #67), so daily practice works with the PC switched off. This follows the ClerkForge pattern on the Pis: a Compose stack bound to `127.0.0.1`, published privately with Tailscale Serve, never Funnel.

| What | Where |
|---|---|
| Pi | `pi5-homelab-01` (arm64, Raspberry Pi OS) |
| Checkout | `~/language_learning` (a clone of `main`; no local edits) |
| Data folder | `~/language_learning-data/` (holds `german.db`; mounted at `/data` in the container) |
| API + phone app | `127.0.0.1:8010` on the Pi only |
| Files | `Dockerfile`, `compose.yaml`, `.dockerignore`, `requirements-api.txt` at the repo root |

The image holds only the engine (`german_pipeline/`) and the phone app (`phone_app/`), with pinned dependencies from `requirements-api.txt`. No secrets and no database go into the image: `.dockerignore` is an allow-list.

## First-time setup

On the Pi (Docker and the Compose plugin already installed, user in the `docker` group):

```bash
git clone https://github.com/sousajimothy/language_learning.git ~/language_learning
mkdir -p ~/language_learning-data && chmod 700 ~/language_learning-data
```

Create the data folder yourself before the first start: if it is missing, Docker creates it owned by root and the API cannot write to it.

Put the database in the data folder as `german.db`. Copy it with SQLite's online backup rather than a plain file copy if anything may be writing to it, e.g. on the PC:

```bash
python -c "import sqlite3; s=sqlite3.connect('file:output/german.db?mode=ro', uri=True); d=sqlite3.connect('german_copy.db'); s.backup(d)"
scp german_copy.db pi5a:language_learning-data/german.db
```

Then build and start:

```bash
cd ~/language_learning
GIT_COMMIT=$(git rev-parse --short HEAD) docker compose up -d --build
```

The first build takes about a minute on a Pi 5. The API refuses to start if `german.db` is missing; it never creates an empty one.

### Settings

All settings have defaults, so no `.env` is needed for the API. To change one, set it in the environment or in a `.env` file next to `compose.yaml` on the Pi (never committed, never printed):

| Variable | Default | Meaning |
|---|---|---|
| `LL_DATA_DIR` | `../language_learning-data` | Folder holding `german.db` (next to the checkout, so `git clean` never touches it) |
| `LL_API_PORT` | `8010` | Localhost port of the API |
| `LL_UID` / `LL_GID` | `1000` | Owner of the data folder (`id -u` / `id -g`) |
| `LL_TZ` | `Africa/Johannesburg` | The learner's time zone ("today" in the daily plan and due dates) |
| `GIT_COMMIT` | `unknown` | Commit shown by `/health` |

## Day to day

```bash
cd ~/language_learning
docker compose ps                 # state and health ("healthy")
docker compose logs -f api        # logs (Ctrl+C to stop following)
docker compose logs --since 1h api
docker compose stop               # stop (the container stays, restarts on `start`)
docker compose start
docker compose down               # remove the container; the DB stays in the data folder
GIT_COMMIT=$(git rev-parse --short HEAD) docker compose up -d --build   # rebuild after a pull
```

Checks on the Pi:

```bash
curl -s 127.0.0.1:8010/health                       # {"status":"ok","db":"/data/german.db","schema_version":2,"commit":"..."}
curl -s -o /dev/null -w '%{http_code}\n' 127.0.0.1:8010/app/   # 200
```

To use the app from the PC without publishing it, open an SSH tunnel and browse to http://localhost:8010/:

```bash
ssh -N -L 8010:127.0.0.1:8010 pi5a
```

## How it behaves

- **Network:** the port is published on `127.0.0.1` only; nothing listens on the LAN or the Tailscale interface. The phone reaches it through `tailscale serve` (HTTPS, tailnet only, issue #71). Never use Funnel.
- **Restarts:** `restart: unless-stopped`, and Docker starts on boot, so the stack comes back after a Pi reboot unless it was stopped by hand.
- **Health:** the image has a health check on `/health`. `/health` returns 503 when the DB is missing or unreadable, so `docker compose ps` shows `unhealthy`.
- **Data:** the DB lives only in the data folder. Rebuilding or recreating the container keeps every answer.
- **Hardening:** the container runs as the Pi user (not root), with a read-only root filesystem, no Linux capabilities and `no-new-privileges`. Logs are capped at 3 × 10 MB.
- **Time zone:** the container uses `LL_TZ` so the day rolls over at local midnight, as it did on the PC.
