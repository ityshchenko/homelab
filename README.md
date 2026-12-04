# Homelab

GitOps-managed [k3s](https://k3s.io) homelab on three nodes: an Intel NUC
(`nuc-01`, `192.168.88.7`, control-plane), a Raspberry Pi 5 worker (`rpi5`,
`192.168.88.42`), and an intermittent Ubuntu desktop worker (`rockmachine`,
RTX 3060 Ti, tainted, batch only; see [docs/WORKSTATION-NODE.md](docs/WORKSTATION-NODE.md)).
Smart-home + media services, exposed to the internet
through a Cloudflare Tunnel as `*-homelab.example.com`.

The repository is the source of truth. **[Argo CD](https://argo-cd.readthedocs.io)**
reconciles the cluster to match `main`; secrets are committed encrypted with
**[SOPS](https://github.com/getsops/sops) + [age](https://github.com/FiloSottile/age)**.

## Hardware

| Node     | Host              | Arch   | Role                | Notes                                             |
| -------- | ----------------- | ------ | ------------------- | ------------------------------------------------- |
| `nuc-01` | NUC7i5BNH         | amd64  | control-plane       | 32 GB RAM, NVMe 1 TB (`/`), SATA 2 TB (`/mnt/storage`) |
| `rpi5`   | Raspberry Pi 5    | arm64  | worker              | 8 GB RAM, 256 GB NVMe, `192.168.88.42`, no `eno2`. Joined 2026-11-29; placement in [docs/RPI-NODE.md](docs/RPI-NODE.md). |
| `rockmachine` | Ryzen 7 3700X desktop | amd64 | intermittent worker (tainted) | 62 GB RAM, RTX 3060 Ti (`nvidia.com/gpu`), 10GbE, `192.168.88.137`. Often off; batch only. Joined 2026-12-04; see [docs/WORKSTATION-NODE.md](docs/WORKSTATION-NODE.md). |

Two NICs on the NUC: `eno1` (1 GbE, core `192.168.88.0/24`: k8s, management,
Cloudflare tunnel) and `eno2` (2.5 GbE, VLAN 2 `192.168.2.0/24`, `192.168.2.65`:
SMB, LAN Jellyfin via Traefik, qBittorrent P2P). There's no macvlan; services use the
host addresses. See [docs/NETWORKING.md](docs/NETWORKING.md).

## Repository layout

```
bootstrap/        # one-time cluster bootstrap (Argo CD + KSOPS, root app-of-apps)
infrastructure/   # cluster-wide services, reconciled first (sync-waves)
  cert-manager/     ClusterIssuer (controller installed via Helm at bootstrap)
  traefik/          Traefik Helm values (installed with Helm in ns `traefik`, not by Argo;
                    nuc-01, hostPort 80/443 on both NICs)
  cloudflared/      Cloudflare Tunnel deployment
platform/         # shared platform services
  authentik/        Authentik IdP: blueprints, forward-auth middleware, LDAP outpost
    postgres/         Authentik Postgres primary (nuc-01) + streaming standby (rpi5)
  monitoring/       extra manifests/secrets for kube-prometheus-stack (Grafana, Alertmanager→Telegram)
apps/             # user workloads in the home-apps namespace
  home-assistant/   Home Assistant + OneDrive backup CronJob
  mosquitto/        MQTT broker (nuc-01)
  zigbee2mqtt/      Zigbee bridge (nuc-01, SLZB-06MU coordinator over TCP)
  qbittorrent/      Torrent client (hostNetwork, P2P bound to eno2, port 6881)
  jellyfin/         Media server (QuickSync; LAN via Traefik on eno2)
  samba/            SMB shares for /mnt/storage (hostNetwork, eno2, Authentik-managed users)
  dashboard/        Landing page at homelab.example.com
  _backups/         restic → Backblaze B2 CronJobs (one per node)
docs/             # architecture + runbooks
```

Each leaf directory is a self-contained Kustomize base wrapped by an Argo CD
`Application` in `bootstrap/apps/`. Leaves without secrets build standalone with
`kustomize build <dir>`; leaves with a KSOPS generator also need
`--enable-alpha-plugins --enable-exec` and a decrypting age key.

Loki and smartctl-exporter have no leaf directory. They are
Helm charts whose values live inline in their `bootstrap/apps/platform-*.yaml`.
So do the Helm values for `authentik` and `monitoring`, which also have a leaf
directory for extra manifests and secrets.

## Public services

| Host                                  | Service        | Auth                      |
| ------------------------------------- | -------------- | ------------------------- |
| `homeassistant-homelab.example.com` | Home Assistant | HA native login           |
| `jellyfin-homelab.example.com`      | Jellyfin       | Authentik OIDC SSO + Quick Connect (TV) |
| `qbittorrent-homelab.example.com`   | qBittorrent    | Authentik forward-auth¹   |
| `z2m-homelab.example.com`           | Zigbee2MQTT    | Authentik forward-auth¹   |
| `auth-homelab.example.com`          | Authentik      | (the IdP itself)          |
| `grafana-homelab.example.com`       | Grafana        | Authentik OIDC SSO        |
| `homelab.example.com`               | Dashboard (links to all of the above) | Authentik forward-auth¹ |

¹ Authentik SSO — see [docs/AUTH.md](docs/AUTH.md).

The dashboard's service list is hand-maintained in `apps/dashboard/index.html`
(the `SERVICES` array). When you add a public service, add an entry there too.

## Getting started

- **Rebuild the cluster from scratch:** [docs/BOOTSTRAP.md](docs/BOOTSTRAP.md)
- **How sync works / add an app:** [docs/ARGOCD.md](docs/ARGOCD.md)
- **Secrets you must provide:** [docs/REQUIREMENTS.md](docs/REQUIREMENTS.md)
- **Work with secrets (SOPS):** [docs/SECRETS.md](docs/SECRETS.md)
- **Backups & restore:** [docs/BACKUPS.md](docs/BACKUPS.md)
- **Maintenance (full shutdown, power-on, single-node reboot):** [docs/MAINTENANCE.md](docs/MAINTENANCE.md)
- **Authentication / SSO:** [docs/AUTH.md](docs/AUTH.md)
- **Raspberry Pi worker (placement, rebuild/re-join):** [docs/RPI-NODE.md](docs/RPI-NODE.md)
- **Logging (Loki):** [docs/LOGGING.md](docs/LOGGING.md)
- **Networking (eno1/eno2):** [docs/NETWORKING.md](docs/NETWORKING.md)
- **Smart-home stack:** [docs/HOMEASSISTANT.md](docs/HOMEASSISTANT.md)
- **UPS (BLUETTI via NUT) and alerts:** [docs/NUT.md](docs/NUT.md)

## Conventions

- Namespaces are created by each Argo CD `Application` (`CreateNamespace=true`),
  not by in-tree `Namespace` manifests, except where a manifest set ships its own.
- Secrets live beside the manifests that use them as `secret.enc.yaml`
  (SOPS-encrypted). Never commit a plaintext secret — see [docs/SECRETS.md](docs/SECRETS.md).
- Sync order is controlled with `argocd.argoproj.io/sync-wave` annotations:
  cert-manager → cloudflared → authentik (+ postgres) →
  monitoring/loki → smartctl-exporter → apps. See [docs/ARGOCD.md](docs/ARGOCD.md).
- The `root` app is synced **manually**. After changing anything in `bootstrap/apps/`
  (adding apps, Helm values), sync `root`. Child apps auto-sync.
- Workloads that need `eno2`, `/mnt/storage`, QuickSync or amd64 are pinned to
  `nuc-01`, so these keep running when rpi5 is down. rpi5 runs small apps and the
  Postgres standby. local-path volumes are node-bound, so moving one needs a data copy.
