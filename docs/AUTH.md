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
- Ingress `auth-homelab.gooddev.space` with a cert-manager TLS cert.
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

**Manual (one-time, in the Authentik UI — stateful by design):**
Passkey/MFA device enrollment. Per-app access policies (optional — by default
all authenticated users can reach all apps).

## First-time setup

1. **Initial admin.** Browse to `https://auth-homelab.gooddev.space/if/flow/initial-setup/`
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

## Passkeys (WebAuthn)

1. In Authentik: Flows & Stages → Stages → create/confirm a **WebAuthn**
   authenticator stage, and add it to the default authentication/enrollment flow.
2. As a user: Settings → **MFA Devices / Register device** → register a passkey
   (platform authenticator, security key, or phone).
3. Passkey-first login is declarative (`blueprint-passkey-first.yaml`): once a user
   has a passkey, the login flow skips the password and asks for the passkey. Users
   with no passkey keep the password prompt. No UI change is needed.
   Passkey users are validated by a WebAuthn-only stage (user verification
   required); TOTP and recovery codes are deliberately not accepted for them, since
   there is no password in that path. Keep a recovery path (the `akadmin` account).

## Notes per app

| App            | Native login? | Forward-auth | Notes                                              |
| -------------- | ------------- | ------------ | -------------------------------------------------- |
| Jellyfin       | yes (OIDC)    | **no**       | Browser: "Sign in with Authentik" button (SSO plugin). TV apps: Quick Connect. Access limited to `jellyfin-users` / `jellyfin-admins`. See the Jellyfin section. |
| qBittorrent    | yes           | yes          | Single-user admin tool; forward-auth is simplest. |
| Zigbee2MQTT    | no            | yes          | Forward-auth is the only gate — do not remove it. |
| Home Assistant | OIDC only     | **no**       | Authentik is the only login (`hass-oidc-auth`, public PKCE client). Local HA logins are disabled. Access limited to `homeassistant-users` / `homeassistant-admins`. See the Home Assistant section. |
| Grafana        | yes (OIDC)    | **no**       | Native `generic_oauth` against Authentik, confidential client. Access limited to `grafana-users` / `grafana-admins`; `grafana-admins` → Admin role. Local `grafana-admin` login is break-glass only (`/login?disableAutoLogin=true`). See the Grafana section. |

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
- Redirect URI: `https://grafana-homelab.gooddev.space/login/generic_oauth`.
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

**Local password login is blocked at the edge.** The Traefik IngressRoutes
`jellyfin-block-password-login` (HTTP) and `jellyfin-block-password-login-tls` (HTTPS)
return 403 for password-login requests: `/Users/AuthenticateByName`, its case and
trailing-slash variants, and the per-user `/Users/{id}/Authenticate`. They use the
`jellyfin-block-local-login` Middleware in `apps/jellyfin/app.yaml`. SSO and Quick
Connect use other endpoints and are unaffected. Verify after any change with
`POST` probes to those paths: each should return 403.

**Accepted exception (LAN):** Jellyfin also listens on its macvlan address
`192.168.2.227` (`macvlan-eno2-routed`), which bypasses Traefik, so password login
is not blocked on the LAN. This is deliberate: LAN clients stream 4K HDR (~80 Mbps)
directly to avoid loading the ingress. `jellyfin-homelab.gooddev.space` is pinned to
`192.168.2.227` by an A record on the UniFi controller, so LAN clients reach Jellyfin
directly and the Traefik block does not apply to them. Remote access still goes
through Cloudflare and Authentik.

**Break-glass:** Port-forward the Service to bypass the ingress, then sign in with the
local admin account from the setup wizard (password in KeePassXC):
`kubectl port-forward svc/jellyfin 8096:8096 -n home-apps`, then open
`http://localhost:8096`. The Authentik `akadmin` account is the fallback for the
Authentik side.

**Caveat:** Clients that reach Jellyfin directly on its macvlan LAN address
(`macvlan-eno2-routed`) bypass Traefik, so password login still works there. The
`DefaultProvider` setting only controls the provider assigned after SSO login and is
left at `Default` on purpose.

**Libraries:** The Jellyfin media folder is mounted at `/media` and `/downloads`
(hostPath `/mnt/storage/downloads/`). Jellyfin stores libraries in its database,
not in config files, so add each library in Dashboard → Libraries once, pointing at
`/media` or `/downloads`.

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
   `grafana-`, `auth-homelab.gooddev.space`. Leave the **Tunnel** and the public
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
