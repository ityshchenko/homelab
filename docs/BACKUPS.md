# Backups & restore

Everything is backed up **offsite to Backblaze B2** with a **30-day TTL**
(snapshots older than 30 days are forgotten and pruned on each run). The GitOps
repo itself (git remote) is the backup of all *desired* state; the jobs below
cover *runtime* state that isn't in git.

| Layer | What | Where | How |
| ----- | ---- | ----- | --- |
| Cluster state | k3s datastore (**SQLite** `state.db`) + all k8s objects | B2 | `restic-backup` CronJob |
| PV data | every PVC (HA config, authentik PG, z2m, mosquitto, grafana, prometheus) | B2 | `restic-backup` CronJob |
| App export | Home Assistant config/backups | OneDrive | native HA OneDrive backup (UI, no CronJob) |

> **Datastore note:** this cluster uses k3s's **embedded SQLite** datastore
> (single server, no `--cluster-init`), *not* etcd. So there is no
> `k3s etcd-snapshot`; the datastore is the file `state.db` under
> `/var/lib/rancher/k3s/server/db`, which the restic job backs up directly.

## 1. restic → Backblaze B2 (`restic-backup` CronJob)

`apps/_backups/restic-backup.yaml` runs daily at 02:30, pinned to `nuc-01`. It
mounts two host paths read-only and backs them up to a B2 bucket:

- `/var/lib/rancher/k3s/server/db` → the SQLite datastore (cluster state).
- `/var/lib/rancher/k3s/storage` → every local-path PVC.

Retention is a 30-day TTL: `restic forget --prune --keep-within 30d`.

Zigbee2MQTT, Mosquitto, Grafana and Alertmanager PVs now live on **nuc-01** (local-path),
so the nuc-01 job covers them. The `restic-backup-rpi5` CronJob (02:45, pinned to `rpi5`,
same B2 repo, host `rpi5`) still runs for what is left on rpi5. Check that its paths
still exist before relying on it. It only backs up; the nuc-01 job's `forget --prune` applies the 30-day
TTL to every host's snapshots.

Credentials (`restic-secret`, SOPS) — set the B2 values before first run
(see [REQUIREMENTS.md](REQUIREMENTS.md)):
`RESTIC_PASSWORD`, `RESTIC_REPOSITORY=b2:<bucket>:homelab`, `B2_ACCOUNT_ID`,
`B2_ACCOUNT_KEY`. The values live in the SOPS-encrypted `secret.enc.yaml`, which is
encrypted to three age recipients (software key in-cluster, Secure Enclave on the
Mac, YubiKey); any one of them can decrypt it. Losing `RESTIC_PASSWORD` makes the B2
repo unrecoverable, so keep at least two of the three recipient keys safe.

### Inspect / restore
Run restic from a throwaway pod with the same secret, or locally with the B2
env + restic installed:
```bash
export RESTIC_REPOSITORY=b2:<bucket>:homelab RESTIC_PASSWORD=... \
       B2_ACCOUNT_ID=... B2_ACCOUNT_KEY=...
restic snapshots
# Restore a single app's PVC:
restic restore latest --target /restore --include '*homeassistant-config*'
# Then stop the app, copy files into its PVC dir on the host, restart.
```

### Troubleshooting: Job pods stuck on an old image

A CronJob's image change does not reach Jobs it already created. The Job's pod
template is fixed when the Job is created, so a Job made before a fix keeps
retrying the old image. On 2026-11-29 the `restic/restic:0.18.2` tag was replaced
by `0.19.1`, and a scheduled Job kept failing with `ImagePullBackOff` for about
12 hours. Fix it by deleting the stale Job, then triggering a run instead of
waiting for the schedule:

```bash
kubectl --context homelab-cluster -n home-apps delete job <stale-job>
kubectl --context homelab-cluster -n home-apps create job manual-restic-nuc-N --from=cronjob/restic-backup
kubectl --context homelab-cluster -n home-apps wait --for=condition=complete job/manual-restic-nuc-N --timeout=600s
```

## 2. k3s host config + datastore — snapshot & restore

The restic job captures `state.db` live, which is adequate for this single-node
SQLite setup. For a clean, point-in-time datastore snapshot (e.g. before a risky
change), stop k3s briefly so SQLite isn't mid-write:

```bash
# On nuc-01 — snapshot the datastore + host config:
sudo systemctl stop k3s
sudo tar czf /mnt/storage/backups/k3s-state-$(date +%F).tar.gz \
  /var/lib/rancher/k3s/server/db \
  /var/lib/rancher/k3s/server/token \
  /etc/rancher/k3s
sudo systemctl start k3s
```
The restic job also backs this directory up to B2 on its next run.

### Full restore onto a fresh host
```bash
# 1. Reinstall k3s (same version) but don't let it start a fresh DB yet:
curl -sfL https://get.k3s.io | INSTALL_K3S_VERSION=v1.36.5+k3s1 \
  INSTALL_K3S_SKIP_START=true sh -s - server --write-kubeconfig-mode 0644
# 2. Restore the datastore + token + config from the tarball (or from restic):
sudo tar xzf k3s-state-YYYY-MM-DD.tar.gz -C /
# 3. Restore PV data from restic into /var/lib/rancher/k3s/storage.
# 4. Start k3s; it comes up with the previous cluster state:
sudo systemctl start k3s
kubectl get nodes,pods -A
```

> After a bare-metal rebuild you can alternatively skip the datastore restore and
> let **Argo CD re-create everything from git** (the reproducible path — see
> [BOOTSTRAP.md](BOOTSTRAP.md)); restore PV data from restic for stateful apps.

## 3. Home Assistant → OneDrive

Offsite HA backups use Home Assistant's **native** OneDrive backup integration,
configured in the HA UI (Settings → Devices & Services → OneDrive, then
Settings → System → Backups). There is no repo manifest and no rclone CronJob. The
former `backup-onedrive.yaml` CronJob was removed in commit `61f1b2e`.

## What is NOT backed up

- `/mnt/storage/downloads` (media/torrents) — large and reproducible; excluded
  on purpose.
- Home Assistant's OneDrive credentials — held by the native HA integration, not
  in git or the cluster.

## Known gaps

- **Vaultwarden attachments, Sends and icon cache** are on an `emptyDir` in
  `apps/vaultwarden/app.yaml`. A reschedule to another node (for example rpi5 down,
  pod moves to nuc-01) drops them. The vault itself (accounts, ciphers, folders)
  is in the `vaultwarden` database on the Authentik Postgres primary, which is
  covered by the nuc-01 restic job (the PVC is local-path on nuc-01). The fix is a
  storage backend that follows the pod, which doesn't exist yet. Until then, don't
  rely on file attachments in the vault.

## Restore drill

Test restore end-to-end at least once: pick a non-critical PVC, restore it to
`/restore`, diff against live, confirm the files match. Record the date you last
verified here: **(not yet verified)**.
