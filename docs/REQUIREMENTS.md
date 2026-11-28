# Requirements — secrets & credentials to provide

Everything here is stored encrypted in git (SOPS + age) **except** the age
private key itself and a few out-of-band items. Keep a copy of each **master /
recovery** item in **KeePassXC** — the ones marked 🔑 are unrecoverable if lost.

## 🔑 Master keys (store in KeePassXC, back up offline)

| Item | Where it lives | Why it matters |
| ---- | -------------- | -------------- |
| **age private key** | `~/.config/sops/age/keys.txt` (full file contents) + in-cluster as `argocd/sops-age` secret | Decrypts **every** `*.enc.yaml`. Lose it → all committed secrets are unrecoverable. Public recipient `age1h308cwuv…` is in `.sops.yaml`. |
| **restic repo password** | `RESTIC_PASSWORD` in `apps/_backups/secret.enc.yaml` | Decrypts the Backblaze B2 backup repo. Lose it → backups are unrecoverable. |

To read a generated value for storing in KeePassXC:
```bash
export SOPS_AGE_KEY_FILE=~/.config/sops/age/keys.txt
sops -d apps/_backups/secret.enc.yaml        # RESTIC_PASSWORD
```

## Values YOU must set (placeholders in git — replace, then re-encrypt)

These have `CHANGE_ME…` placeholders committed; set the real values and
re-encrypt. Steps to edit any secret:
```bash
export SOPS_AGE_KEY_FILE=~/.config/sops/age/keys.txt
sops <path>            # opens decrypted in $EDITOR, re-encrypts on save
```

| Secret file | Keys to set | How to obtain |
| ----------- | ----------- | ------------- |
| `apps/_backups/secret.enc.yaml` | `RESTIC_REPOSITORY` (`b2:<bucket>:homelab`), `B2_ACCOUNT_ID`, `B2_ACCOUNT_KEY` | Backblaze B2: create a **private bucket** (e.g. `homelab-restic`) and an **application key** scoped to it. Account ID = the key's `keyID`. |

## Secrets already generated (no action unless you want to rotate)

Strong random values were generated this session and committed encrypted. Store
them in KeePassXC for reference/recovery; no change needed to deploy.

| Secret file | Keys | Used by |
| ----------- | ---- | ------- |
| `infrastructure/cert-manager/secret.enc.yaml` | `api-token` | cert-manager Cloudflare DNS-01. **This is your real Cloudflare API token, pulled from the live cluster.** |
| `infrastructure/cloudflared/secret.enc.yaml` | `token` | Cloudflare Tunnel. Real tunnel token from the live cluster. |
| `platform/authentik/secret.enc.yaml` | `secret_key`, `postgresql_password` | Authentik + its PostgreSQL |
| `platform/monitoring/secret.enc.yaml` | `admin-user`, `admin-password` | Grafana admin login |
| `apps/mosquitto/secret.enc.yaml` | `homeassistant-password`, `zigbee2mqtt-password` (+ `users`) | MQTT auth (consumed by mosquitto, z2m, and set in HA's MQTT integration) |

> The two Cloudflare secrets came from the *existing* cluster, so they are your
> current live tokens. If you'd prefer fresh ones, rotate in the Cloudflare
> dashboard and `sops` the files to update.

## Out-of-band (NOT in git — create directly in the cluster)

| Secret | Namespace | How | Notes |
| ------ | --------- | --- | ----- |
| `argocd/sops-age` | `argocd` | `kubectl -n argocd create secret generic sops-age --from-file=keys.txt=$HOME/.config/sops/age/keys.txt` | So Argo/KSOPS can decrypt. Created once at bootstrap. |
| `rclone-onedrive-config` | `home-apps` | from a local `rclone.conf` (see `apps/home-assistant/backup-onedrive.yaml` header) | OneDrive OAuth. Optional. Could be migrated to SOPS later. |

## Manual, in-app (not k8s secrets)

- **Authentik admin + passkey** — set the `akadmin` password and enroll a passkey
  in the Authentik UI after first deploy (see [AUTH.md](AUTH.md)).
- **App logins** — Home Assistant, Jellyfin, qBittorrent each keep their own
  user accounts; set those in-app.

## Already handled by you

- **UniFi API key** — was plaintext in `.env`; you removed it. No in-cluster
  consumer exists. If you add one later, store the new key as a SOPS secret
  (never a plaintext `.env`).
