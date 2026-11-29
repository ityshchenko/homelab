# Homelab

GitOps-managed [k3s](https://k3s.io) homelab running on a single Intel NUC
(`nuc-01`, `192.168.88.7`). Smart-home + media services, exposed to the internet
through a Cloudflare Tunnel as `*-homelab.gooddev.space`.

The repository is the source of truth. **[Argo CD](https://argo-cd.readthedocs.io)**
reconciles the cluster to match `main`; secrets are committed encrypted with
**[SOPS](https://github.com/getsops/sops) + [age](https://github.com/FiloSottile/age)**.

## Hardware

| Node     | Host              | Arch   | Role                | Notes                                             |
| -------- | ----------------- | ------ | ------------------- | ------------------------------------------------- |
| `nuc-01` | NUC7i5BNH         | amd64  | control-plane       | 32 GB RAM, NVMe 1 TB (`/`), SATA 2 TB (`/mnt/storage`) |
| `rpi5`   | Raspberry Pi 5    | arm64  | (planned) worker    | 8 GB RAM, 256 GB NVMe. See [docs/RPI-NODE.md](docs/RPI-NODE.md) — **not joined yet**. |

Two NICs on the NUC: `eno1` (1 GbE, `192.168.88.0/24`, management + Cloudflare
tunnel) and `eno2` (2.5 GbE, `192.168.2.0/24`, bandwidth-heavy workloads + host
SMB share). See [docs/NETWORKING.md](docs/NETWORKING.md).

## Repository layout

```
bootstrap/        # one-time cluster bootstrap (Argo CD + KSOPS, root app-of-apps)
infrastructure/   # cluster-wide services, reconciled first (sync-waves)
  cert-manager/     ClusterIssuer (controller installed via Helm at bootstrap)
  traefik/          Traefik Helm values (installed with Helm in ns `traefik`, not by Argo)
  multus/           Multus CNI (multi-NIC)
  macvlan/          NetworkAttachmentDefinitions for eno1/eno2
  cloudflared/      Cloudflare Tunnel deployment
platform/         # shared platform services (authentik, monitoring)
apps/             # user workloads in the home-apps namespace
  home-assistant/   Home Assistant + OneDrive backup CronJob
  mosquitto/        MQTT broker
  zigbee2mqtt/      Zigbee bridge (SLZB-06MU coordinator)
  qbittorrent/      Torrent client (eno2-routed)
  jellyfin/         Media server (eno2-routed, QuickSync)
docs/             # architecture + runbooks
```

Each leaf directory is a self-contained Kustomize base (`kustomize build <dir>`
works standalone) wrapped by an Argo CD `Application`.

## Public services

| Host                                  | Service        | Auth                      |
| ------------------------------------- | -------------- | ------------------------- |
| `homeassistant-homelab.gooddev.space` | Home Assistant | HA native login           |
| `jellyfin-homelab.gooddev.space`      | Jellyfin       | Authentik OIDC SSO + Quick Connect (TV) |
| `qbittorrent-homelab.gooddev.space`   | qBittorrent    | Authentik forward-auth¹   |
| `z2m-homelab.gooddev.space`           | Zigbee2MQTT    | Authentik forward-auth¹   |
| `auth-homelab.gooddev.space`          | Authentik      | (the IdP itself)          |
| `grafana-homelab.gooddev.space`       | Grafana        | Authentik forward-auth¹   |
| `homelab.gooddev.space`               | Dashboard (links to all of the above) | Authentik forward-auth¹ |

¹ Authentik SSO — see [docs/AUTH.md](docs/AUTH.md).

The dashboard's service list is hand-maintained in `apps/dashboard/index.html`
(the `SERVICES` array). When you add a public service, add an entry there too.

## Getting started

- **Rebuild the cluster from scratch:** [docs/BOOTSTRAP.md](docs/BOOTSTRAP.md)
- **How sync works / add an app:** [docs/ARGOCD.md](docs/ARGOCD.md)
- **Secrets you must provide:** [docs/REQUIREMENTS.md](docs/REQUIREMENTS.md)
- **Work with secrets (SOPS):** [docs/SECRETS.md](docs/SECRETS.md)
- **Backups & restore:** [docs/BACKUPS.md](docs/BACKUPS.md)
- **Authentication / SSO:** [docs/AUTH.md](docs/AUTH.md)
- **Add the Raspberry Pi worker:** [docs/RPI-NODE.md](docs/RPI-NODE.md) — planned; not joined yet
- **Smart-home stack:** [docs/HOMEASSISTANT.md](docs/HOMEASSISTANT.md)

## Conventions

- Namespaces are created by each Argo CD `Application` (`CreateNamespace=true`),
  not by in-tree `Namespace` manifests, except where a manifest set ships its own.
- Secrets live beside the manifests that use them as `secret.enc.yaml`
  (SOPS-encrypted). Never commit a plaintext secret — see [docs/SECRETS.md](docs/SECRETS.md).
- Sync order is controlled with `argocd.argoproj.io/sync-wave` annotations:
  multus → macvlan → cert-manager → cloudflared → platform (authentik, monitoring) → apps.
  See [docs/ARGOCD.md](docs/ARGOCD.md).
