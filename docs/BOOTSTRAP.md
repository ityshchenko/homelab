# Bootstrap — rebuild the cluster from scratch

Reproducible, step-by-step build of the homelab on a fresh `nuc-01`. Ordered so
each step only depends on earlier ones. Commands run from a workstation with
`kubectl`, `helm`, `kustomize`, `sops`, and `age` installed unless noted.

> Status legend: ✅ already in place on the live cluster · ⏳ added by a later
> phase of the current rebuild (see the plan). Steps are written so a clean
> rebuild performs all of them in order.

## 0. Host OS + k3s (on the NUC)

1. Ubuntu Server (24.04+). Static lease for `eno1` → `192.168.88.7`.
2. Prepare storage mounts: NVMe at `/`, SATA at `/mnt/storage` (fstab), and
   create `/mnt/storage/downloads`.
3. Install k3s (control-plane). Traefik is installed separately with Helm (§2), so
   skip the k3s-bundled one:
   ```bash
   curl -sfL https://get.k3s.io | sh -s - server \
     --write-kubeconfig-mode 0644 \
     --tls-san 192.168.88.7 \
     --disable traefik
   ```
4. Copy `/etc/rancher/k3s/k3s.yaml` to your workstation as a kubeconfig context
   (rewrite `server:` to `https://192.168.88.7:6443`). This repo uses the
   context name `homelab-cluster`.

## 1. Secrets tooling (SOPS + age) ⏳

See [SECRETS.md](SECRETS.md) for the full workflow. In short:

1. Generate the age key (kept OFF the repo) and record the public recipient in
   `.sops.yaml`.
2. Create the age key secret in-cluster so KSOPS/Argo can decrypt:
   ```bash
   kubectl create namespace argocd
   kubectl -n argocd create secret generic sops-age \
     --from-file=keys.txt=$HOME/.config/sops/age/keys.txt
   ```

## 2. Ingress + CNI + networking

> Traefik and the cert-manager controller (§3) are **Helm releases installed by
> hand, outside Argo CD**. Multus, macvlan, the cert-manager issuer and cloudflared
> are Argo Applications (`bootstrap/apps/infra-*.yaml`), so the `kubectl apply -k`
> commands below are only needed to bring things up *before* Argo exists; once §5
> is done Argo reconciles them.

1. **Traefik** (ingress, namespace `traefik`; the live release is chart 42.1.3):
   ```bash
   helm repo add traefik https://traefik.github.io/charts
   helm install traefik traefik/traefik -n traefik --create-namespace \
     --version 42.1.3 -f infrastructure/traefik/traefik-values.yaml
   ```
   To change its config, edit the values file and run `helm upgrade` with the same
   arguments.
2. **Multus** (multi-NIC):
   ```bash
   kubectl apply -k infrastructure/multus
   ```
3. **Macvlan NADs** for `eno1`/`eno2`:
   ```bash
   kubectl apply -k infrastructure/macvlan
   ```
   Details and the routing rationale: [NETWORKING.md](NETWORKING.md).

## 3. cert-manager + ClusterIssuer

1. Install the cert-manager controller (Helm, CRDs included):
   ```bash
   helm repo add jetstack https://charts.jetstack.io
   helm install cert-manager jetstack/cert-manager \
     -n cert-manager --create-namespace \
     --version v1.21.3 \
     --set crds.enabled=true
   ```
2. The Cloudflare DNS-01 token secret is committed encrypted as
   `infrastructure/cert-manager/secret.enc.yaml` ⏳. Apply the issuer + secret:
   ```bash
   kubectl apply -k infrastructure/cert-manager   # via Argo once bootstrapped
   ```

## 4. Cloudflare Tunnel (cloudflared)

1. Tunnel is created in the Cloudflare Zero Trust dashboard; the token is stored
   encrypted as `infrastructure/cloudflared/secret.enc.yaml` ⏳.
2. Public hostnames (`*-homelab.gooddev.space`) map to the Traefik service
   in the `traefik` namespace (`traefik.traefik:80`). Managed in the dashboard (or Terraform — see
   the reference repo noted in the plan).
3. Deploy:
   ```bash
   kubectl apply -k infrastructure/cloudflared
   ```

## 5. Argo CD (takes over reconciliation) ⏳

Repo: `https://github.com/ityshchenko/homelab` (public — Argo pulls over HTTPS,
no credentials needed; secrets are safe because they are SOPS-encrypted).

1. Create the age key secret so KSOPS can decrypt (see §1):
   ```bash
   kubectl create namespace argocd
   kubectl -n argocd create secret generic sops-age \
     --from-file=keys.txt=$HOME/.config/sops/age/keys.txt
   ```
2. Install Argo CD + the KSOPS plugin (server-side apply — upstream manifests are
   large):
   ```bash
   kubectl apply -k bootstrap/argocd --server-side --force-conflicts
   kubectl -n argocd rollout status deploy/argocd-repo-server
   ```

### Non-destructive first sync (adopt, don't prune)

The live cluster already runs these workloads. To let Argo **adopt** them without
risk of deleting anything, do the first pass with prune + self-heal OFF, review,
then turn them on.

3. Temporarily disable auto-prune/self-heal in the child Applications before the
   first sync — e.g. comment out the `automated:` block in `bootstrap/apps/*.yaml`
   on a throwaway local branch, or apply with them already set to manual. Then
   apply the root app-of-apps:
   ```bash
   kubectl apply -f bootstrap/root-app.yaml
   ```
4. Review in the Argo UI / CLI that every Application is `Synced`/`Healthy` and
   that the diff against the live cluster is empty (no unexpected deletions):
   ```bash
   kubectl -n argocd get applications
   argocd app diff root            # if the argocd CLI is installed
   ```
5. Once the diffs look clean, restore `automated: { prune: true, selfHeal: true }`
   (the committed default) and commit/push. Argo picks it up on the next refresh.

From here on, **do not `kubectl apply` app manifests by hand** — commit to `main`
and let Argo reconcile. A GitHub Actions workflow (`.github/workflows/validate.yaml`)
builds every leaf and blocks plaintext secrets on each push.

For how syncing works day to day (sync policy, waves, adding or removing an app,
troubleshooting), see [ARGOCD.md](ARGOCD.md).

## 6. Platform + apps ⏳

Reconciled automatically by the root app once step 5 is green:

- `platform/authentik` — identity provider; see [AUTH.md](AUTH.md).
- `platform/monitoring` — metrics/dashboards.
- `apps/*` — Home Assistant, Mosquitto, Zigbee2MQTT, qBittorrent, Jellyfin, Samba.
  Samba binds `192.168.2.65:445`, so the host must not run `smbd`
  (`systemctl disable --now smbd nmbd`).

## 7. One-time host touches (previously the `add-ssh-key` Job)

The old repo shipped a Job that appended an SSH key to the host. That is host
provisioning, not a workload — do it during step 0 instead:

```bash
ssh-copy-id tihon@192.168.88.7
```

## Verify

```bash
kubectl --context homelab-cluster get nodes
kubectl --context homelab-cluster -n argocd get applications      # all Synced/Healthy
kubectl --context homelab-cluster get pods -A | grep -vE 'Running|Completed'   # empty
curl -I https://homeassistant-homelab.gooddev.space               # 200/302 via tunnel
```
