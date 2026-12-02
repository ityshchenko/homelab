# Maintenance — shut the cluster down and bring it back

How to power the whole homelab off for hardware work, a power outage, or OS updates,
and how to restart a single node. The order matters for three things:

- **Argo CD self-heal** reverts any `kubectl scale` on an auto-synced app within
  minutes. Pause the Argo application controller first.
- **Authentik Postgres** is a hand-rolled primary (rpi5) / standby (nuc-01) pair. Stop
  writes before stopping the database, and start the primary before the standby. See
  [platform/authentik/postgres/FAILOVER.md](../platform/authentik/postgres/FAILOVER.md).
- **The datastore is SQLite** (`state.db` on nuc-01), not etcd. There is no
  `k3s etcd-snapshot`. Stop k3s cleanly on nuc-01 so the file is not mid-write.

Commands assume `--context homelab-cluster` and the `home-apps`, `authentik` and
`argocd` namespaces.

## Before you start

```bash
kubectl --context homelab-cluster get nodes                        # both Ready
kubectl --context homelab-cluster get pods -A | grep -v -E 'Running|Completed'
kubectl --context homelab-cluster -n argocd get applications      # all Synced/Healthy
```

Check that Authentik replication is streaming (standby in sync):

```bash
kubectl --context homelab-cluster -n authentik exec authentik-pg-rpi5-0 -- \
  gosu postgres psql -Atc "select client_addr, state, replay_lag from pg_stat_replication;"
```

Do not start the shutdown during the nightly backup window: `restic-backup` runs at
02:30 on nuc-01 and `restic-backup-rpi5` at 02:45 on rpi5.

Tell the household first. Home Assistant, Jellyfin, qBittorrent, Samba, Zigbee2MQTT,
MQTT and Authentik login (every SSO service) will all be down.

## Full shutdown

Run the steps in order. Steps 1–3 are done from your workstation.

### 1. Pause Argo self-heal

Scale the application controller to zero. Nothing is reconciled while it is down. The
Argo UI and `argocd` CLI still work. The `root` app is already manual.

```bash
kubectl --context homelab-cluster -n argocd scale statefulset argocd-application-controller --replicas=0
```

### 2. Quiesce the workloads

Stop the apps first, then Postgres. Stop the standby before the primary.

```bash
kubectl --context homelab-cluster -n authentik scale deployment --all --replicas=0
kubectl --context homelab-cluster -n home-apps scale deployment --all --replicas=0
kubectl --context homelab-cluster -n authentik scale statefulset authentik-pg-nuc --replicas=0
kubectl --context homelab-cluster -n authentik scale statefulset authentik-pg-rpi5 --replicas=0
```

Wait for the pods to terminate:

```bash
kubectl --context homelab-cluster -n authentik get pods
kubectl --context homelab-cluster -n home-apps get pods
```

### 3. Take a backup while the volumes are quiet

Both backup CronJobs run as one-off Jobs. Each needs its node to be up, so run this
before the nodes go down.

```bash
kubectl --context homelab-cluster -n home-apps create job manual-restic-pre-maint --from=cronjob/restic-backup
kubectl --context homelab-cluster -n home-apps create job manual-restic-rpi5-pre-maint --from=cronjob/restic-backup-rpi5
kubectl --context homelab-cluster -n home-apps wait --for=condition=complete job/manual-restic-pre-maint --timeout=600s
kubectl --context homelab-cluster -n home-apps wait --for=condition=complete job/manual-restic-rpi5-pre-maint --timeout=600s
```

Delete the Jobs afterwards if you do not want them in the list.

### 4. Power off rpi5, then nuc-01

rpi5 goes first because the control plane needs its agent gone before the server. Its
sudo is passwordless.

```bash
ssh rpi5 'sudo systemctl stop k3s-agent && sudo poweroff'
```

nuc-01 is the control plane. Stopping k3s flushes SQLite cleanly. Its sudo prompts for a
password, so run this on the NUC or in an interactive ssh session. Space out ssh
connections, because both hosts rate-limit rapid logins.

```bash
ssh tihon@192.168.88.7
sudo systemctl stop k3s
sudo poweroff
```

## Full power-on

### 1. Power on nuc-01, then rpi5

k3s starts on boot. Wait until the API answers and the node is Ready:

```bash
kubectl --context homelab-cluster get nodes      # nuc-01 Ready, then rpi5 Ready
```

### 2. Start Postgres by hand: primary first

`authentik-postgres` is a manual-sync Argo app, so its StatefulSets stay at zero until
you bring them back. Start the primary (rpi5) before the standby (nuc-01).

```bash
kubectl --context homelab-cluster -n authentik scale statefulset authentik-pg-rpi5 --replicas=1
kubectl --context homelab-cluster -n authentik rollout status statefulset authentik-pg-rpi5
kubectl --context homelab-cluster -n authentik logs authentik-pg-rpi5-0 | grep pg-entrypoint
# expect: mode: primary (ALLOW_PRIMARY present)

kubectl --context homelab-cluster -n authentik scale statefulset authentik-pg-nuc --replicas=1
kubectl --context homelab-cluster -n authentik logs authentik-pg-nuc-0 | grep pg-entrypoint
# expect: mode: standby
```

Check replication again with the command from "Before you start".

### 3. Resume Argo

Scale the controller back up. Auto-synced apps then restore their replicas from git,
through self-heal.

```bash
kubectl --context homelab-cluster -n argocd scale statefulset argocd-application-controller --replicas=1
kubectl --context homelab-cluster -n argocd get applications
```

Wait until every app is Synced and Healthy.

### 4. Verify

- `kubectl --context homelab-cluster get pods -A | grep -v -E 'Running|Completed'` is empty.
- `https://auth-homelab.gooddev.space` loads and login works.
- Jellyfin, Home Assistant and Grafana load. Zigbee2MQTT shows the coordinator as online.
- Samba answers on the eno2 address: `nc -z 192.168.2.65 445`. After a reboot this can
  take a few minutes, because the pod waits up to 300s for eno2 (see
  [NETWORKING.md](NETWORKING.md)). If it still fails after that, check `ip -br addr` on the
  NUC and the samba pod's events.
- The qBittorrent UI loads through `qbittorrent-homelab.gooddev.space`. Traefik runs on
  nuc-01 with hostPort 80/443, so a response from that hostname means ingress is up.
- The Cloudflare Tunnel has connectors: `kubectl --context homelab-cluster -n cloudflared get pods`.

Longhorn is used by `homeassistant-config-lh`. Check that its volume is back to `attached`
and `healthy` (`kubectl --context homelab-cluster -n longhorn-system get volumes.longhorn.io`)
and that Home Assistant starts. Before power-off, the volume should read `detached`.

## Single-node reboot

Use these instead of the full shutdown when only one node needs a restart. Nothing else
needs pausing, because the rest of the cluster keeps the desired state.

### rpi5

```bash
ssh rpi5 'sudo reboot'
```

Down for the reboot: the Authentik **primary**, so SSO login fails until rpi5 is back.
Also Mosquitto, Zigbee2MQTT, Grafana and Alertmanager, which have hard node pins to
rpi5. The primary restarts on its own because the standby does not fence it. If rpi5 is
gone for longer than a short reboot, follow the failover steps in
[FAILOVER.md](../platform/authentik/postgres/FAILOVER.md) instead of waiting.

### nuc-01

Do the pre-maintenance backup (full shutdown, step 3) first, then:

```bash
ssh tihon@192.168.88.7
sudo systemctl stop k3s
sudo reboot
```

Down for the reboot: **everything public**, because Traefik binds hostPort 80/443 on
nuc-01. The control-plane API is also down, so `kubectl` fails until k3s is back. Also
Home Assistant, Samba, qBittorrent and Jellyfin, which need eno2 or `/mnt/storage`, plus
the Authentik standby. Once the node is back, check the same items as the verify step
above.

## Gotchas

- **Don't `kubectl scale` or `edit` while Argo is running.** Self-heal reverts the
  change within minutes. Either pause the controller (step 1) or change git.
- **Don't start an old Postgres primary after the other node was promoted.** The
  entrypoint fences a node with data and no marker. Clearing the fence is a manual
  promotion (FAILOVER.md). Never delete `ALLOW_PRIMARY` by hand to force a start.
- **Don't re-apply the Postgres Endpoints** during a shutdown or power-on. The Endpoints
  object is not in git, and it names the active primary (192.168.88.42).
- **There is no etcd snapshot.** For a point-in-time copy of the datastore, use the
  tarball in [BACKUPS.md](BACKUPS.md) (stop k3s, copy `state.db` and `/etc/rancher/k3s`).
- **Node pins are not optional.** Anything that needs eno2 or `/mnt/storage` must start
  on nuc-01, and local-path volumes stay on the node that created them.
