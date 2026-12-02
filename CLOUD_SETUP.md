# Cloud setup and teardown

How to create everything Punchline needs in the cloud, deploy it, and tear it down when you do not want it running (and billing).

| Resource | Where | Cost | Torn down by `cloud-down.ps1`? |
| --- | --- | --- | --- |
| Kubernetes cluster (control plane) | DigitalOcean (DOKS) | Free | Yes |
| Worker nodes (2 x `s-2vcpu-4gb` by default) | DigitalOcean | Billed per hour while they exist | Yes |
| Load balancer (created by the Gateway) | DigitalOcean | Billed per hour while it exists | Yes |
| Kafka volume (5 GiB block storage) | DigitalOcean | Billed per hour while it exists | Yes |
| MongoDB cluster (M0) | MongoDB Atlas | Free | No (keep it: your data survives teardown) |
| Container images | GitHub Container Registry (ghcr.io) | Free for public images | No |
| LLM for AI players | Groq (free tier) | Free (8,000 tokens per minute, 1,000 requests per day on `openai/gpt-oss-20b`) | No |

Check current prices at DigitalOcean's Kubernetes pricing page before you create the cluster. The cluster only costs money while it exists, so tear it down whenever you stop working (see [Teardown](#teardown)).

> All commands are PowerShell, run from the repository root.

---

## One-time setup

### 1. Install the tools

| Tool | Install | Check |
| --- | --- | --- |
| Docker Desktop | docker.com | `docker version` |
| kubectl | already installed (or `winget install Kubernetes.kubectl`) | `kubectl version --client` |
| doctl (DigitalOcean CLI) | `winget install DigitalOcean.Doctl`, or download the Windows zip from github.com/digitalocean/doctl/releases and put `doctl.exe` on your PATH | `doctl version` |
| Python 3.12+ | python.org | `python --version` |

### 2. DigitalOcean account and API token

1. Create a DigitalOcean account (apply the trial credit if you are eligible).
2. In the control panel, open **API > Tokens > Generate New Token**. Give it read and write (full) access and a short expiry, such as 30 days.
3. Connect doctl and paste the token when asked:

```powershell
doctl auth init
```

```powershell
doctl account get
```

### 3. MongoDB Atlas free cluster (M0)

1. Create an Atlas account and a project named `punchline`.
2. **Create cluster > Free (M0)**. Pick **AWS** and a region close to your DigitalOcean region (for example AWS `us-east-1` with DigitalOcean `nyc3`). Name it `punchline`.
3. **Database Access > Add New Database User**: username `punchline`, a long generated password, role **Read and write to any database**. Save the password.
4. **Network Access > Add IP Address > Allow access from anywhere** (`0.0.0.0/0`). DOKS node IPs change whenever nodes are replaced, so a fixed allow list would break. The long random password is what protects the database; note this tradeoff in the post mortem.
5. **Connect > Drivers**, copy the connection string, and put your password into it. It looks like `mongodb+srv://punchline:<password>@punchline.xxxxx.mongodb.net/?retryWrites=true&w=majority`.

The M0 tier allows about 100 operations per second, 500 connections and 512 MB of storage; the design stays inside those limits.

### 4. Local secrets

The signing key and cloud settings live in the git-ignored `secrets/` folder. Keep this folder: reusing the same key means tokens and service tokens stay valid every time you recreate the cluster.

```powershell
python scripts/gen_keys.py
```

```powershell
Copy-Item deploy/cloud.env.example secrets/cloud.env
```

Open `secrets/cloud.env` and set `MONGODB_URI` to the Atlas connection string from step 3.

Also set `SESSION_SECRET` to a long random string (it signs the dashboard's login cookie), for example the output of `python -c "import secrets; print(secrets.token_hex(32))"`.

Service tokens are minted with the same key, so they work both locally and in the cloud. This writes all three into `secrets/cloud.env`:

```powershell
.venv\Scripts\python scripts/mint_tokens.py --file secrets/cloud.env
```

Service tokens last 30 days; mint new ones if you come back after that.

For AI players, set `LLM_API_KEY` in `secrets/cloud.env` to your Groq API key: the same one as in your local `.env`, or a new one from https://console.groq.com/keys. ai-player-service reads it from the `punchline-secrets` Secret. If you leave it blank, AI players still play, using canned answers.

When you are done, `secrets/cloud.env` should have values for `MONGODB_URI`, `SESSION_SECRET`, `SERVICE_TOKEN_ROOM`, `SERVICE_TOKEN_REALTIME`, `SERVICE_TOKEN_AI_PLAYER` and `LLM_API_KEY`. The `secrets/` folder is git-ignored, so none of this is ever committed.

### 5. GitHub Container Registry login

1. On GitHub, open **Settings > Developer settings > Personal access tokens > Tokens (classic) > Generate new token**, with the `write:packages` scope.
2. Log Docker in (paste the token when asked for a password):

```powershell
docker login ghcr.io -u <your-github-username>
```

After the first push (step 6), make each image public so the cluster can pull it without a pull secret: on GitHub open **your profile > Packages > punchline-<service> > Package settings > Change visibility > Public**. You only do this once per image.

---

## Setup: bring the application up

### 6. Create the cluster and deploy

```powershell
./deploy/scripts/cloud-up.ps1 -GhcrOwner <your-github-username>
```

The script is safe to run again at any time. It:

1. Creates the cluster `punchline` (2 x `s-2vcpu-4gb` in `nyc3`, about 5 to 10 minutes) or reuses it, and points `kubectl` at it.
2. Checks that the `cilium` GatewayClass exists.
3. Builds every service image and pushes it to `ghcr.io/<owner>/punchline-<service>:<tag>` (skip with `-SkipBuild`).
4. Points `deploy/k8s/kustomization.yaml` at your images.
5. Creates the `punchline` namespace and the `punchline-jwt` and `punchline-secrets` Secrets from `secrets/`.
6. Starts Kafka and waits for the topic-creation Job.
7. Installs metrics-server if the cluster does not have it.
8. Applies all services and the Gateway, waits for every rollout, and prints the public IP.

Use `-NodeCount 3` for the load-test day. If PowerShell refuses to run the script, allow local scripts for your user once with `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`.

If an image fails to pull (`ImagePullBackOff`), it is still private: make it public (step 5), then run the script again with `-SkipBuild`.

### 7. First-time data (only once, since Atlas keeps it)

Seed the prompts into Atlas from your machine (`--no-deps` stops Compose from starting the local stack):

```powershell
docker compose run --rm --no-deps -e MONGODB_URI="<atlas connection string>" prompt-service python -m app.seed
```

Create the admin account inside the cluster:

```powershell
kubectl exec -n punchline deploy/auth-service -- python -m app.cli create-admin admin <a-strong-password>
```

### 8. Check that it works

```powershell
kubectl get pods -n punchline
```

```powershell
kubectl get gateway punchline -n punchline
```

Then open `http://<ip>/` on a laptop (host a game) and on your phone (join with the room code), and sign in to `http://<ip>/admin/` with the admin account. To check the AI players, choose **AI players: Fill to 3 players** in the lobby and start with one human: the bots' answers should read like real jokes, not the canned ones. `kubectl logs -n punchline deploy/ai-player-service --tail 50` shows each answer as `(llm)` or `(canned)`. API docs are at `http://<ip>/api/<service>/docs`. From PowerShell you can also get a guest token:

```powershell
Invoke-RestMethod -Method Post -Uri http://<ip>/api/auth/guest -ContentType application/json -Body '{"nickname":"Sam"}'
```

### 9. Load test (for the report)

Run it from your laptop against the public IP. [loadtest/README.md](loadtest/README.md) has every command: four runs (input and scoring fixed at 1, 2 and 4 replicas, then the autoscaler), about 50 minutes in total, followed by `analyze.py` for the charts. Create the cluster with `-NodeCount 3` for this, and tear it down when you have the results.

---

## Day to day

| I want to... | Run |
| --- | --- |
| Stop paying for the night or weekend | `./deploy/scripts/cloud-down.ps1` |
| Bring it back with the same images | `./deploy/scripts/cloud-up.ps1 -GhcrOwner <user> -SkipBuild` |
| Deploy a code change | `./deploy/scripts/cloud-up.ps1 -GhcrOwner <user> -Tag v2` (use a new tag each time) |
| See logs for a service | `kubectl logs -n punchline deploy/prompt-service --tail 100` |
| Restart a service | `kubectl rollout restart deploy/prompt-service -n punchline` |

Bringing the cluster back takes about 10 minutes, and **the public IP changes** each time, so recreate it well before a demo. Atlas keeps all data (users, prompts, game history) across teardowns; only in-flight Kafka messages are lost.

---

## Teardown

### Quick teardown (recommended)

```powershell
./deploy/scripts/cloud-down.ps1
```

Type the cluster name when asked. The script:

1. Deletes the `punchline` namespace first, so Kubernetes removes the load balancer (from the Gateway) and the Kafka volume.
2. Deletes the cluster with `--dangerous`, which also removes anything still attached to it.
3. Lists remaining load balancers, volumes and clusters so you can confirm nothing billable is left.

### Manual teardown (if the script fails)

```powershell
kubectl delete namespace punchline --timeout=300s
```

```powershell
doctl kubernetes cluster delete punchline --dangerous --force
```

```powershell
doctl compute load-balancer list
```

```powershell
doctl compute volume list
```

Delete any leftover `punchline` load balancer or volume with `doctl compute load-balancer delete <id> --force` or `doctl compute volume delete <id> --force`. Finally, check **Billing** in the DigitalOcean control panel.

### What teardown keeps

- **MongoDB Atlas (free):** keep it. To delete it after the course, open the cluster's **... > Terminate**.
- **ghcr.io images (free when public):** keep them, so `-SkipBuild` works next time. Delete them on GitHub under **Packages** after the course.
- **`secrets/`:** keep it. Losing `jwt_private.pem` means minting new service tokens.
- **DigitalOcean API token:** revoke it in **API > Tokens** after the course.

---

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| Warning: GatewayClass `cilium` not found | Gateway API needs a recent DOKS version. Check `doctl kubernetes options versions` and recreate the cluster on the newest one. As a fallback, put the services behind a single nginx reverse proxy with a `LoadBalancer` Service. |
| Gateway has no IP after 5 minutes | `kubectl describe gateway punchline -n punchline` and look at the events. |
| `ImagePullBackOff` | The ghcr.io package is private (setup step 5), or the owner or tag is wrong in `deploy/k8s/kustomization.yaml`. |
| Pods not ready; logs show MongoDB timeouts | Atlas Network Access must allow `0.0.0.0/0`; check the URI and password in `secrets/cloud.env`, then rerun `cloud-up.ps1 -SkipBuild` and `kubectl rollout restart deploy -n punchline`. |
| Pods not ready; logs show Kafka retries | `kubectl get pods -n punchline -l app=kafka` and `kubectl logs job/kafka-create-topics -n punchline`. |
| AI players only give canned answers | `LLM_API_KEY` is missing or wrong in `secrets/cloud.env` (rerun `cloud-up.ps1 -SkipBuild` after fixing it, then `kubectl rollout restart deploy/ai-player-service -n punchline`), or the Groq free tier's daily limit is used up. `/api/ai/admin/stats` (admin token) shows the last LLM error. |
| `401 INVALID_TOKEN` on internal calls | The service token was minted with a different key, or is over 30 days old. Mint a new one (setup step 4) and rerun `cloud-up.ps1 -SkipBuild`. |
| `doctl` says unauthorized | The API token expired: run `doctl auth init` again. |
