# Local LLM, Open WebUI and n8n

Three home-apps workloads, all in `home-apps`:

| App | Leaf | Runs on | State |
|---|---|---|---|
| `llm` (llama.cpp CUDA, Qwen3-8B Q4_K_M, ctx 8192) | `apps/llm` | rockmachine only (NVIDIA, intermittent) | model cache in hostPath `/var/lib/llm-models` |
| `llm-waker` (OpenAI-compatible proxy + Wake-on-LAN) | `apps/llm-waker` | nuc-01 (hostNetwork, power-outage tier) | none |
| `open-webui` (chat UI) | `apps/open-webui` | nuc-01 (SATA disk) | Postgres `open_webui`; uploads/RAG in hostPath `/mnt/storage/open-webui` |
| `n8n` (agent workflows and webhook API) | `apps/n8n` | any alive node, rockmachine when up | Postgres `n8n`; no PVC |

Clients (Open WebUI, n8n) talk to `http://llm-waker.home-apps.svc.cluster.local:8080/v1`.
The waker proxies to `llm` when it's serving. Otherwise it returns 503 and sends a
magic packet to rockmachine **only if NUT reports mains power** (`ups.status` without `OB`).
If NUT can't be read, nothing is sent.

## Why the state lives in Postgres

Longhorn here runs only on nuc-01 with one replica (`bootstrap/apps/infra-longhorn.yaml`
pins every component to nuc-01). A PVC-backed pod would stay pinned there. n8n and Open WebUI
keep their state in the Authentik Postgres pair (`authentik-postgresql`, see
`platform/authentik/postgres/FAILOVER.md`), so the pods can run on any alive node.

Rockmachine rules: `llm` and `n8n` tolerate `node-role.homelab/intermittent`. `n8n` has no PVC.
`llm` uses only the hostPath model cache on rockmachine's NVMe.

## One-time setup (not in git)

### 1. Create the databases and roles on the Authentik Postgres primary

The primary is `authentik-pg-nuc` (nuc-01) at the time of writing. Check with
`kubectl -n authentik get endpoints authentik-postgresql` first.

The passwords are in the SOPS files `apps/n8n/secret.enc.yaml` (`DB_POSTGRESDB_PASSWORD`) and
`apps/open-webui/secret.enc.yaml` (inside `DATABASE_URL`). Decrypting needs Touch ID or the YubiKey.
Use the same values the pods get. Don't paste them into shell history or chat.

```bash
N8N_PW=$(sops -d --extract '["stringData"]["DB_POSTGRESDB_PASSWORD"]' apps/n8n/secret.enc.yaml)
OW_URL=$(sops -d --extract '["stringData"]["DATABASE_URL"]' apps/open-webui/secret.enc.yaml)
OW_PW=${OW_URL#*open_webui:}; OW_PW=${OW_PW%%@*}

kubectl --context homelab-cluster -n authentik exec -i authentik-pg-nuc-0 -c postgres -- \
  env N8N_PW="$N8N_PW" OW_PW="$OW_PW" sh -c \
  'PGPASSWORD=$POSTGRES_PASSWORD psql -U authentik -d authentik -v ON_ERROR_STOP=1 -v n8n_pw="$N8N_PW" -v ow_pw="$OW_PW" -f -' <<'SQL'
CREATE ROLE n8n LOGIN PASSWORD :'n8n_pw';
CREATE DATABASE n8n OWNER n8n;
CREATE ROLE open_webui LOGIN PASSWORD :'ow_pw';
CREATE DATABASE open_webui OWNER open_webui;
SQL
```

Check the roles exist, then restart the apps so they reconnect:

```bash
kubectl --context homelab-cluster -n authentik exec authentik-pg-nuc-0 -c postgres -- \
  sh -c 'PGPASSWORD=$POSTGRES_PASSWORD psql -U authentik -d authentik -Atc "\l" | grep -E "^(n8n|open_webui)"'
```

The `authentik` Postgres pg_hba already allows pod (10.42.0.0/16) and LAN clients with scram-sha-256.

### 2. Cloudflare

Nothing to add: the tunnel already proxies the whole `*.<domain>` zone, so `chat-homelab`
and `n8n-homelab` resolve without new hostnames.

### 3. Argo

Push to `main`, then do a **manual sync of `root`** (it has no auto-sync). The new Applications
are `llm` and `llm-waker` (wave 12), and `n8n` and `open-webui` (wave 13). The waves follow the
device plugin (11) so `nvidia.com/gpu` exists before `llm` schedules.

### 4. First use

- **Model:** the first start downloads about 5 GB into `/var/lib/llm-models` on rockmachine.
  Check progress with `kubectl -n home-apps logs deploy/llm`. The startup probe allows 30 min.
- **Open WebUI:** the first account created becomes admin. Later sign-ups are `pending` until
  an admin approves them in Admin Panel → Users. The OpenAI connection is already set to the waker.
- **n8n:** create the owner account in the UI. For the agent API, make a workflow with a
  Webhook trigger (production path, Header Auth credential with a random value) → AI Agent.
  Use an OpenAI Chat Model credential with base URL `http://llm-waker.home-apps.svc.cluster.local:8080/v1`,
  any API key, model `llm`. Clients then call
  `https://n8n-homelab.<domain>/webhook/<path>` with the header. The editor is behind Authentik.

## Checks

```bash
# Waker state (no packet is sent unless the UPS is on mains and the LLM is down)
kubectl --context homelab-cluster -n home-apps port-forward deploy/llm-waker 8090:8090 &
curl -s localhost:8090/status ; curl -s localhost:8090/v1/models

# Placement
kubectl --context homelab-cluster -n home-apps get pods -o wide -l 'app in (llm,llm-waker,n8n,open-webui)'

# NUT as the waker sees it (from inside the cluster)
kubectl --context homelab-cluster -n home-apps run nutprobe --rm -i --restart=Never --image=alpine:3 -- \
  sh -c 'apk add -q netcat-openbsd && printf "GET VAR bluetti ups.status\n" | nc -w3 nut.home-apps.svc.cluster.local 3493'
```

## Known limits

- **Cold start:** rockmachine takes a few minutes to boot and rejoin, then the model loads. The
  first request during that window gets a 503 with `Retry-After: 60`. Clients should retry.
- **Open WebUI is pinned to nuc-01.** Uploads and RAG data are in `/mnt/storage/open-webui` on the
  SATA disk, so it can't move to another node. Chat history and users are in Postgres.
- **Login:** native OIDC against Authentik (`platform/authentik/blueprint-open-webui.yaml`, groups
  `open-webui-users` / `open-webui-admins`). Authentik is the only login: local password login and
  the login form are off, and the old local admin account was deleted. Add users to the Authentik groups in the UI.
- **8 GB VRAM:** Qwen3-8B Q4_K_M with 8k context. Larger contexts or a second model won't fit.
- **llama.cpp tag:** must support streaming tool calls. Open WebUI sends `tools` with `stream: true`.
  Older builds (b5343) fail with `Cannot use tools with stream`. The tag is pinned in `apps/llm/app.yaml`.
- **n8n time zone** is `Europe/Kyiv` (`GENERIC_TIMEZONE`).
- **Keys:** no OpenRouter or Anthropic keys are configured yet. Add them as n8n credentials
  (fallback model when the local LLM is down), not in git.
