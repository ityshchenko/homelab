# Local LLM and Open WebUI

Two home-apps workloads on the LLM stack, both in `home-apps`:

| App | Leaf | Runs on | State |
|---|---|---|---|
| `llm` (llama.cpp CUDA, Qwen3-8B Q4_K_M, ctx 16384, q8_0 KV cache) | `apps/llm` | rockmachine only (NVIDIA, intermittent) | model cache in hostPath `/var/lib/llm-models` |
| `llm-waker` (OpenAI-compatible proxy + Wake-on-LAN) | `apps/llm-waker` | nuc-01 (hostNetwork, power-outage tier) | none |
| `open-webui` (chat UI) | `apps/open-webui` | nuc-01 (SATA disk) | Postgres `open_webui`; uploads/RAG in hostPath `/mnt/storage/open-webui` |

Clients (Open WebUI) talk to `http://llm-waker.home-apps.svc.cluster.local:8080/v1`.
The waker proxies to `llm` when it's serving. Otherwise it returns 503 and sends a
magic packet to rockmachine **only if NUT reports mains power** (`ups.status` without `OB`).
If NUT can't be read, nothing is sent.

## Why the state lives in Postgres

Longhorn here runs only on nuc-01 with one replica (`bootstrap/apps/infra-longhorn.yaml`
pins every component to nuc-01). A PVC-backed pod would stay pinned there. Open WebUI
keeps its state in the Authentik Postgres pair (`authentik-postgresql`, see
`platform/authentik/postgres/FAILOVER.md`).

Rockmachine rules: `llm` tolerates `node-role.homelab/intermittent`.
`llm` uses only the hostPath model cache on rockmachine's NVMe.

## One-time setup (not in git)

### 1. Create the database and role on the Authentik Postgres primary

The primary is `authentik-pg-nuc` (nuc-01) at the time of writing. Check with
`kubectl -n authentik get endpoints authentik-postgresql` first.

The password is in the SOPS file `apps/open-webui/secret.enc.yaml` (inside `DATABASE_URL`).
Decrypting needs Touch ID or the YubiKey. Use the same value the pod gets. Don't paste it
into shell history or chat.

```bash
OW_URL=$(sops -d --extract '["stringData"]["DATABASE_URL"]' apps/open-webui/secret.enc.yaml)
OW_PW=${OW_URL#*open_webui:}; OW_PW=${OW_PW%%@*}

kubectl --context homelab-cluster -n authentik exec -i authentik-pg-nuc-0 -c postgres -- \
  env OW_PW="$OW_PW" sh -c \
  'PGPASSWORD=$POSTGRES_PASSWORD psql -U authentik -d authentik -v ON_ERROR_STOP=1 -v ow_pw="$OW_PW" -f -' <<'SQL'
CREATE ROLE open_webui LOGIN PASSWORD :'ow_pw';
CREATE DATABASE open_webui OWNER open_webui;
SQL
```

Check the database exists, then restart the app so it reconnects:

```bash
kubectl --context homelab-cluster -n authentik exec authentik-pg-nuc-0 -c postgres -- \
  sh -c 'PGPASSWORD=$POSTGRES_PASSWORD psql -U authentik -d authentik -Atc "\l" | grep -E "^open_webui"'
```

The `authentik` Postgres pg_hba already allows pod (10.42.0.0/16) and LAN clients with scram-sha-256.

### 2. Cloudflare

Nothing to add: the tunnel already proxies the whole `*.<domain>` zone, so `chat-homelab`
resolves without a new hostname.

### 3. Argo

Push to `main`, then do a **manual sync of `root`** (it has no auto-sync). The new Applications
are `llm` and `llm-waker` (wave 12), and `open-webui` (wave 13). The waves follow the
device plugin (11) so `nvidia.com/gpu` exists before `llm` schedules.

### 4. First use

- **Model:** the first start downloads about 5 GB into `/var/lib/llm-models` on rockmachine.
  Check progress with `kubectl -n home-apps logs deploy/llm`. The startup probe allows 30 min.
- **Open WebUI:** the first account created becomes admin. Later sign-ups are `pending` until
  an admin approves them in Admin Panel → Users. The OpenAI connection is already set to the waker.

## Checks

```bash
# Waker state (no packet is sent unless the UPS is on mains and the LLM is down)
kubectl --context homelab-cluster -n home-apps port-forward deploy/llm-waker 8090:8090 &
curl -s localhost:8090/status ; curl -s localhost:8090/v1/models

# Placement
kubectl --context homelab-cluster -n home-apps get pods -o wide -l 'app in (llm,llm-waker,open-webui)'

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
- **Slow first start after a tag change:** the new image's first start can take well over 30 min
  while the server sits at `503 Loading model`. The startup probe then kills it (exit 137), and it
  restarts. On the b12973 rollout, the third attempt loaded the cached model in about 2 min. The
  first two attempts were not diagnosed. If the pod keeps restarting, check `kubectl -n home-apps logs deploy/llm`
  and `kubectl -n home-apps get events`, and check GPU use on rockmachine with `nvidia-smi`.
- **8 GB VRAM:** Qwen3-8B Q4_K_M with 16k context and a q8_0 KV cache (flash attention on), using about
  6 GB. 32k at f16 KV won't fit, and a second model won't either.
- **llama.cpp tag:** must support streaming tool calls. Open WebUI sends `tools` with `stream: true`.
  Older builds (b5343) fail with `Cannot use tools with stream`. The tag is pinned in `apps/llm/app.yaml`.
- **OpenRouter:** a second OpenAI-compatible connection (`https://openrouter.ai/api/v1`) in
  `apps/open-webui/app.yaml`, set through `OPENAI_API_BASE_URLS` / `OPENAI_API_KEYS`. The key lives
  in `apps/open-webui/secret.enc.yaml` as `OPENAI_API_KEY: "<local>;<openrouter key>"`. Connections
  added only in the Open WebUI UI are lost on restart, because `ENABLE_PERSISTENT_CONFIG` is `false`.
  Edit with `sops apps/open-webui/secret.enc.yaml`. Keep the two lists in the same order.
- **Anthropic:** no key is configured yet.
