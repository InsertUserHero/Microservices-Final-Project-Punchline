# Load test

Locust drives simulated players from your laptop against the cluster's public IP and measures:

| Measurement | Locust name | What it shows |
|---|---|---|
| HTTP latency of the scaled write path | `POST /api/input/votes`, `POST /api/input/answers` | input-service CPU + Kafka publish |
| End-to-end pipeline latency | `WS e2e: voting closed -> result` | voting closed → 1 s grace → tally marker → scoring → room-service → websocket push, with the fixed 1 s grace subtracted |
| Socket setup | `WS connect` | realtime-service + room snapshot |

**One Locust user = one room** (a host + 8 players, each with their own guest token, HTTP session and
websocket). So `-Rooms 5,10,20,30,40` = 40 → 320 players. Rooms use load-test timers (10 s answering,
5 s voting, 1 s reveal), play 5 rounds and rematch, and AI players are off.

Files: `locustfile.py` (the simulated room), `run-steps.ps1` (one run = all load steps, saves results),
`analyze.py` (charts + summary table across runs). Results go to `loadtest/results/` (git-ignored).

## One-time setup

```powershell
.venv\Scripts\python -m pip install -r loadtest\requirements.txt
```

Try it locally first (docker compose running), takes ~2 minutes:

```powershell
./loadtest/run-steps.ps1 -Target http://localhost:8080 -Run local-smoke -Rooms 1,3 -StepSeconds 40 -Workers 2
```

## The four cloud runs

Deploy first (`deploy/scripts/cloud-up.ps1`) and note the IP it prints. Set it once:

```powershell
$ip = "http://<cluster-ip>"
```

| Run | input / scoring replicas | Setup before the run |
|---|---|---|
| A | 1 / 1 | delete HPAs, lower input CPU limit, scale to 1 |
| B | 2 / 2 | scale to 2 |
| C | 4 / 4 | scale to 4 |
| D | HPA 1–6 at 60% CPU | re-apply the manifests (restores HPAs and limits) |

Do all four runs, one at a time: **wait for each run to print its green "Done" line before
changing anything in the cluster** (about 12 minutes per run). The order matters only in that runs
A, B and C need the same setup; if you do D earlier, redo the setup step before A, B or C.

### Setup for runs A, B and C

The HPAs would override fixed replica counts, and a 250m CPU limit makes the saturation point
reachable with laptop-sized load. All three runs must use the same limit, or their lines do not compare:

```powershell
kubectl delete hpa input-service scoring-service -n punchline
```

```powershell
kubectl set resources deploy/input-service -n punchline --limits=cpu=250m
```

### Run A: 1 replica

```powershell
kubectl scale deploy/input-service deploy/scoring-service -n punchline --replicas=1
```

```powershell
kubectl rollout status deploy/input-service -n punchline
```

```powershell
./loadtest/run-steps.ps1 -Target $ip -Run A-1-replica -Kube
```

`rollout status` matters: a new input-service pod is ready only after it has replayed Kafka.

### Run B: 2 replicas (after A says Done)

```powershell
kubectl scale deploy/input-service deploy/scoring-service -n punchline --replicas=2
```

```powershell
kubectl rollout status deploy/input-service -n punchline
```

```powershell
./loadtest/run-steps.ps1 -Target $ip -Run B-2-replicas -Kube
```

### Run C: 4 replicas (after B says Done)

```powershell
kubectl scale deploy/input-service deploy/scoring-service -n punchline --replicas=4
```

```powershell
kubectl rollout status deploy/input-service -n punchline
```

```powershell
./loadtest/run-steps.ps1 -Target $ip -Run C-4-replicas -Kube
```

### Run D: autoscaling (after C says Done)

Put the HPAs and the normal CPU limit back, start at 1 pod, and watch it scale:

```powershell
kubectl apply -k deploy/k8s
```

```powershell
kubectl scale deploy/input-service deploy/scoring-service -n punchline --replicas=1
```

(The HPA would otherwise start from run C's 4 pods and take minutes to scale down.)

```powershell
./loadtest/run-steps.ps1 -Target $ip -Run D-hpa -Kube
```

In a second terminal during run D, for a screenshot of pods being added:

```powershell
kubectl get hpa -n punchline -w
```

**Charts and table** (all runs at once):

```powershell
.venv\Scripts\python loadtest\analyze.py
```

This writes `loadtest/results/p95_votes.png`, `p95_answers.png`, `p95_e2e.png`, `throughput.png` and
`summary.md`. Each step also has Locust's own HTML report (`results/<run>/rooms-NNN.html`) and, with
`-Kube`, `rooms-NNN-after-kube.txt` with replica counts, HPA state and pod CPU/memory.

## Screenshots for the report

During each run: the admin dashboard's **Endpoints** page (http://<ip>/admin/) for server-side p95
per route, and `kubectl top pods -n punchline`. During run D: `kubectl get hpa -n punchline -w`.

## Getting clean numbers

- One full run (5 steps × 2 min + cool-downs) takes about 12 minutes; all four about 50 minutes.
- Close heavy programs, use a wired connection if you can, and watch Locust's
  "CPU usage above 90%" warning in `rooms-NNN-console.txt`: if your laptop saturates, that step measures
  the laptop, not the cluster. Raise `-Workers` (default 4) if you have spare cores.
- The top step (40 rooms) uses roughly 80 of the ~100 operations/second the free Atlas tier allows.
  If MongoDB starts throttling, stop at the last clean step and report the limit as a finding.
- `-Rooms`, `-StepSeconds`, `-Audience` (extra vote-only people per room) and `-PlayersPerRoom`
  change the load shape; keep them the same across A–D so the runs compare.
- Run `deploy/scripts/cloud-down.ps1` when you are done: the cluster bills by the hour.
