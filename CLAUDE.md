# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

GitOps repo for a two-node k3s homelab. **Argo CD** reconciles the cluster to `main`; secrets are committed encrypted with **SOPS + age** and decrypted by **KSOPS** in the Argo repo-server. There is no application code, so there is nothing to build or unit-test. "Testing" means rendering the manifests with Kustomize and checking the live cluster. `README.md` and `docs/*.md` are the detailed runbooks. Read the relevant doc before changing an area (auth → `docs/AUTH.md`, backups → `docs/BACKUPS.md`, etc.).

Nodes: `nuc-01` (amd64, control-plane, 192.168.88.7, two NICs `eno1`/`eno2`), `rpi5` (arm64 worker, 192.168.88.42, **no `eno2`**), and `rockmachine` (amd64 Ubuntu desktop, 192.168.88.137, RTX 3060 Ti, 10GbE; an **intermittent** worker that is often off and used for gaming, tainted `node-role.homelab/intermittent=true:NoSchedule`; see `docs/WORKSTATION-NODE.md`). The datastore is embedded **SQLite**, not etcd, so `k3s etcd-snapshot` does not exist.

## Commands

```bash
# Every build needs the same flags as Argo's repo-server, and the domain transformer
# needs a file holding the real domain (the repo has only the example.com placeholder).
export HOMELAB_DOMAIN_FILE=~/.config/homelab/domain   # one line: the real domain, not in git
KF="--enable-alpha-plugins --enable-exec --load-restrictor LoadRestrictionsNone"

# Render one leaf (leaves with no KSOPS generator)
kustomize build $KF apps/<name>

# Render a leaf that has a KSOPS generator (needs ksops on PATH + a decrypting age identity)
export SOPS_AGE_KEY_FILE=~/.config/sops/age/keys.txt LANG=en_US.UTF-8
kustomize build $KF platform/authentik

# Render the app-of-apps (what CI also checks)
kustomize build $KF bootstrap/apps

# Secrets
sops path/to/secret.enc.yaml                    # edit (decrypts via Touch ID / YubiKey)
sops --encrypt --in-place path/to/secret.enc.yaml
sops updatekeys -y path/to/secret.enc.yaml      # after changing recipients in .sops.yaml

# Live cluster: always pass the context explicitly
kubectl --context homelab-cluster -n argocd get applications
kubectl --context homelab-cluster -n argocd annotate application <app> argocd.argoproj.io/refresh=hard --overwrite
argocd app diff <app> --core                     # needs current kube context ns=argocd
```

CI (`.github/workflows/validate.yaml`) runs `kustomize build` on every leaf under `apps/ infrastructure/ platform/` and on `bootstrap/apps`. It also fails if any tracked `*.enc.yaml` lacks `ENC[`. It decides a leaf is KSOPS-backed (and skips the full build) **only if the file `secret-generator.yaml` exists in that dir**. A leaf whose only generator has a different name (e.g. `apps/jellyfin/sso-secret-generator.yaml`) gets a plain build in CI and fails there. That is why CI has been red since the jellyfin SSO commit. Either name the generator `secret-generator.yaml` or fix the detection in the workflow.

## Architecture

**App-of-apps.** `bootstrap/root-app.yaml` (applied by hand once) → `bootstrap/apps/*.yaml` (one Argo `Application` per leaf, listed in `bootstrap/apps/kustomization.yaml`) → leaf dirs `infrastructure/<x>`, `platform/<x>`, `apps/<x>`. File prefixes: `infra-`, `platform-`, `app-`. To add an app: create the leaf, copy `bootstrap/apps/app-jellyfin.yaml`, add it to the kustomization's `resources:`.

- **The live `root` app has NO automated sync**, though `bootstrap/root-app.yaml` in git declares one. Changes under `bootstrap/apps/` (new apps, Helm values in multi-source apps) need a **manual sync of `root`**. Child apps auto-sync with `prune` + `selfHeal`, so `kubectl edit/scale` on managed objects gets reverted. Change git instead.
- **Helm-via-Argo:** `monitoring` (kube-prometheus-stack), `authentik`, `loki` and `smartctl-exporter` are multi-source Applications. The Helm `valuesObject` lives **inline in `bootstrap/apps/platform-*.yaml`**. The second source (`platform/<x>`) carries the extra manifests and SOPS secrets. Edit Helm values in the bootstrap file, not in the leaf.
- **Not managed by Argo:** the Traefik Helm release (`infrastructure/traefik/traefik-values.yaml`, ns `traefik`) and the cert-manager controller. Upgrade those with `helm upgrade`. The `cert-manager` Application only syncs the ClusterIssuer and its token.
- **Argo itself:** `bootstrap/argocd` pins upstream v3.6.3 plus patches. An init-container installs ksops into the repo-server, and `argocd-cm` sets `kustomize.buildOptions: --enable-alpha-plugins --enable-exec --load-restrictor LoadRestrictionsNone`. The `argocd/sops-age` secret (software age key) is created by hand and is not in git. The `argocd/homelab-domain` secret (the real domain) is also created by hand; `tools/domain/subst.sh` swaps the `example.com` placeholder for it on every render, so hostnames in git are placeholders.
- **Sync waves** (on the Applications): cert-manager −8 → cloudflared −7 → longhorn −6 → authentik 0 → monitoring 1 → smartctl 2 → node-feature-discovery 3 → intel-device-plugins-operator 4 → intel-gpu-plugin 5 → apps/backups 10 → dcgm-exporter and nvidia-device-plugin 11. An unhealthy early wave blocks later ones. Anything an app *requests* (Jellyfin's `gpu.intel.com/i915`) must sit before the apps wave, or the waves deadlock.
- **GPU resources:** Intel iGPU on nuc-01 is `gpu.intel.com/i915`, two shares (`sharedDevNum: 2`): Jellyfin requests 1, and the Intel GPU exporter (`platform/intel-gpu-exporter`) requests 1 with CAP_PERFMON. NVIDIA GPU on rockmachine is `nvidia.com/gpu`, and the DCGM exporter does not request it.

**Secrets.** Pattern per leaf: `secret.enc.yaml` (a normal k8s Secret, only `data`/`stringData` encrypted per `.sops.yaml`) plus a `kind: ksops` generator listed under `generators:` in `kustomization.yaml`. Every file has the recipients in `.sops.yaml`: the in-cluster software key, the Mac Secure Enclave (Touch ID), a YubiKey, and rockmachine's software key (`~/.config/sops/age/keys.txt` on rockmachine only). Files get rockmachine's key only after `sops updatekeys`. Encrypting needs only the public recipients plus the `age-plugin-se`/`age-plugin-yubikey` binaries on PATH. Decrypting prompts for Touch ID or the YubiKey, so it can't run unattended. Never commit plaintext `secret.yaml`. Some leaves have several generators (e.g. `platform/authentik/*-secret-generator.yaml`).

**Ingress / auth.** Public hosts are `*-homelab.example.com`. They go through Cloudflare Tunnel (`infrastructure/cloudflared`, one replica per node) → Traefik → Ingress with `cert-manager.io/cluster-issuer: letsencrypt-prod`. Auth is Authentik in two styles:
- Traefik forward-auth middleware (`platform/authentik/forward-auth-middleware.yaml`) for qBittorrent, Z2M and the dashboard.
- Native OIDC for Grafana and Jellyfin, plus LDAP outpost.

Authentik config is declared as **blueprints** in `platform/authentik/blueprint-*.yaml`. Its Postgres is a hand-rolled primary/standby pair (`platform/authentik/postgres/`, primary on nuc-01, standby on rpi5, hostNetwork; see `FAILOVER.md` there). The nuc-01 container runs `appArmorProfile: Unconfined`, because the host's containerd AppArmor profile blocks Postgres's own process signals. When adding a public service, also add it to the `SERVICES` array in `apps/dashboard/index.html`, and add an Authentik application with `meta_launch_url` for it (in its own blueprint, or an entry in `blueprint-forward-auth.yaml` for forward-auth apps; see `docs/AUTH.md`, "App launcher"). LAN password login on Jellyfin is allowed only from `192.168.0.0/16`. That relies on Traefik seeing real client IPs (hostPort, not ServiceLB). SMB accounts come from the Authentik group `smb-users` plus a per-user app password `smb-<username>` (`platform/authentik/blueprint-smb.yaml`, `apps/samba` sidecar).

**Node placement constraints** (these break things if ignored):
- Anything that needs `eno2`/`192.168.2.65` (samba, qbittorrent: hostNetwork; Traefik: hostPort) or the `/mnt/storage` hostPath (jellyfin too) must stay on `nuc-01`. Power-outage tier: nuc-01 runs NUT, Authentik Postgres (primary), Home Assistant, Mosquitto, zigbee2mqtt, Grafana, Alertmanager and nut-exporter, all preferring or pinned to nuc-01. rpi5 runs small apps and the Postgres standby. rockmachine is opportunistic only: its taint keeps everything off by default. Batch pods opt in with the toleration `node-role.homelab/intermittent` and may use `runtimeClassName: nvidia` and `nvidia.com/gpu`. They must not use PVCs or local-path. Longhorn's manager doesn't run there (no toleration), and nothing from the power-outage tier goes there. To game: `systemctl stop k3s-agent` on rockmachine, or `kubectl cordon rockmachine`. Longhorn runs on nuc-01 only, with one replica per volume (HA config, Grafana and Alertmanager data). rpi5 has no Longhorn, so it holds no replicas. There's no Multus/macvlan (removed 2026-11-29): services bind to the host's eno2 address, and the host's `from 192.168.2.65 lookup 200` rule routes them out via VLAN 2.
- local-path PVs are bound to the node that first used them. Moving a local-path stateful pod means a new PVC plus a data copy with the app stopped (see the `*-nuc` PVCs for mosquitto and zigbee2mqtt). A soft affinity won't move them. Longhorn volumes don't have this problem, but the power-outage tier doesn't use Longhorn for its databases.
- Images must be multi-arch for anything that may land on rpi5.

**Backups.** `apps/_backups/restic-backup.yaml` has two CronJobs that push to Backblaze B2 with `--keep-within 30d`:
- `restic-backup`: pinned to nuc-01. Backs up the SQLite `state.db` and `/var/lib/rancher/k3s/storage`.
- `restic-backup-rpi5`: backs up the rpi5 local-path PVs.

Home Assistant's OneDrive offsite copy is the native HA backup integration (configured in the HA UI, no repo manifest).

## Access and environment gotchas

- `kubectl --context homelab-cluster` reaches the NUC API directly, so kubectl doesn't need ssh. The NUC, rpi5 and rockmachine all have passwordless sudo. Host shutdown: rpi5 and rockmachine run NUT `upsmon` (`tools/nut-upsmon`, 10%, dry-run until `DRY_RUN=0`); rockmachine also runs `nut-power-profile` to switch to power-saver on battery. nuc-01 runs `tools/ups-watchdog` (7%). See docs/NUT.md "Host shutdown". Secure Boot on rockmachine is still off. Enabling it needs the BIOS (the NVRAM route isn't used; see docs/WORKSTATION-NODE.md).
- Both hosts rate-limit rapid SSH connections (you get locked out for about a minute). Space out ssh calls.
- **Host setting on every node (not in git):** `/etc/sysctl.d/99-inotify.conf` sets `fs.inotify.max_user_instances = 1024` on nuc-01, rpi5 and rockmachine. The default 128 runs out (k3s, containerd and systemd use it up), and the Intel device plugin then fails with "too many open files". Check it on a new node with `sysctl fs.inotify.max_user_instances` (or `cat /proc/sys/fs/inotify/max_user_instances` if sysctl isn't on the PATH).
- The admin Mac is Nix-managed. Install tools with `nix profile add`; Homebrew installs don't persist. On macOS sops needs `SOPS_AGE_KEY_FILE` set explicitly. `LANG=en_US.UTF-8` avoids an `age-plugin-yubikey` locale panic.
- `docs/_inventory/` is a git-ignored local snapshot of the pre-GitOps cluster. Treat it as historical only.
