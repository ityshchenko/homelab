# Authentication — Authentik SSO (web apps)

[Authentik](https://goauthentik.io) is the identity provider for the public web
apps. It runs in the `authentik` namespace (Helm chart via Argo CD — see
`bootstrap/apps/platform-authentik.yaml`).

Two integration patterns are used:

- **Forward-auth (Traefik middleware):** Authentik intercepts every request at
  the Traefik edge and redirects unauthenticated users to the Authentik login
  page. Used for apps with no meaningful native auth (Zigbee2MQTT) or single-user
  admin tools where SSO convenience outweighs native integration complexity
  (qBittorrent).
- **OIDC (native integration):** The app logs in against Authentik through its own
  SSO plugin/integration. Used for Jellyfin (SSO plugin, provider `authentik`) and
  Home Assistant. Jellyfin's TV apps can't do a browser redirect, so they sign in
  with **Quick Connect** (approved from an already signed-in session).
  Jellyfin no longer uses LDAP; the LDAP outpost is still deployed but unused (see
  "Cleanup" below).

Scope: **web apps only.** UniFi WiFi/VPN auth is intentionally separate —
RADIUS/802.1X cannot carry passkeys, so there is no benefit to coupling them.

## What's declarative vs. manual

**Declarative (in git, applied by Argo):**
- Authentik server + worker + bundled PostgreSQL (no Redis — removed upstream in
  2025.10).
- `authentik-secrets` (SOPS): `secret_key`, `postgresql_password`.
- `authentik-ldap-outpost-token` (SOPS): API token for the LDAP outpost pod.
- Ingress `auth-homelab.example.com` with a cert-manager TLS cert.
- Traefik `Middleware` `authentik-forward-auth` in `home-apps`.
- Traefik `forwardedHeaders.trustedIPs` on the `web` and `websecure` entrypoints
  (in `infrastructure/traefik/traefik-values.yaml`) so Cloudflare's
  `X-Forwarded-Proto: https` reaches Authentik — without this the UI makes mixed
  HTTP/HTTPS requests and shows "interceptors did not return an alternative
  response".
- LDAP outpost Deployment + ClusterIP Service in the `authentik` namespace
  (`platform/authentik/ldap-outpost.yaml`).

**Declarative via Blueprints (applied automatically on startup):**
- `platform/authentik/blueprint-forward-auth.yaml` — creates the domain-level
  ProxyProvider, application wrapper, and outpost assignment for forward-auth.
- `platform/authentik/blueprint-ldap.yaml` — creates the LDAPProvider,
  application wrapper, and LDAP outpost definition (currently unused, see Cleanup).
- `platform/authentik/blueprint-jellyfin.yaml` — confidential OIDC provider and
  application `jellyfin-oidc`, the `jellyfin-users` / `jellyfin-admins` groups, a
  `groups` scope mapping, and an access policy that only admits members of those
  groups. The client_id/secret come from SOPS secret `jellyfin-oidc-secret`.
- `platform/authentik/blueprint-homeassistant.yaml` — public OIDC provider and
  application `homeassistant`, the `homeassistant-users` / `homeassistant-admins`
  groups **including their members**, a `groups` scope mapping, and an access policy.
- `platform/authentik/blueprint-passkey-first.yaml` — gates the password stage of
  `default-authentication-flow` so users with a registered passkey are asked for
  the passkey instead of a password. Users without a passkey still get the password.
- `platform/authentik/blueprint-smb.yaml`: the `smb-users` group (members are managed
  in the UI), the `smb-sync` service account and role, and its API token (from SOPS
  secret `smb-sync-token`). See the SMB section.

**Manual (in the Authentik UI — stateful by design):**
User accounts and their temporary passwords, group membership, and WebAuthn device
enrollment/removal (done by the user at onboarding, or by an admin on reset). Per-app
access policies (optional — by default all authenticated users can reach all apps).

## First-time setup

1. **Initial admin.** Browse to `https://auth-homelab.example.com/if/flow/initial-setup/`
   and set the `akadmin` password. (Or set `AUTHENTIK_BOOTSTRAP_PASSWORD` in the
   secret before the first deploy to skip this.)

2. **Verify the blueprints applied.** Check Applications → Outposts — you should
   see `authentik Embedded Outpost` (proxy, for forward-auth) and
   `homelab-ldap-outpost` (LDAP).

3. **Connect LDAP outpost to its definition.** The blueprint creates the outpost
   *definition* in Authentik's database; the pod authenticates using the token in
   `authentik-ldap-outpost-token` and self-registers. If the pod is running but
   the outpost shows "unhealthy", verify the token matches what the pod was given.

4. **Set up Jellyfin SSO** (see the Jellyfin section below). Create the Authentik
   users and put them in `jellyfin-users` (or `jellyfin-admins` for admins).

## Passkeys (WebAuthn) and onboarding

The login flow is declarative (`platform/authentik/blueprint-passkey-first.yaml`).
Its single gate is "does this user have a WebAuthn device?":

- **Has a passkey:** username → passkey → logged in. No password prompt.
  Validated by a WebAuthn-only stage (user verification required). TOTP and recovery
  codes are deliberately not accepted here, since there is no password in this path.
- **No passkey:** username → password → forced onboarding:
  1. set a new password (min 12 characters, must differ from the temporary one);
  2. register a passkey (Touch ID, Windows Hello, YubiKey, or phone; user
     verification and a discoverable credential are required);
  3. confirm with that passkey right away. This is the same passkey-only step as
     above, so the user is logged in.

Users never reach the stock TOTP stage. Onboarding gives them a passkey first. The
stage is kept only as a fallback.

### Adding a user (admin)

1. Authentik → Directory → Users → **Create**. Set the username, the name, and a
   **temporary password**. Use "Set password" or the generated one, and pass it to the
   user over a channel you trust.
2. Add the user to the groups they need (`jellyfin-users`, `grafana-users`,
   `open-webui-users`, `homeassistant-users`, `smb-users`, …). Group membership is
   not set by the blueprints, except for the ones noted in the sections above.
3. Give the user the username and temporary password. Their first login walks through
   the onboarding steps above. Nothing else is needed on the admin side.

### Resetting a user (lost device, or a new device)

1. Authentik → Directory → Users → the user → **MFA Devices**: delete the WebAuthn
   devices they no longer have.
2. Set a new temporary password. Without a passkey, the login starts with this
   password, so the user needs it to get through onboarding.
3. The user's next login goes through the onboarding steps again.

### Notes

- Keep the `akadmin` account as the break-glass login. If the flow itself breaks, it
  is the only way in.
- Passkeys added under Settings → MFA Devices use the same requirements as the
  onboarding stage (user verification, resident key), so they also pass the
  passkey-only step.

## Notes per app

| App            | Native login? | Forward-auth | Notes                                              |
| -------------- | ------------- | ------------ | -------------------------------------------------- |
| Jellyfin       | yes (OIDC)    | **no**       | Browser: "Sign in with Authentik" button (SSO plugin). TV apps: Quick Connect. Access limited to `jellyfin-users` / `jellyfin-admins`. See the Jellyfin section. |
| qBittorrent    | yes           | yes          | Single-user admin tool; forward-auth is simplest. |
| Zigbee2MQTT    | no            | yes          | Forward-auth is the only gate — do not remove it. |
| Home Assistant | OIDC only     | **no**       | Authentik is the only login (`hass-oidc-auth`, public PKCE client). Local HA logins are disabled. Access limited to `homeassistant-users` / `homeassistant-admins`. See the Home Assistant section. |
| Grafana        | yes (OIDC)    | **no**       | Native `generic_oauth` against Authentik, confidential client. Access limited to `grafana-users` / `grafana-admins`; `grafana-admins` → Admin role. Local `grafana-admin` login is break-glass only (`/login?disableAutoLogin=true`). See the Grafana section. |
| SMB (samba)    | app password  | n/a          | Members of `smb-users` sign in with an Authentik app password `smb-<username>`, synced by a sidecar. See the SMB section. |
| Open WebUI     | yes (OIDC)    | **no**       | Native OIDC (`oidc` provider) against Authentik, confidential client. Access limited to `open-webui-users` / `open-webui-admins`; `open-webui-admins` → admin role. Local password login and self-sign-up are off; Authentik is the only login. Blueprint `platform/authentik/blueprint-open-webui.yaml`, secret `open-webui-oidc-secret` (both namespaces). |
| Node-RED       | yes (OIDC)    | **no**       | Passport OIDC (`openidconnect`) against Authentik, confidential client, with the editor UI at `node-red-homelab`. Access limited to `node-red-admins` (policy). Blueprint `platform/authentik/blueprint-node-red.yaml`, secret `node-red-oidc-secret` (both namespaces). |
| Vaultwarden    | yes (OIDC)    | **no**       | Vaultwarden SSO (`SSO_*`) against Authentik, confidential client, at `vaultwarden-homelab`. Access limited to `vaultwarden-users` (policy). `SSO_ONLY` is on, so email/password login is disabled. The master password still protects the vault. Blueprint `platform/authentik/blueprint-vaultwarden.yaml`, secret `vaultwarden-oidc-secret` (both namespaces). |

## App launcher (Authentik Application Dashboard)

Every public app is listed in the Authentik **Application Dashboard** (the page users
land on after login). Clicking an entry opens the app. Users don't have to remember
`*-homelab.<domain>` addresses.

An entry is an Authentik `Application` with `meta_launch_url` set. The entries
live in the blueprints:

| App | Entry (slug) | Blueprint | Access |
| --- | --- | --- | --- |
| Grafana | `grafana` | `blueprint-grafana.yaml` | `grafana-users` / `grafana-admins` (policy) |
| Jellyfin | `jellyfin-oidc` | `blueprint-jellyfin.yaml` | `jellyfin-users` / `jellyfin-admins` (policy) |
| Home Assistant | `homeassistant` | `blueprint-homeassistant.yaml` | `homeassistant-users` / `homeassistant-admins` (policy) |
| Open WebUI | `open-webui` | `blueprint-open-webui.yaml` | `open-webui-users` / `open-webui-admins` (policy) |
| Homelab dashboard | `homelab-dashboard` | `blueprint-forward-auth.yaml` | all authenticated users (forward-auth) |
| qBittorrent | `qbittorrent` | `blueprint-forward-auth.yaml` | `qbittorrent-users` / `authentik Admins` (policy, own provider) |
| Zigbee2MQTT | `zigbee2mqtt` | `blueprint-forward-auth.yaml` | `zigbee2mqtt-users` / `authentik Admins` (policy, own provider) |
| Node-RED | `node-red` | `blueprint-node-red.yaml` | `node-red-admins` (policy) |
| Vaultwarden | `vaultwarden` | `blueprint-vaultwarden.yaml` | `vaultwarden-users` (policy) |

**Forward-auth entries have no provider.** Their access is still enforced by the
Traefik middleware and the `homelab-forward-auth` provider, so a user who is not
signed in is still sent to Authentik at the app URL. The launcher entry only adds a
link. It doesn't add access control.

**Rule for every new public app:** add an Authentik application with
`meta_launch_url` for it, in the same change as its Ingress.
- OIDC/native login: put the application in the app's own blueprint, next to its
  provider (see Grafana).
- Forward-auth: add an entry to `blueprint-forward-auth.yaml` (no provider).
- Also add the app to the `SERVICES` list in `apps/dashboard/index.html`.

Per-app access control for a forward-auth app takes its own `forward_single` provider, with a
policy bound to the application. qBittorrent and Zigbee2MQTT are done this way. The outpost matches the
exact host first, so the per-app provider wins over the domain-wide one. Don't change the shared
`homelab-forward-auth` provider for it.

## Grafana SSO configuration

- Blueprint: `platform/authentik/blueprint-grafana.yaml` (provider `homelab-grafana-oidc`,
  application slug `grafana`, groups `grafana-users` / `grafana-admins`, access policy
  `homelab-grafana-access`).
- Client credentials: SOPS secret `grafana-oidc-secret`, present in both namespaces
  (`platform/authentik/grafana-oidc-secret.enc.yaml` → `authentik` for the blueprint's `!Env`;
  `platform/monitoring/grafana-oidc-secret.enc.yaml` → `monitoring` for Grafana). Both files
  must hold the same values; re-encrypt both if you rotate them.
- Grafana config: `grafana.ini` / `envValueFrom` in `bootstrap/apps/platform-monitoring.yaml`.
  The Traefik forward-auth middleware was removed from the Grafana ingress.
- Redirect URI: `https://grafana-homelab.example.com/login/generic_oauth`.
- Group membership is **not** owned by the blueprint; add users to `grafana-users` or
  `grafana-admins` in the Authentik UI.
- After SSO is verified, the Cloudflare Access app for `grafana-` can be removed (see the
  Cloudflare cleanup steps below).

## Jellyfin SSO configuration

Jellyfin uses the [SSO-Auth plugin](https://github.com/9p4/jellyfin-plugin-sso)
(v4.0.0.4). The plugin is installed and configured from git:
`apps/jellyfin/app.yaml` (init container + `jellyfin-sso-config` and
`jellyfin-branding` ConfigMaps). The OIDC client is `platform/authentik/blueprint-jellyfin.yaml`.

Secrets: the client ID/secret are stored twice, once for each side, as SOPS secrets:
- `apps/jellyfin/sso-secret.enc.yaml` (`jellyfin-sso-secret`, namespace `home-apps`)
- `platform/authentik/jellyfin-oidc-secret.enc.yaml` (`jellyfin-oidc-secret`, namespace `authentik`)

Secrets can't cross namespaces, so both must hold the same values. When you
rotate the secret, update both files.

**Access rules**
- Log in: members of `jellyfin-users` or `jellyfin-admins` (enforced by the Authentik
  access policy `homelab-jellyfin-access`).
- Jellyfin role: `jellyfin-users` → normal user; `jellyfin-admins` → Jellyfin admin.
  The plugin reads the `groups` claim (`RoleClaim`) requested via scope `groups`.

**Browser login:** the login page shows "Sign in with Authentik".

**TV / app login (Quick Connect):**
1. On the TV app, choose *Quick Connect* and note the 6-digit code.
2. In a browser, sign in to Jellyfin with Authentik, open the user menu →
   *Quick Connect*, and enter the code.

**Local password login is LAN-only.** The Traefik IngressRoutes
`jellyfin-block-password-login` (HTTP) and `jellyfin-block-password-login-tls` (HTTPS)
match password-login requests: `/Users/AuthenticateByName`, its case and
trailing-slash variants, and the per-user `/Users/{id}/Authenticate`. They use the
`jellyfin-block-local-login` Middleware in `apps/jellyfin/app.yaml`, an `ipAllowList`
of `192.168.0.0/16` matched against the TCP peer address (X-Forwarded-For is ignored):
- LAN clients keep their real address, because Traefik listens through hostPort on
  both NICs. They may use password login.
- Requests through the Cloudflare tunnel come from a cloudflared pod (`10.42.x`) and
  get 403.

SSO and Quick Connect use other endpoints and are unaffected. Verify after any change
with `POST` probes to those paths: 403 from off-LAN, not 403 from the LAN.

**LAN path:** all clients go through Traefik. `jellyfin-homelab.example.com` has a
UniFi local-DNS A record → `192.168.2.65` (eno2, 2.5G), so LAN streams (4K HDR,
~80 Mbps) use eno2. Remote access goes through Cloudflare and Authentik. See
[NETWORKING.md](NETWORKING.md).

**Break-glass:** Port-forward the Service to bypass the ingress, then sign in with the
local admin account from the setup wizard (password in KeePassXC):
`kubectl port-forward svc/jellyfin 8096:8096 -n home-apps`, then open
`http://localhost:8096`. The Authentik `akadmin` account is the fallback for the
Authentik side.

**Note:** The `DefaultProvider` setting only controls the provider assigned after SSO
login and is left at `Default` on purpose.

**Libraries:** `/media` is hostPath `/mnt/storage/media/` (the SMB `media` share), and
`/downloads` is `/mnt/storage/downloads/` (the SMB `downloads` share and qBittorrent's
download dir). Jellyfin stores libraries in its database, not in config files, so add
each library in Dashboard → Libraries once, pointing at `/media` or `/downloads`.

## SMB

SMB runs in k3s (`apps/samba`, community image `ghcr.io/servercontainers/samba`,
hostNetwork on nuc-01, bound to `192.168.2.65`). It replaces the old host `smbd`.

**Why not Authentik passwords directly?** SMB clients authenticate with NTLM, which
needs NT hashes. Authentik's LDAP outpost doesn't expose them, and passkey-first
logins would break LDAP binds anyway. So Authentik decides *who* gets an account, and
an Authentik **app password** is the SMB password.

**Pieces**
- `platform/authentik/blueprint-smb.yaml` creates:
  - the group `smb-users`
  - the service account `smb-sync`, with role `smb-sync`: view users, groups, tokens
    and token keys
  - its API token `smb-sync-api`, whose key comes from `SMB_SYNC_TOKEN`
- The token is stored twice as SOPS secrets (same value, different namespaces):
  `platform/authentik/smb-sync-secret.enc.yaml` (`smb-sync-token`, `authentik`) and
  `apps/samba/secret.enc.yaml` (`samba-authentik-token`, `home-apps`).
- The `authentik-sync` sidecar polls every 60 s. It lists active members of
  `smb-users`, and for each one looks for an unexpired app password with identifier
  `smb-<username>` **owned by that user**. It writes the result to an in-memory
  emptyDir. The samba container's `apply-users.sh` turns that into Unix + Samba
  accounts every 15 s, and removes accounts that are no longer listed.
- Each key read is logged in Authentik as a `secret_view` event. Keys are cached and
  re-read only when the token changes, or once a day.

**Give someone access**
1. Admin: add the user to `smb-users` (Authentik → Directory → Groups).
2. Optional, admin: set user attribute `smb_uid` to pin the Unix UID. The default is
   `2000 + pk`, the same as the LDAP outpost's uidNumber. `tihon` → `1000` and
   `maria` → `1001` match the old host accounts.
3. User: Authentik → User settings → Tokens and App passwords → Create App password,
   identifier `smb-<username>`, with an expiry of up to 365 days (set once on the
   group: attribute `goauthentik.io/user/token-maximum-lifetime: days=365` in
   `blueprint-smb.yaml`; the tenant default is only 1 day). Copy the key; that's the SMB
   password. Use **Create App password**, not "Create Token": the sync ignores API
   tokens. When the app password expires, SMB access stops until the user creates a
   new one.
4. Connect: `smb://192.168.2.65/<share>` (Finder ⌘K) with the Authentik username and
   the app-password key.

**Revoke:** remove the user from `smb-users`, deactivate them, or delete the app
password. The account is gone within about 75 s. Existing sessions end on reconnect.

**Shares and ownership** (`/mnt/storage/<share>`)

| Share | Owner of new files | Notes |
|---|---|---|
| `downloads` | forced `1000:100` | same as qBittorrent and Jellyfin (PUID 1000 / PGID 100) |
| `media` | the user's UID, group `users` | 0664 / 2775, so Jellyfin can read it |
| `general` | the user's UID, group `users` | 0664 / 2775 |
| `timemachine` | `<user>:<user>`, subdir `<user>/` mode 0700 | `fruit:time machine`, max 400G per user |

**Debug**
```bash
kubectl --context homelab-cluster -n home-apps logs deploy/samba -c authentik-sync
kubectl --context homelab-cluster -n home-apps logs deploy/samba -c samba | grep SYNC
kubectl --context homelab-cluster -n home-apps exec deploy/samba -c samba -- pdbedit -L
```

## Home Assistant SSO configuration

Home Assistant uses [hass-oidc-auth](https://github.com/christiaangoossens/hass-oidc-auth)
(v1.3.0, pinned by sha256). The `init-config` init container in
`apps/home-assistant/app.yaml` installs it and rewrites a managed
`# BEGIN sso` … `# END sso` block in `configuration.yaml` on every pod start. Make
changes in git, not in the live file.

**Local logins are disabled.** The managed block sets `homeassistant: auth_providers: []`,
so HA loads no username/password provider. Opening HA sends you straight to Authentik.
Break-glass: see `docs/HOMEASSISTANT.md`.

**Access and roles.** Membership is set in the blueprint. Edit `users:` there, not
in the Authentik UI, because the UI changes are reverted on the next apply.

| Group                  | Members           | HA role        |
| ---------------------- | ----------------- | -------------- |
| `homeassistant-admins` | `tihon`           | Administrator  |
| `homeassistant-users`  | `maria`, `test`   | User           |

- Anyone in neither group is rejected by the Authentik policy
  `homelab-homeassistant-access` (and by hass-oidc-auth, because `roles.user` is set).
- hass-oidc-auth applies the role **only when it first creates the HA user**. To
  change someone's role later, also change it in HA (Settings → People → Users).
- `automatic_user_linking: true` links Authentik `tihon` to the existing HA admin
  `tihon` on first login. Set it to `false` after that login is done.

## Migrating off the old Cloudflare auth

Before Authentik, the public services relied on **Cloudflare Access** email-OTP
policies (configured in the Cloudflare Zero Trust dashboard, not in this repo).
Authentik forward-auth now replaces that for qBittorrent and Zigbee2MQTT; Jellyfin
uses OIDC SSO. Once confirmed working end-to-end, remove the Cloudflare
side so you don't have two auth gates:

1. **Cloudflare Zero Trust dashboard → Access → Applications.** Delete (or disable)
   the Access applications/policies for `jellyfin-`, `qbittorrent-`, `z2m-`,
   `grafana-`, `auth-homelab.example.com`. Leave the **Tunnel** and the public
   hostname routes intact — only the Access *policies* go.
2. Confirm each host still prompts for login.
3. Keep Home Assistant's handling as-is.

> Order matters: enable + verify Authentik/LDAP auth first, then remove
> Cloudflare Access.

## Cleanup after rollout

Once forward-auth is confirmed working on qBittorrent, remove the now-unused
Traefik basicAuth that predated Authentik:
- `qbittorrent-basic-auth` secret (home-apps)
- `qbittorrent-auth` Middleware (home-apps)

These were created out-of-band (not in git); delete with `kubectl delete`:
```bash
kubectl -n home-apps delete middleware qbittorrent-auth
kubectl -n home-apps delete secret qbittorrent-basic-auth
```
