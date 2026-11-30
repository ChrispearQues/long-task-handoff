# Changelog

## [0.2.0] - 2026-11-30

### Fixed
- **True atomic claim.** Every state mutation now runs inside an `fcntl.flock`
  (exclusive for read-modify-write, shared for reads). Previously `load()` /
  `save()` had no lock, so two overlapping worker ticks could read the same
  `pending` snapshot and both return the same job.
- `reap` now uses each job's own `max_min` (+2 min grace) instead of one fixed
  45-minute ceiling, so a short job that hangs is reclaimed promptly.

### Added
- **Automatic retry.** `submit --max-retries N` (default `1`). `fail` requeues
  the job while `attempts <= max_retries`, then marks it `failed`.
- **Artifact check.** `complete --file X` refuses to mark the job done if `X`
  does not exist (`--allow-missing` to override), so a phantom file is never
  announced.
- **Delivery accounting.** `delivered <id>` records that the channel-facing
  session actually sent the attachment; `list`/`show` display it (`✓送`).
- **`install.sh`** copies the scripts (with backup) and generates a ready
  `worker-cron.json`, closing the "register the cron by hand" gap.
- `video_job.py` / `video_job_watch.py`: `--owner` support (multi-bot
  announce routing) synced forward from production.

### Docs
- `SKILL.md` facts aligned with the README (five production-verified facts).
- README: retry, delivery verification, installer, and this changelog.
- CI: adds `video_job` and `task_stage` smoke tests, a 20-way flock
  concurrency assertion, and `ruff`.
