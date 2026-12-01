# Requirements — secrets & credentials to provide

Everything here is stored encrypted in git (SOPS + age) **except** the age
private keys themselves and a few out-of-band items. `.sops.yaml` encrypts every
`*.enc.yaml` to three age recipients — the in-cluster software key, the Secure
Enclave on the admin Mac, and the YubiKey — and any one of them can decrypt.
Keep at least two of the three recipient keys safe; the 🔑 items are unrecoverable
if all three are lost.

## 🔑 Master keys (protected by the three SOPS recipients)

| Item | Where it lives | Why it matters |
| ---- | -------------- | -------------- |
| **age recipient keys** | Software key: in-cluster as `argocd/sops-age`. Secure Enclave: admin Mac (Touch ID). YubiKey: serial REDACTED-YUBIKEY-SERIAL. Local file: `~/.config/sops/age/keys.txt`. | Decrypt **every** `*.enc.yaml`. Lose all three → all committed secrets are unrecoverable. Recipients are listed in `.sops.yaml`. |
| **restic repo password** | `RESTIC_PASSWORD` in `apps/_backups/secret.enc.yaml` | Decrypts the Backblaze B2 backup repo. Lose it → backups are unrecoverable. |

To read a generated value (e.g. `RESTIC_PASSWORD`):
```bash
export SOPS_AGE_KEY_FILE=~/.config/sops/age/keys.txt
sops -d apps/_backups/secret.enc.yaml        # RESTIC_PASSWORD
```

## Cluster-only values (never in git)

| Item | Where it lives | Why it matters |
| ---- | -------------- | -------------- |
| **homelab domain** | Secret `argocd/homelab-domain`, key `domain` | Git stores `example.com` as a placeholder everywhere. `tools/domain/subst.sh` replaces it with this value when Argo renders. Without the Secret every leaf build fails (by design), so no `example.com` hostnames reach the cluster. |

Create it by hand (the repo-server mounts it; see `bootstrap/argocd/repo-server-domain-patch.yaml`):
```bash
kubectl --context homelab-cluster -n argocd create secret generic homelab-domain \
  --from-literal=domain=<your-domain>
```
Local builds read the same value from a file named by `HOMELAB_DOMAIN_FILE` (see CLAUDE.md).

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
them encrypted in git (recoverable via any of the three SOPS recipients); no change
needed to deploy.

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

## Manual, in-app (not k8s secrets)

- **Authentik admin + passkey** — set the `akadmin` password and enroll a passkey
  in the Authentik UI after first deploy (see [AUTH.md](AUTH.md)).
- **App logins** — Home Assistant, Jellyfin, qBittorrent each keep their own
  user accounts; set those in-app.

## Already handled by you

- **UniFi API key** — was plaintext in `.env`; you removed it. No in-cluster
  consumer exists. If you add one later, store the new key as a SOPS secret
  (never a plaintext `.env`).
