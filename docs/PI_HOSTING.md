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

## Updating the Pi (one command from the PC)

After a PR is merged into `main`, run this on the PC, in PowerShell, from the repo folder:

```powershell
micromamba run -n language_learning_env python scripts/deploy_pi.py
```

It connects to `pi5a` over SSH and:

1. checks that the Pi's checkout is on `main` with no local changes;
2. fetches `origin/main` and continues only if it is a fast-forward;
3. takes a DB snapshot (`db_backup.py backup`) and tags the running image as `german-practice-api:rollback`;
4. pulls with `--ff-only` and builds while the old container keeps serving;
5. recreates the stack;
6. smoke-checks on the Pi that `/health` reports the new commit, the container is `healthy`, and `/app/` and `/queue` answer 200.

It ends with `Live on pi5a: <commit> <subject>` and exit code 0, and appends a line to `~/language_learning-deploy.log` on the Pi. It prints commit ids, step results and file names only, never `.env` values or DB contents.

| Exit | Meaning | What changed on the Pi |
|---|---|---|
| 0 | Deployed (or already up to date) and checked | The new commit is live |
| 2 | Refused: local changes on the Pi, not on `main`, not a fast-forward, or the snapshot failed | Nothing |
| 3 | Build failed | Checkout reset to the previous commit; the old container keeps running |
| 4 | Smoke check failed | The new container is running; the output prints the rollback command |
| 5 | Pi not reachable over SSH | Nothing |

Rolling back after exit 4 (the command is printed with the right commit):

```bash
ssh pi5a "cd ~/language_learning && git reset -q --hard <previous> && docker tag german-practice-api:rollback german-practice-api:latest && GIT_COMMIT=<previous> docker compose up -d --no-build"
```

If the new version changed the database schema, also restore the pre-deploy snapshot that the output names (see Restore below).

Options: `--rebuild` rebuilds and recreates even when the Pi is already up to date; `--no-backup` skips the snapshot; `--host`, `--repo`, `--port` for another Pi; `--health-wait` (default 90 s). Local changes on the Pi are never overwritten: inspect them there (`git -C ~/language_learning status`) and remove them deliberately.

The second Pi's checkout (backup pull code) is not touched; update it by hand after a change to `german_pipeline/backup.py` (see Backups).

## Day to day

```bash
cd ~/language_learning
docker compose ps                 # state and health ("healthy")
docker compose logs -f api        # logs (Ctrl+C to stop following)
docker compose logs --since 1h api
docker compose stop               # stop (the container stays, restarts on `start`)
docker compose start
docker compose down               # remove the container; the DB stays in the data folder
GIT_COMMIT=$(git rev-parse --short HEAD) docker compose up -d --build   # rebuild by hand (normally: deploy_pi.py from the PC)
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

## Backups (nightly, with a second copy)

`scripts/db_backup.py` (code in `german_pipeline/backup.py`, standard library only) runs with the Pi's own `python3`, outside Docker. It prints file names, sizes and results only, never vocab or answers.

| What | Where |
|---|---|
| Snapshots on the primary | `pi5-homelab-01:~/language_learning-backups/` (0700, files 0600) |
| Second copy | `pi5-homelab-02:~/language_learning-backups/` (0700, files 0600) |
| Nightly snapshot | `german-practice-backup.timer` on -01, 03:00 SAST (+ up to 5 min), catches up after downtime |
| Off-Pi copy | `german-practice-backup-pull.timer` on -02, hourly at :20 |
| Retention | 14 days on both Pis; the newest snapshot is never removed |
| Unit files | `deploy/pi/german-practice-backup*.{service,timer}` |

**How a snapshot is made:** SQLite's online backup API (never a plain file copy of the live DB), safe while the phone is sending answers; the copy only contains committed answers. It is written to a `.partial` file, checked with `PRAGMA integrity_check`, flushed to disk and renamed to `german_YYYY-MM-DD_HHMMSS.db` with a `.sha256` manifest beside it. The services run as `jae` with the rest of the system read-only; they can write only the snapshot folder.

**How the second copy works:** as with the movement-journal backups, the second Pi *pulls*; the primary holds no credential for it. The second Pi's key (`~/.ssh/german_backup_pull_ed25519` on -02) is limited in `~/.ssh/authorized_keys` on -01 to:

```
restrict,from="<-02 LAN address>",command="/usr/bin/python3 -B /home/jae/language_learning/scripts/db_backup.py channel" ssh-ed25519 … german-backup-pull@pi5-homelab-02
```

That forced command allows only three requests: describe the newest snapshot, send a snapshot by name, and record a receipt. No shell, no port forwarding. The pull checks size, SHA-256 and `integrity_check` before keeping a snapshot; a bad download is deleted and the service fails. -01's host key is pinned in `~/.config/german-backup/known_hosts` on -02, and the primary's address is in `~/.config/german-backup/pull.env` (`PRIMARY=jae@<-01 LAN address>`), outside the repo. Both LAN addresses must stay fixed; if they change, update `pull.env`, `known_hosts` and the `from=` option.

### Is it working?

On pi5-homelab-01:

```bash
python3 -B ~/language_learning/scripts/db_backup.py status   # exit 0 = fine
systemctl list-timers 'german-practice*'
journalctl -u german-practice-backup -n 5 -o cat
```

`status` shows the number of snapshots, the newest one and its age, and whether the newest one has been confirmed on the second Pi. It exits 1 and says `STALE` or `MISSING` when the last snapshot is older than 26 hours or has not reached -02. The nightly log also says whether the previous snapshot made it off the Pi. On pi5-homelab-02, a failed pull leaves the service failed (`systemctl --failed`, `journalctl -u german-practice-backup-pull -n 5 -o cat`).

Take a snapshot by hand (e.g. before an import): `sudo systemctl start german-practice-backup.service`.

### First-time setup

On pi5-homelab-01:

```bash
mkdir -p ~/language_learning-backups && chmod 700 ~/language_learning-backups
cd ~/language_learning
sudo install -m 644 deploy/pi/german-practice-backup.service deploy/pi/german-practice-backup.timer /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now german-practice-backup.timer
```

On pi5-homelab-02 (`ssh pi5b`):

```bash
git clone https://github.com/sousajimothy/language_learning.git ~/language_learning
mkdir -p ~/language_learning-backups ~/.config/german-backup
chmod 700 ~/language_learning-backups ~/.config/german-backup
ssh-keygen -t ed25519 -N '' -C german-backup-pull@pi5-homelab-02 -f ~/.ssh/german_backup_pull_ed25519
ssh-keyscan -t ed25519 <-01 LAN address> > ~/.config/german-backup/known_hosts
ssh-keygen -lf ~/.config/german-backup/known_hosts    # must match `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` on -01
echo 'PRIMARY=jae@<-01 LAN address>' > ~/.config/german-backup/pull.env
chmod 600 ~/.config/german-backup/*
```

Add the restricted line above (with the new public key) to `~/.ssh/authorized_keys` on -01, then on -02:

```bash
cd ~/language_learning
sudo install -m 644 deploy/pi/german-practice-backup-pull.service deploy/pi/german-practice-backup-pull.timer /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl start german-practice-backup-pull.service
journalctl -u german-practice-backup-pull -n 5 -o cat     # "copied …; receipt recorded"
sudo systemctl enable --now german-practice-backup-pull.timer
```

The pull code on -02 changes rarely; after a change to `german_pipeline/backup.py` run `git -C ~/language_learning pull --ff-only` there too.

## Restore

Restoring replaces the live DB, so answers given after the chosen snapshot are lost. Never copy a snapshot over a running DB.

On pi5-homelab-01:

```bash
cd ~/language_learning
python3 -B scripts/db_backup.py list                     # pick a snapshot
docker compose stop                                      # 1. stop the stack
ls ~/language_learning-data                              # only german.db (no german.db-journal / -wal)
TS=$(date +%Y%m%d-%H%M%S)
mv ~/language_learning-data/german.db ~/language_learning-data/german.db.before-restore-$TS   # 2. keep the current DB
python3 -B scripts/db_backup.py restore german_YYYY-MM-DD_HHMMSS.db ~/language_learning-data/german.db
docker compose start                                     # 3. start
curl -s 127.0.0.1:8010/health                            # 4. verify: "status":"ok"
curl -s -o /dev/null -w '%{http_code}\n' 127.0.0.1:8010/queue   # 200
```

If `german.db-journal` or `german.db-wal` is in the data folder after stopping, move it aside together with `german.db`; it belongs to the old DB. `restore` checks the snapshot's SHA-256 and `integrity_check`, writes it to a new file and refuses to overwrite an existing one. To restore from the second Pi, copy the snapshot and its `.sha256` from `pi5-homelab-02:~/language_learning-backups/` into `~/language_learning-backups/` on -01 first (e.g. `scp` via the PC), then follow the same steps. Once the restored DB is confirmed, the `before-restore` file can be deleted.

Tested once on a DB copy (2026-11-29): snapshot restored, integrity check passed, `/health` and `/queue` served from it, answer counts equal to the snapshot's.
