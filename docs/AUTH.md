# Authentication — Authentik SSO (web apps)

[Authentik](https://goauthentik.io) is the identity provider for the public web
apps. It runs in the `authentik` namespace (Helm chart via Argo CD — see
`bootstrap/apps/platform-authentik.yaml`) and protects ingresses through a
Traefik **forward-auth** middleware.

Scope: **web apps only.** UniFi WiFi/VPN auth is intentionally separate —
RADIUS/802.1X cannot carry passkeys, so there is no benefit to coupling them.

## What's declarative vs. manual

**Declarative (in git, applied by Argo):**
- Authentik server + worker + bundled PostgreSQL (no Redis — removed upstream in
  2025.10).
- `authentik-secrets` (SOPS): `secret_key`, `postgresql_password`.
- Ingress `auth-homelab.gooddev.space` with a cert-manager TLS cert.
- Traefik `Middleware` `authentik-forward-auth` in `home-apps`, and the
  `router.middlewares` annotation on the jellyfin / qbittorrent / zigbee2mqtt
  ingresses.

**Manual (one-time, in the Authentik UI — stateful by design):**
The provider/outpost/passkey objects live in Authentik's database. Do these once
after the first deploy. (They can later be exported as a blueprint and committed,
but that is optional.)

## First-time setup

1. **Initial admin.** Browse to `https://auth-homelab.gooddev.space/if/flow/initial-setup/`
   and set the `akadmin` password. (Temporary bootstrap password can be set via
   `AUTHENTIK_BOOTSTRAP_PASSWORD` on the secret if preferred.)

2. **Create a Proxy Provider (forward-auth, domain level):**
   - Applications → Providers → Create → **Proxy Provider**.
   - Mode: **Forward auth (single application)** per app, or **domain level** for
     `*-homelab.gooddev.space` (one cookie domain for all). Domain level is less
     setup; use `gooddev.space` as the cookie/domain.
   - External host: the app's URL (e.g. `https://jellyfin-homelab.gooddev.space`).

3. **Create an Application** per protected service and bind it to the provider.
   Assign user/group policies here (who may access each app).

4. **Attach the provider to the embedded outpost.**
   - Applications → Outposts → `authentik Embedded Outpost` → add the
     provider(s). The embedded outpost serves
     `/outpost.goauthentik.io/auth/traefik` on the `authentik-server` service,
     which the Traefik middleware already targets.

5. **Verify the middleware wiring.** The middleware
   `home-apps-authentik-forward-auth@kubernetescrd` is already annotated on the
   three ingresses. Hitting one unauthenticated should redirect to Authentik.

## Passkeys (WebAuthn)

1. In Authentik: Flows & Stages → Stages → create/confirm a **WebAuthn**
   authenticator stage, and add it to the default authentication/enrollment flow.
2. As a user: Settings → **MFA Devices / Register device** → register a passkey
   (platform authenticator, security key, or phone). 
3. To make passkeys primary/passwordless, configure the authentication flow to
   offer WebAuthn as a first-factor (Authentik supports passwordless WebAuthn
   login). Keep a recovery path (e.g. email recovery flow or a backup TOTP).

## Notes per app

| App            | Native login? | Forward-auth | Notes                                              |
| -------------- | ------------- | ------------ | -------------------------------------------------- |
| Jellyfin       | yes           | yes          | Edge SSO + Jellyfin's own users. Native clients that can't do the SSO redirect should use the LAN address, not the public host. |
| qBittorrent    | yes           | yes          | Replaces the old Traefik basicAuth middleware (`qbittorrent-auth`). |
| Zigbee2MQTT    | no            | yes          | Forward-auth is the only gate — do not remove it.  |
| Home Assistant | yes           | **no**       | HA dislikes being proxied for auth (breaks mobile app / API tokens). Left on HA's own login. To add SSO later, use HA's OIDC/OAuth integration against Authentik rather than forward-auth. |

## Migrating off the old Cloudflare auth

Before Authentik, the public services relied on **Cloudflare Access** email-OTP
policies (configured in the Cloudflare Zero Trust dashboard, not in this repo).
Authentik forward-auth now replaces that. Once SSO is confirmed working end-to-end
for each host, remove the Cloudflare side so you don't have two auth gates:

1. **Cloudflare Zero Trust dashboard → Access → Applications.** Delete (or disable)
   the Access applications/policies for `jellyfin-`, `qbittorrent-`, `z2m-`,
   `grafana-`, `auth-homelab.gooddev.space`. Leave the **Tunnel** and the public
   hostname routes intact — only the Access *policies* go.
2. Confirm each host still prompts for login — now via Authentik, not the
   Cloudflare email code.
3. Keep Home Assistant's handling as-is (its own login; no Cloudflare Access, no
   forward-auth — see the per-app table above).

> Order matters: enable + verify Authentik forward-auth first, then remove
> Cloudflare Access. If you remove CF Access first, the services are briefly
> unauthenticated at the edge until Authentik is confirmed.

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
