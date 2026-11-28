# Backups & restore

Three layers, smallest blast radius first:

| Layer | What | Where | How |
| ----- | ---- | ----- | --- |
| Cluster state | k3s datastore (etcd/sqlite), all k8s objects | local + offsite | k3s built-in snapshots |
| PV data | every PVC (HA config, authentik PG, z2m, mosquitto, grafana, prometheus) | `/mnt/storage/backups/restic` (+ optional offsite) | `restic-pv-backup` CronJob |
| App export | Home Assistant config/backups | OneDrive | `homeassistant-onedrive-backup` CronJob |

The GitOps repo itself (git remote) is the backup of all *desired* state — the
above cover *runtime* state that isn't in git.

## 1. k3s datastore snapshots

k3s snapshots its datastore automatically. Configure on the server (host-level,
see `docs/BOOTSTRAP.md` §0 — not a workload):

```
# /etc/rancher/k3s/config.yaml
etcd-snapshot-schedule-cron: "0 */12 * * *"
etcd-snapshot-retention: 14
etcd-snapshot-dir: /mnt/storage/backups/etcd-snapshots
```

Snapshots land in `etcd-snapshot-dir`. Copy them offsite (the restic job below
includes that directory, since it lives under `/mnt/storage/backups`).

List / restore:
```bash
sudo k3s etcd-snapshot list
# Restore (DESTRUCTIVE — stops k3s, replaces datastore):
sudo systemctl stop k3s
sudo k3s server --cluster-reset \
  --cluster-reset-restore-path=/mnt/storage/backups/etcd-snapshots/<snapshot>
sudo systemctl start k3s
```

## 2. restic PV-data backup

`apps/_backups/restic-backup.yaml` runs daily at 02:30, pinned to `nuc-01`. It
mounts `/var/lib/rancher/k3s/storage` (where local-path keeps every PVC)
read-only and backs it up to a restic repo on the SATA SSD. Retention:
7 daily / 4 weekly / 6 monthly. Repo password is in the `restic-secret` SOPS
secret — **back that password up off-cluster**; without it the repo is lost.

Inspect / restore:
```bash
# From a shell with restic + the repo mounted (or exec into a throwaway pod):
export RESTIC_REPOSITORY=/mnt/storage/backups/restic
export RESTIC_PASSWORD=...        # from the restic-secret
restic snapshots
restic restore latest --target /restore --include '*homeassistant-config*'
# Then stop the app, copy files back into its PVC dir, restart.
```

### Offsite (recommended, not yet enabled)
Add a second CronJob with a cloud backend (Backblaze B2 / S3) by setting
`RESTIC_REPOSITORY=b2:bucket:path` and the B2/S3 creds as extra keys in
`restic-secret`. Keep the same `restic backup` invocation.

## 3. Home Assistant → OneDrive

`apps/home-assistant/backup-onedrive.yaml` syncs HA's `/config/backups` (or a
filtered `/config`) to OneDrive daily at 03:00 via rclone. Credentials:
`rclone-onedrive-config` secret (out-of-band; see that file's header). This is
app-level convenience on top of the restic PV backup.

## What is NOT backed up

- `/mnt/storage/downloads` (media/torrents) — large and reproducible; excluded
  on purpose. Back up manually if any of it is irreplaceable.
- Secrets that live only out-of-band (not in SOPS) — `rclone-onedrive-config`.
  Re-create from the documented steps if lost.

## Restore drill

Test restore end-to-end at least once (per the plan's verification): pick a
non-critical PVC, restore it to `/restore`, diff against live, confirm the files
match. Document the date you last verified here.
