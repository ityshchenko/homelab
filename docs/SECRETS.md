# Secrets — SOPS + age

Secrets are committed to this repo **encrypted** with
[SOPS](https://github.com/getsops/sops) using an [age](https://github.com/FiloSottile/age)
key. Encrypted files are named `*.enc.yaml` and live next to the manifests that
consume them. Argo CD decrypts them at sync time via the KSOPS plugin.

## The age keys

Every `*.enc.yaml` is encrypted to the recipients listed in
[`.sops.yaml`](../.sops.yaml); **any one** private key can decrypt:

| Recipient | Private key lives in | Role |
| --- | --- | --- |
| `age1h308cwuv…` (software) | in-cluster `sops-age` secret (`argocd` ns) | Argo CD / KSOPS; rotatable |
| `age1se1q26vq8pf…` (Secure Enclave) | the admin Mac's Secure Enclave, Touch ID | daily driver |
| `age1yubikey1qgmecct…` (YubiKey, serial REDACTED-YUBIKEY-SERIAL, PIV slot 1) | the YubiKey, PIN once + touch | backup / recovery |
| `age1c4ku4z7d…` (rockmachine software key) | on rockmachine only, sealed to its TPM (`~/.config/sops/age/keys.txt.cred`, via `systemd-creds`; see [docs/WORKSTATION-NODE.md](WORKSTATION-NODE.md)) | decrypt on rockmachine; not in the cluster |
| `age1ywcslv58r…` (nuc-01 software key) | on nuc-01 only, sealed to its TPM (`~/.config/sops/age/keys.txt.cred`, `systemd-creds`, no PCR binding) | decrypt on nuc-01; not in the cluster |

The rockmachine and nuc-01 keys were added to `.sops.yaml` on 2026-12-04. All
`*.enc.yaml` files were re-encrypted to include them (`sops updatekeys`, which needs Touch ID
or the YubiKey). Both hosts run `sops` 3.13.3 in `/usr/local/bin` and decrypt with
`SOPS_AGE_KEY="$(sops-age-key)" sops -d FILE`, where `sops-age-key` unseals the TPM-sealed
key in `~/.local/bin`.

Only **decrypting** needs the hardware/private key. **Encrypting** (and
`sops edit`, `updatekeys`) uses just the public recipients, but needs the plugin
binaries on `PATH`.

### Workstation setup (macOS, Nix)

```bash
nix profile add nixpkgs#age-plugin-se nixpkgs#age-plugin-yubikey
age-plugin-se keygen --access-control=any-biometry -o ~/.config/sops/age/se-key.txt
age-plugin-yubikey --generate --pin-policy once --touch-policy cached --name sops-homelab
```

Append the `AGE-PLUGIN-SE-1…` and `AGE-PLUGIN-YUBIKEY-1…` identity stubs to
`~/.config/sops/age/keys.txt` (they are handles, not secrets). Then:

```bash
export SOPS_AGE_KEY_FILE=~/.config/sops/age/keys.txt   # macOS sops does not read ~/.config by default
export LANG=en_US.UTF-8                                # see gotcha below
```

Gotchas:
- On macOS sops defaults to `~/Library/Application Support/sops/age/keys.txt`,
  so set `SOPS_AGE_KEY_FILE` as above.
- `age-plugin-yubikey` panics in `locale_config` on a region-override locale
  such as `en_US@rg=uazzzz`; setting `LANG=en_US.UTF-8` avoids it. sops spawns
  the plugin, so this must be in the shell environment.
- Nix `ykman` currently aborts (`ffi_trampoline_table_alloc_block`, libffi
  closures broken on macOS 27). It is not needed: the plugin talks to the card
  directly.

> **Software key: cluster-only.** Keep the `AGE-SECRET-KEY` only in the
> `sops-age` secret. Rotate: generate a new age key, add it as a recipient in
> `.sops.yaml`, run `sops updatekeys -y` on each `*.enc.yaml` (decrypt with Touch
> ID), replace `sops-age`, then remove the old recipient and re-run `updatekeys`.
> The Secure Enclave key is machine-bound; if the Mac is lost, recover with the
> YubiKey (note its PIN/PUK in the password manager).

## `.sops.yaml` rules

Only `*.enc.yaml` files are encrypted, and only the Secret payload fields
(`data` / `stringData`) — metadata (`name`, `namespace`, `kind`) stays in
plaintext so diffs and `kustomize build` stay meaningful.

## Create or edit an encrypted secret

```bash
export SOPS_AGE_KEY_FILE=~/.config/sops/age/keys.txt

# New secret: write a normal k8s Secret manifest as <name>.enc.yaml, then:
sops --encrypt --in-place path/to/secret.enc.yaml

# Edit an existing one (opens decrypted in $EDITOR, re-encrypts on save):
sops path/to/secret.enc.yaml

# Inspect without editing:
sops --decrypt path/to/secret.enc.yaml
```

`data:` values must be base64 (standard k8s). For convenience use `stringData:`
(plaintext, k8s base64-encodes at apply) — it is also in `encrypted_regex`.

## Secrets currently tracked

| File | Secret (ns) / keys | Used by |
| --- | --- | --- |
| `infrastructure/cert-manager/secret.enc.yaml` | `cloudflare-api-token-secret` (cert-manager) / `api-token` | cert-manager DNS-01 ClusterIssuer |
| `infrastructure/cloudflared/secret.enc.yaml` | `tunnel-token` (cloudflared) / `token` | Cloudflare Tunnel |
| `platform/authentik/secret.enc.yaml` | `authentik-secrets` (authentik) / `secret_key`, `postgresql_password` | Authentik server/worker + Postgres |
| `platform/authentik/grafana-oidc-secret.enc.yaml` | `grafana-oidc-secret` (authentik) / `clientId`, `clientSecret` | Grafana OIDC provider blueprint |
| `platform/authentik/jellyfin-oidc-secret.enc.yaml` | `jellyfin-oidc-secret` (authentik) / `clientId`, `clientSecret` | Jellyfin OIDC provider blueprint |
| `platform/authentik/ldap-outpost-secret.enc.yaml` | `authentik-ldap-outpost-token` (authentik) / `token` | LDAP outpost |
| `platform/monitoring/secret.enc.yaml` | `grafana-admin` (monitoring) / `admin-user`, `admin-password` | Grafana break-glass admin |
| `platform/monitoring/grafana-oidc-secret.enc.yaml` | `grafana-oidc-secret` (monitoring) / `clientId`, `clientSecret` | Grafana `generic_oauth` (same values as the authentik-ns copy) |
| `platform/monitoring/alertmanager-telegram-secret.enc.yaml` | `alertmanager-telegram-config` (monitoring) / `alertmanager.yaml` | Full Alertmanager config (Telegram receiver) |
| `apps/mosquitto/secret.enc.yaml` | `mosquitto-users` (home-apps) / `users`, `homeassistant-password`, `zigbee2mqtt-password` | Mosquitto password file; Z2M MQTT login |
| `apps/jellyfin/sso-secret.enc.yaml` | `jellyfin-sso-secret` (home-apps) / `clientId`, `clientSecret` | Jellyfin SSO plugin (same values as the authentik-ns copy) |
| `apps/_backups/secret.enc.yaml` | `restic-secret` (home-apps) / `RESTIC_PASSWORD`, `RESTIC_REPOSITORY`, `B2_ACCOUNT_ID`, `B2_ACCOUNT_KEY` | restic → B2 CronJobs |

OIDC client credentials are stored twice, once for the Authentik blueprint and
once for the consuming app, because Secrets can't be read across namespaces.
**Rotate both copies together.**

Each file is wired in through a `kind: ksops` generator listed under `generators:`
in the leaf's `kustomization.yaml`. CI treats a leaf as KSOPS-backed only if it
contains a file named exactly `secret-generator.yaml`.

Not in git (managed out-of-band, documented where used):

- `qbittorrent-basic-auth` (`home-apps`): superseded by Authentik forward-auth,
  which is live. Still present together with the `qbittorrent-auth`
  Middleware; remove both per the cleanup in [AUTH.md](AUTH.md).
- `sops-age` (`argocd`): the software age private key for KSOPS, created by hand
  at bootstrap ([BOOTSTRAP.md](BOOTSTRAP.md)).
- TLS secrets (`*-homelab-tls`) — generated by cert-manager, never committed.

## UniFi API key

The UniFi API key that used to sit in a plaintext repo-root `.env` has been
removed and the file deleted. Nothing in the cluster consumes a UniFi key today.
If something does later (exporter, integration), store it as a SOPS `*.enc.yaml`
secret. Don't reintroduce a `.env` (it is git-ignored and CI rejects tracked
`*.env` files).
