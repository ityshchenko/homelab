# Raspberry Pi 5 — teardown + worker-join runbook

**Status: DONE — rpi5 joined as a worker on 2026-11-29.** Workload placement is listed at the end. The rpi-5
(`tihon@192.168.88.42`, hostname `RPI5`, arm64, 8 GB, 256 GB NVMe) currently runs
an **old standalone Flux k3s cluster** that must be wiped before it can join the
NUC cluster as a worker.

## Current state (measured 2026-11-28)

- rpi-5 is a k3s **server** (control-plane `rpi5`) from an old GitOps setup
  (repo `github.com/ityshchenko/homelab`, Flux). Two dead amd64 workers
  (`k3s-worker1/2`, `NotReady` 134d) are still registered.
- It runs a full parallel stack: cert-manager, cloudflared, ingress-nginx,
  traefik, kube-prometheus-stack, vaultwarden, tailscale, netboot-xyz,
  democratic-csi, nfs-provisioner. Most app pods are `Pending` (they targeted
  the dead amd64 workers).
- **`democratic-csi-iscsi-controller` is CrashLoopBackOff with 100k+ restarts**,
  burning CPU. (Left running per decision — the teardown removes it.)

## Network path — RESOLVED (measured 2026-11-28)

The rpi was moved onto the **management VLAN** at `192.168.88.42` (option 2 of
the original plan). It now shares a subnet with the NUC's eno1 and **reaches the
NUC API on `192.168.88.7:6443`** (verified). The NUC serving cert already covers
`192.168.88.7`, so agent join and kubectl work without extra `--tls-san`.

Re-verify before proceeding (should succeed):
```bash
ssh tihon@192.168.88.42 'nc -vz 192.168.88.7 6443'
```

Note: the rpi has no `eno2`, so it cannot run workloads that use the
`macvlan-eno2*` NADs or the `/mnt/storage` hostPath (those stay pinned to
`nuc-01` — see Step 4).

## Step 1 — Salvage anything worth keeping

The old repo is already public at `github.com/ityshchenko/homelab` (branch
`master`), so its manifests/terraform/ansible are safe. Only grab live state not
in git:
```bash
ssh tihon@192.168.88.42 'sudo k3s kubectl get secrets -A -o yaml' > /tmp/rpi-old-secrets.yaml
# Review for anything you still need (vaultwarden data, etc.), then delete the file.
```

## Step 2 — Teardown the old cluster

```bash
ssh tihon@192.168.88.42
sudo /usr/local/bin/k3s-uninstall.sh    # server uninstall script
# This stops k3s, removes containerd, CNI, /var/lib/rancher/k3s, the dead worker
# registrations, and the crash-looping democratic-csi. Reboot to be clean:
sudo reboot
```

Also remove the old Tailscale install (logged out, unused, not referenced by
this repo):
```bash
sudo systemctl disable --now tailscaled
sudo apt-get purge -y tailscale tailscale-archive-keyring
sudo rm -rf /var/lib/tailscale /etc/default/tailscaled
```
Optionally delete the stale `RPI5` machine in the Tailscale admin console.

Verify afterwards: `ls /etc/rancher /var/lib/rancher` should be gone, and
`systemctl status k3s` should report not-found.

## Step 3 — Join as an agent (worker)

On the NUC, get the node token:
```bash
ssh tihon@192.168.88.7 'sudo cat /var/lib/rancher/k3s/server/node-token'
```

On the rpi (match the NUC's k3s version `v1.36.5+k3s1`; adjust `K3S_URL` to the
path chosen in the blocker section):
```bash
curl -sfL https://get.k3s.io | \
  INSTALL_K3S_VERSION=v1.36.5+k3s1 \
  K3S_URL="https://192.168.88.7:6443" \
  K3S_TOKEN="<node-token>" \
  sh -s - agent \
    --node-name rpi5 \
    --node-label node-role.homelab/worker=true
```

Confirm from your workstation:
```bash
kubectl --context homelab-cluster get nodes -o wide   # rpi5 Ready, arch arm64
```

## Step 4 — Labels, taints, scheduling

The rpi is arm64 and lower-powered; keep heavy/arch-specific work on the NUC.

- **Label** the rpi for targeting (done at join above), e.g.
  `node-role.homelab/worker=true`.
- **Pin NUC-only workloads** that need Intel QuickSync or amd64:
  - `jellyfin` (QuickSync `/dev/dri`, amd64 image) → `nodeSelector:
    kubernetes.io/hostname: nuc-01` (already implicitly required by its hostPath
    `/dev/dri`; make it explicit).
  - `restic-pv-backup` already pins `kubernetes.io/hostname: nuc-01` (local-path
    data lives there).
  - `home-assistant` uses `hostNetwork` + host integrations on the NUC → keep on
    `nuc-01`.
- **Candidates to allow on the rpi** (light, arch-agnostic): `mosquitto`,
  `zigbee2mqtt` (note: the SLZB-06MU coordinator is reached over TCP, so z2m can
  run anywhere with network access), authentik `worker`. Add a `nodeSelector` or
  affinity only when you actually want them to move.

### Pre-staged (commented, inactive until join)

To avoid surprises, add explicit `nodeSelector: { kubernetes.io/hostname: nuc-01 }`
to `jellyfin` and `home-assistant` now (single-node, so it's a no-op today but
becomes correct the moment the rpi joins). Everything else stays schedulable
anywhere by default.

## Step 5 — Verify multi-node health

```bash
kubectl --context homelab-cluster get nodes
kubectl --context homelab-cluster get pods -A -o wide          # check placement
kubectl --context homelab-cluster describe node rpi5 | grep -A5 Taints
```

The Multus DaemonSet is pinned to `nuc-01` (its init container installs amd64 CNI
plugins), so it never runs on the rpi. Merge that change before joining.

Multus/macvlan note: the `macvlan-eno2*` NADs reference `eno2`, which only exists
on the NUC. Pods using those attachments (qbittorrent, jellyfin) must stay on
`nuc-01` — another reason to pin them. The rpi has no `eno2`.

## Workloads running on rpi5 (as of 2026-11-29)

| Workload | Placement | Notes |
| --- | --- | --- |
| cloudflared | 1 of 2 replicas (hard topology spread, one per node) | stateless |
| authentik worker | preferred (soft node affinity) | stateless; set in `bootstrap/apps/platform-authentik.yaml` |
| mosquitto | hard `nodeSelector` | PVC `mosquitto-data-v2`; `hostPort: 1883` is now on `192.168.88.42` |
| zigbee2mqtt | hard `nodeSelector` | PVC `zigbee2mqtt-data-v2`; coordinator reached over TCP at `192.168.3.9:6638` (route verified from rpi5) |
| grafana | hard `nodeSelector` | PVC `grafana-data-v2` (`platform/monitoring/grafana-pvc.yaml`) |
| alertmanager | hard `nodeSelector` | fresh volume; only silences were lost |

local-path volumes are bound to the node that first used them, so a soft preference
cannot move a stateful pod; those use a hard `nodeSelector`. If the rpi is down they
stay Pending. Their data is backed up by the `restic-backup-rpi5` CronJob
(see [BACKUPS.md](BACKUPS.md)).

`bootstrap/apps/*.yaml` changes need a **manual sync of the `root` app** (it has no
automated sync policy by design).
