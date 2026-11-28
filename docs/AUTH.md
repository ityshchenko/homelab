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
- **LDAP (native integration):** Authentik runs an LDAP outpost
  (`authentik-ldap.authentik.svc.cluster.local:389`). Apps connect directly and
  validate usernames/passwords against Authentik's user store. No browser redirect,
  works for TV/API clients, same credentials across all apps. Used for Jellyfin
  and any future multi-user app.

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
  application wrapper, and LDAP outpost definition.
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

4. **Configure Jellyfin LDAP** (see the Jellyfin section below).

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
| Jellyfin       | yes (LDAP)    | **no**       | Jellyfin's own login form; credentials validated against Authentik LDAP. Works for browsers and TV/API clients alike. |
| qBittorrent    | yes           | yes          | Single-user admin tool; forward-auth is simplest. |
| Zigbee2MQTT    | no            | yes          | Forward-auth is the only gate — do not remove it. |
| Home Assistant | yes + OIDC    | **no**       | OIDC login via Authentik (`hass-oidc-auth`, public PKCE client, blueprint `platform/authentik/blueprint-homeassistant.yaml`). Local HA login kept as fallback. See `docs/HOMEASSISTANT.md`. |

## Jellyfin LDAP configuration

Jellyfin uses the [LDAP Authentication Plugin](https://github.com/jellyfin/jellyfin-plugin-ldap-auth).

1. **Install the plugin.** In Jellyfin: Dashboard → Plugins → Catalog →
   search "LDAP" → install *LDAP Authentication Plugin* → restart Jellyfin.

2. **Configure the plugin** (Dashboard → Plugins → LDAP Authentication):

   | Setting | Value |
   |---------|-------|
   | LDAP Server | `authentik-ldap.authentik.svc.cluster.local` |
   | LDAP Port | `389` |
   | Use Secure LDAP | off |
   | LDAP Bind User | `cn=akadmin,ou=users,dc=ldap,dc=goauthentik,dc=io` |
   | LDAP Bind User Password | (akadmin's Authentik password) |
   | LDAP Base DN | `ou=users,dc=ldap,dc=goauthentik,dc=io` |
   | LDAP Search Filter | `(objectClass=user)` |
   | LDAP Search Attributes | `uid, cn, mail, displayName` |
   | LDAP UID Attribute | `cn` |
   | LDAP Username Attribute | `cn` |
   | Allow Passthrough Auth | on (lets existing local Jellyfin accounts still log in) |

3. **Test** with a non-admin Authentik user (e.g. `tihon` or `maria`). The user
   must exist in Authentik and belong to a group the LDAP provider searches.

4. **Admin access.** `akadmin` can be used as the bind user but should not be a
   normal Jellyfin user. Create a dedicated bind service account in Authentik if
   preferred.

## Migrating off the old Cloudflare auth

Before Authentik, the public services relied on **Cloudflare Access** email-OTP
policies (configured in the Cloudflare Zero Trust dashboard, not in this repo).
Authentik forward-auth now replaces that for qBittorrent and Zigbee2MQTT; Jellyfin
uses native LDAP auth. Once confirmed working end-to-end, remove the Cloudflare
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
