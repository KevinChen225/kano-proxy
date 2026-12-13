# Demo runbook

Run every command in `deploy/k8s/`. Background and measurements: [docs/kubernetes.md](../../docs/kubernetes.md).

## Before (30 min ahead)

```sh
make demo-reset   # no load test, 1 Ollama pod, original web version
make status       # 3 nodes Ready, pods Running, lane-1/2/3 connected
```

- Disk use under 80 % (`df -h /`). Above 85 %, k8s deletes unused images and pods may not start.
- Close apps you do not need: memory is tight.

| Window | Content |
|---|---|
| Terminal A | `make ui` (keep it running) |
| Terminal B | `make watch` |
| Terminal C | commands |
| Browser tab 1 | Grafana http://10.97.0.1:30300 → Dashboards → **kano-proxy demo** |
| Browser tab 2 | Chat page http://localhost:8081 |
| Optional | kano-proxy admin http://localhost:8080 (sign in with Google beforehand) |

## Required (about 13 min)

### 1. Architecture (1 min)
- Grafana **Cluster Overview**: all 3 nodes and every service green.
- Terminal B: pods on the laptop (`chen`, the control plane) and the two VMs (workers).
- Say: db, api and tunnel stay on the server; web is spread over the nodes; Ollama runs only on the workers.

### 2. One request (1 min)
Ask on the chat page, e.g. "Explain Kubernetes in one sentence." Point at **Route of this answer**:

Browser → chat-demo → kano-proxy api → lane → tunnel → ollama Service → Ollama pod

- Say: kano-proxy checks the API key and logs the request. Each lane takes 4 requests at a time, then the next lane takes over. Which pod answers is up to k8s.

### 3. Autoscaling (about 4 min)
```sh
make load
```
- Grafana **HPA CPU vs Target** passes the 60 mark and turns red.
- Say: CPU must stay above the target for 1 minute before a pod is added, so one question does not scale it.
- After about 70 s, Grafana **Ollama** goes from 1 to 2 ready, and Terminal B shows the new pod on the other VM.
- Grafana: **Node CPU Usage** shows both VMs busy. **Request Throughput** rises after the yellow pod line steps to 2 (measured: ~15 → ~28). **Failed Requests** stays empty.
- At 2 pods the chat page shows **AT MAX**. Say: one Ollama pod fills a 2-vCPU VM; two per VM was measured slower. More speed needs more nodes (in the cloud, the cluster autoscaler adds them).
- Once Grafana shows 2–3 taller bars (about 3 min in), press Ctrl+C. This only hides the output; the load keeps running.

### 4. Load balancing and scale-down (about 4 min)
```sh
make load-stop
```
- Wait **30 s**, until both pod CPU bars on the chat page drop, then press **Send 10 questions at once**. Requests the load test already sent hold lane slots until Ollama finishes them; pressed at once, some questions fail.
- **Recent requests**:
  - **Lane** 4 / 4 / 2: kano-proxy fills one lane, then the next.
  - **Pod @ node** about half each: the k8s Service picks a pod at random for each connection.
  - Click a row to read its answer; **Back to chat** returns.
- About 1.5 min after the answers finish, Ollama goes 2 → 1. Say: scale-down waits 60 s, so a short dip does not make it flap.
- Wait for 1 Ollama pod and note which VM it is on.

### 5. Node failure (about 3 min)
Stop the VM that runs the Ollama pod (here worker2):
```sh
multipass stop worker2
```
- After about 1 min, worker2 turns red (NotReady) in **Cluster Overview**, and the chat page marks its Ollama pod **Unreachable**.
- After about 1.5 min, a new Ollama pod starts on the other VM. The old one stays **Terminating** until worker2 is back: k8s waits for the node to confirm, so one program never runs twice.
- Chat fails (503) for about 2 minutes; the website keeps working. Say: self-healing is not zero downtime. Production runs at least two replicas on different nodes.

```sh
multipass start worker2   # Ready in about 30 s; pods do not move back
```

## Optional

### 6. Pod self-healing
```sh
kubectl -n kano-proxy delete pod -l app.kubernetes.io/name=api
kubectl -n kano-proxy delete pod db-0
```
api is back in about 5 s, db in about 15 s, and the data is still there (PVC). Wait 10 s before chatting.

### 7. Planned maintenance
```sh
kubectl drain worker1 --ignore-daemonsets --delete-emptydir-data
kubectl uncordon worker1
```
Compare with step 5: pods move out in order (PDB), with no failed requests.

### 8. Rolling update and rollback
```sh
make web-v2
kubectl -n kano-proxy rollout status deploy/web
kubectl -n kano-proxy rollout undo deploy/web
```
Pods are replaced one at a time, with no failed requests. After `make prune`, run `make web-v2` once before the demo so it does not build on stage.

### 9. Isolation
```sh
make security
```
- NetworkPolicy: `db` and `ollama` **BLOCKED**, `api` **allowed**. Rules follow pod labels, not IPs, so they hold when pods move.
- RBAC: the chat page can `list pods` but not `delete pods` or `get secrets` (least privilege).

## After
```sh
make demo-reset
```

## Troubleshooting

| Problem | Fix |
|---|---|
| Page does not open | Is `make ui` still running in Terminal A? |
| Ollama does not scale | `kubectl -n kano-proxy get hpa`: `<unknown>` means metrics are not ready yet; wait 1 min |
| Chat keeps returning 503, or `make status` does not list 3 connected lanes | `kubectl -n kano-proxy rollout restart deploy/tunnel`, then `make status` after 15 s |
| **Send 10 questions at once** is grey | The load test is still running (`make load-stop`), or the last 10 are still answering |
| Some of the 10 failed (`upstream_unavailable`) | Pressed too soon after `make load-stop`; wait 30 s and press again |
| A VM is broken | `multipass stop worker2 && multipass restore --destructive worker2.pre-demo && multipass start worker2` |
| Start over | `make demo-reset` |

Chat without the page (`make ui` running; the key is not printed):

```sh
set -a; . loadtest/secret.env; set +a
curl -s http://localhost:8080/g/demo/openai/v1/chat/completions \
  -H "Authorization: Bearer $KANO_API_KEY" -H 'Content-Type: application/json' \
  -d '{"model":"chat","max_tokens":32,"messages":[{"role":"user","content":"Hello!"}]}'
```
