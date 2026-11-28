# Raspberry Pi 5 — teardown + worker-join runbook

**Status: NOT executed. This is a planned procedure.** The rpi-5
(`tihon@192.168.2.43`, hostname `RPI5`, arm64, 8 GB, 256 GB NVMe) currently runs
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

## ⚠️ Blocker: network path (measured)

From the rpi, **the NUC API is NOT reachable**:

- `192.168.88.7:6443` (NUC eno1 / management VLAN) — unreachable; rpi is on
  `192.168.2.0/24` and there is no inter-VLAN route to `192.168.88.0/24`.
- `192.168.2.65` (NUC eno2) — does not even respond to ping. The NUC's eno2 is
  dedicated to macvlan/pod traffic; the host is not reachable there from other
  hosts.

A k3s agent must reach the server's API on `:6443`. **Resolve this first**, by
one of:

1. **UniFi inter-VLAN firewall rule** allowing `192.168.2.43` → `192.168.88.7`
   tcp/6443 (and the return path). Simplest if you keep the rpi on the 2.x VLAN.
   Then the agent joins against `https://192.168.88.7:6443`.
2. **Move the rpi onto the management VLAN** (`192.168.88.0/24`) so it shares a
   subnet with the NUC's eno1. Cleanest for control-plane traffic; the 2.5 GbE
   workload VLAN stays NUC-only.
3. **Tailscale** between rpi and NUC (the old repo already used this pattern —
   `ansible/roles/k3s_agent` joined over `tailscale0` with
   `--flannel-iface tailscale0`). Works regardless of VLANs but adds the tailnet
   as a dependency for pod traffic.

Pick one and verify before proceeding:
```bash
ssh tihon@192.168.2.43 'nc -vz 192.168.88.7 6443'   # must succeed
```

## Step 1 — Salvage anything worth keeping

The old repo is already public at `github.com/ityshchenko/homelab` (branch
`master`), so its manifests/terraform/ansible are safe. Only grab live state not
in git:
```bash
ssh tihon@192.168.2.43 'sudo k3s kubectl get secrets -A -o yaml' > /tmp/rpi-old-secrets.yaml
# Review for anything you still need (vaultwarden data, etc.), then delete the file.
```

## Step 2 — Teardown the old cluster

```bash
ssh tihon@192.168.2.43
sudo /usr/local/bin/k3s-uninstall.sh    # server uninstall script
# This stops k3s, removes containerd, CNI, /var/lib/rancher/k3s, the dead worker
# registrations, and the crash-looping democratic-csi. Reboot to be clean:
sudo reboot
```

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
    --node-label node-role.homelab/worker=true \
    --node-label kubernetes.io/arch=arm64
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

Multus/macvlan note: the `macvlan-eno2*` NADs reference `eno2`, which only exists
on the NUC. Pods using those attachments (qbittorrent, jellyfin) must stay on
`nuc-01` — another reason to pin them. The rpi has no `eno2`.
