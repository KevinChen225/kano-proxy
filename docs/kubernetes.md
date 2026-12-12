# Kubernetes (k3s)

An optional second way to run kano-proxy, next to the docker compose stack in [deployment.md](./deployment.md): the same images on a small k3s cluster, with a local Ollama behind the CLI tunnel, horizontal autoscaling, self-healing across nodes, and Grafana dashboards. It is built for a **demo cluster** — one laptop as the k3s server plus Multipass VMs on the same laptop as agents — and says plainly where that differs from a production cluster (§ Limits). Compose stays the reference self-hosted deployment; nothing here changes the server, the web app or the compose file.

Everything lives in `deploy/k8s/` (manifests, Kustomize), `deploy/ollama/` (a CPU-only Ollama image with the model baked in) and `deploy/cli/` (the `kano-proxy` CLI as an image, for the tunnel). Traffic in this setup goes to a local model only: no subscription account is bound and no paid upstream is called (the cost-safety rule in `.rule`).

## Architecture

```text
                     Traefik Ingress (bundled with k3s, 30 min timeouts)
         /api /openai /anthropic /g /cli/v1 /health  │  everything else
                          ▼                          ▼
              api ×1 (Recreate, server node)    web ×2 (spread over nodes, PDB)
                    │        ▲ WebSocket tunnel (/cli/v1/connect)
                 postgres    │
           (StatefulSet,   tunnel ×1 (kano-proxy CLI + socat, server node)
            server node)     │  3 CLI providers: lane-1, lane-2, lane-3
                             ▼
                  Service ollama → ollama ×1–2 (HPA on CPU, one per worker;
                                   each pod: tag sidecar → Ollama)

  chat-demo (server node, localhost:8081 only) → api   ·   registry:2 (hostNetwork, 10.97.0.1:5000)
  Prometheus + Grafana (namespace monitoring)
```

Two diagrams go into more detail. The first shows the nodes and what runs on each; the second traces one chat request hop by hop.

![Architecture: the server node chen and the two worker VMs, with what runs on each](./assets/k8s-architecture.png)

![Request flow: a chat request from the browser through chat-demo, the api, a lane and the tunnel to an Ollama pod, streamed back the same way](./assets/k8s-request-flow.png)

Two simpler versions, with fewer boxes, suit slides: [`assets/k8s-architecture-simple.png`](./assets/k8s-architecture-simple.png) and [`assets/k8s-flow-simple.png`](./assets/k8s-flow-simple.png). The flow version also shows the branch taken when every lane is busy: each lane refuses with `busy`, and once all three have, kano-proxy answers `503 upstream_unavailable` (an error event inside the stream for a streaming request; [api.md](./api.md) § Errors).

The sources are [`assets/k8s-architecture.drawio`](./assets/k8s-architecture.drawio), [`assets/k8s-request-flow.drawio`](./assets/k8s-request-flow.drawio), [`assets/k8s-architecture-simple.drawio`](./assets/k8s-architecture-simple.drawio) and [`assets/k8s-flow-simple.drawio`](./assets/k8s-flow-simple.drawio). Edit them with the draw.io desktop app, the VS Code extension *Draw.io Integration* or app.diagrams.net. After an edit, export the PNG again, for example `drawio -x -f png -s 1.5 -o docs/assets/k8s-architecture.png docs/assets/k8s-architecture.drawio` (on Linux without a display, prefix `xvfb-run -a`).

| Compose service | Kubernetes object |
|---|---|
| `db` (`postgres:17`, `./data/postgres`) | StatefulSet `db` + headless Service + PVC (`local-path`), pinned to the server node |
| `api` | Deployment `api` (1 replica, `Recreate`) + Service `api:8787` |
| `web` | Deployment `web` (2 replicas, spread, PDB) + Service `web:80` |
| `caddy` | k3s's bundled Traefik + one Ingress with the Caddyfile's path split |
| `.env` | ConfigMap `kano-proxy-config` (non-secret) + Secret `kano-proxy-secrets` (from a gitignored `secret.env`) |
| — | `ollama` Deployment + HPA, `tunnel` Deployment, backup CronJob, NetworkPolicies, monitoring, `chat-demo` page |

**How a request reaches Ollama.** A client calls the model group endpoint `/g/demo/openai/v1` with model `chat`. The group's targets, in order, are `lane-1/qwen2.5:0.5b`, `lane-2/…`, `lane-3/…` (strategy `ordered`, [providers.md](./providers.md) § Model groups). Each target is a CLI provider registered by the in-cluster tunnel; the server sends the request down that provider's WebSocket, and the CLI forwards it to its target `http://ollama:11434/p/<slug>/v1`, which Kubernetes load-balances over the Ollama pods (the Service targets each pod's `tag` sidecar, which passes the request on to Ollama; § Chat demo page). A CLI provider carries at most 4 requests in flight and answers `busy` past that ([cli.md](./cli.md) § Wire protocol), which fails the request over to the next target — so three providers on one Service give 12 concurrent requests (hence the names `lane-1` … `lane-3`: parallel lanes to the same Service, not separate models or machines), and the Ollama pods behind them are what scales. The load test peaks at 8 of them, which keeps every Ollama pod busy and leaves room for the chat page during the demo. It passes when at least 99 % of its requests answer 200 (a k6 threshold in `loadtest/script.js`). Below that k6 exits non-zero, the Job ends Failed without a retry, and `make load` says so. Without the threshold, a run in which every request got 401 still ended the Job as Complete.

## Chat demo page

`chat/` is a small page for showing a request's route live. A chat runs on the left. For every answer, the page draws the hops it took: browser → `chat-demo` → `api` → the CLI provider (`lane-1` … `lane-3`) → tunnel → Service `ollama` → the pod and node that produced it. It also shows the time to the first token and to the end. Beside it is a live list of the Ollama pods by node, with their CPU and the HPA's replica count, so the HPA adding pods and the answers moving onto them show on one screen. The page is in English on a plain white background, whatever the viewer's dark-mode setting. Black marks emphasis, and colour marks only state: green is ready, amber is in transition, red is failed or at the HPA's maximum.

- **Which provider and pod answered.** Each Ollama pod carries a `tag` sidecar (nginx), and the Service targets it. The sidecar proxies to Ollama on loopback and rewrites the reply's `system_fingerprint` (Ollama sends `fp_ollama`) to `<provider>|<pod>@<node>`. kano-proxy passes that field through unchanged in streamed and plain replies alike. Each CLI provider targets its own path, `http://ollama:11434/p/<slug>/v1`, and the sidecar strips the prefix and stamps the slug. The target is CLI state only, never sent to the server ([cli.md](./cli.md)). A response header could not carry any of this: the tunnel forwards no upstream header except `content-type` (`tunnel/mux.rs`), and kano-proxy names the provider in `x-kano-upstream-provider` only on non-stream replies ([api.md](./api.md) § Served upstream headers). Probes still go to Ollama directly. The sidecar pauses in `preStop` like Ollama does, so it keeps answering while the pod leaves the Service.
- **Backend.** `chat-demo` is one file using only the Python standard library. It serves the page and relays chat requests to `api:8787` on the `demo` group with the API key from its own Secret, so the key never reaches the browser. Each answer is capped at 512 tokens (`MAX_TOKENS` in `chat.yaml`). One pod writes about 27 tokens a second, so a full answer takes about 20 s. The cap also leaves most of Ollama's 2048-token context for the conversation. Ordinary questions finish under it. An answer that hits it ends with "(cut off at the length limit)", so a stopped answer does not look like a fault. The other way round, an answer counts as finished only when the stream ends properly (a `finish_reason` and `[DONE]`): a stream that just stops, because a pod or the tunnel went away mid-answer, shows as Failed and is left out of the conversation, instead of passing for a short answer. chat-demo closes such a stream without adding anything to it. Measured: one or even two back-to-back full answers did not scale Ollama (§ Scaling and self-healing). One button, **Send 10 questions at once**, in its own card under the chat, sends ten sample questions in parallel, each as a fresh one-message conversation, to show both ways requests are split. kano-proxy fills the lanes in order, 4 per lane, so the ten go 4 to `lane-1`, 4 to `lane-2` and 2 to `lane-3` (the **Lane** column); the Service spreads them over the Ollama pods (the **Pod @ node** column). The page sends one request to `/api/burst`, and chat-demo's server sends the ten questions to the API at once and streams all ten answers back over that one connection. A browser opens at most 6 HTTP/1.1 connections to one site, and each streaming answer holds one open, so ten questions sent from the page would wait in the browser. HTTP/2 would lift that limit, but browsers speak it only over HTTPS, which the demo does not set up. The server picks the questions from its own list (`/api/burst` takes only a count, 1–10), so the endpoint cannot be used to send arbitrary prompts. Their answers show in **Recent requests** and on the pod cards, not in the conversation, and the button stays disabled until all ten are in. Clicking a row in **Recent requests** opens that question and its answer in the chat card, in place of the conversation, until **Back to chat** (or sending a new message); a row asked in the chat scrolls to it instead. It is also disabled while the load test runs, which holds `lane-1` and `lane-2` (8 of the 12 slots): six of the ten would be turned away. With one Ollama pod all ten answers come from it. The runbook presses it right after the load test, while the two pods the HPA added are still there, but 30 s after `make load-stop`: requests the load test had already sent keep their lane slots until Ollama finishes them, and pressed at once, 3 of the ten were turned away (`upstream_unavailable`) and the rest went 1/2/4 over the lanes. The burst's own CPU then holds both pods: Ollama went back to one pod 145–165 s after the load stopped. Measured three times with two pods (once without a load test, twice 30 s after one): lanes 4/4/2 and pods 5:5 each time, all ten answered in 39–49 s, and `request_logs` showed the same lanes. An earlier `make spread` raised the HPA's minimum to 2 for this step; it was dropped because it was a second way to get two pods, and left on, it stopped the next load test from showing a scale-up. Each pod card counts the answers the page got from it (`answered`). An earlier version had two buttons, one filling `lane-1` and one sending four questions to the pods; one button now shows both. It reads the Ollama pods, their CPU and the HPA from the Kubernetes API through a read-only Role in the namespace.
- **Access.** Laptop only: there is no Ingress or NodePort. `make ui` port-forwards it to `http://localhost:8081` next to the app on `:8080`. The default-deny policy covers it, and its only allowed path out of the ordinary is to the API.
- **Images.** `nginx` and `python` come from Docker Hub, so `make mirror` copies pinned versions into the local registry and the manifests pull them from there. It does the same for `postgres` (pinned to `17.12`, the version the database was created with) and the tunnel's `alpine/socat`. A node that has lost them can then pull them back without the internet (§ Resource budget).

## Constraints from the code

These shape the manifests; each one is a property of the server or the CLI, not a choice made here.

- **The API runs exactly one replica, with the `Recreate` strategy.** The tunnel registry, the TTL caches and the daily sweep live in the process ([rust-server.md](./rust-server.md) § Storage): with two replicas a tunnel connected to one pod is invisible to a request served by the other. Migrations run at start with no lock, so two pods starting together would race. The API is a thin relay; the inference behind it is what needs to scale, and does. OAuth refresh single-flight is a database CAS and would be safe across replicas ([providers.md](./providers.md) § OAuth refresh single-flight) — it is the in-process state that is not.
- **Ollama is reached through the CLI tunnel, not as a custom endpoint.** Custom endpoint URLs must be `https` and may not name a private address, a `*.local` name or loopback (`utils/upstream_url.rs`, [providers.md](./providers.md)) — an in-cluster `http://ollama…svc.cluster.local` is refused by design (it is the SSRF guard). Exposing a local model is exactly what the tunnel is for ([cli.md](./cli.md)).
- **The CLI speaks cleartext HTTP only to loopback** (`normalize_base_url` in `apps/cli/src/api.rs`). The tunnel pod therefore carries a `socat` sidecar listening on `127.0.0.1:8787` and forwarding to `api:8787`; the CLI logs in with `--base-url http://127.0.0.1:8787`. The hop never leaves the pod's network namespace. The CLI's *target* (`http://ollama:11434/p/<slug>/v1`) has no such rule.
- **The CLI state file must stay writable** — the refresh token rotates on every use ([cli.md](./cli.md) § State file). It lives on a small PVC; `login` and `tunnel add` run once with `kubectl exec`.
- **Admin sign-in goes through `http://localhost:8080`.** Google OAuth accepts `http://localhost` redirect URIs but not bare IPs, and the cluster has no public domain. `kubectl port-forward` to Traefik puts the whole app on `localhost:8080`; `APP_URL` and `GOOGLE_REDIRECT_URI` name that origin. Over plain HTTP the session cookie carries no `Secure` flag (`is_secure_request` in `auth/session.rs`), so it works there.

## Layout

```text
deploy/
  ollama/Dockerfile        # CPU-only Ollama with qwen2.5:0.5b baked in (GPU libraries removed)
  cli/Dockerfile           # the kano-proxy CLI, for the tunnel pod
  k8s/
    Makefile               # build, push, render, apply; demo helpers
    cluster/               # registry (hostNetwork on 10.97.0.1:5000), Traefik timeouts, node config examples
    app/                   # namespace, config, secret, db, api, web, ingress, PDB
    ollama/                # ollama Deployment + Service + HPA, image pre-pull DaemonSet, tunnel
    network-policy/        # default-deny ingress + the allowed paths
    backup/                # daily pg_dump CronJob + its PVC
    monitoring/            # kube-prometheus-stack (k3s HelmChart), Grafana admin secret, demo dashboard
    loadtest/              # k6 Job against the model group
    chat/                  # chat page that shows each answer's route (§ Chat demo page)
    README.md              # overview for the fork's visitors: what the demo shows and how to run it
    DEMO.md                # the on-stage runbook
```

`make deploy` renders a gitignored overlay (`deploy/k8s/.build/`) that pins every image to the tag just built (`<kano-proxy-core version>-<git short hash>`, with `-dirty<HHMMSS>` added while the working tree has uncommitted changes, so every such build gets a new tag; never `latest`) and applies it; the tracked manifests carry the `dev` placeholder tag. `make render` renders every kustomization without touching the cluster, a quick check after editing a manifest.

## Cluster setup

### Addresses that survive a network change

k3s defaults its node IP to the interface of the default route — on a laptop, the Wi-Fi address, which changes on every network. Agents would lose the server and the registry would move. Everything in this setup is therefore bound to the Multipass bridge `mpqemubrzone1`, whose host side is `10.97.0.1` and exists only between the laptop and its VMs. Both VMs are created in the same Multipass zone (`zone1`) so they sit on that bridge. The bridge is created by `multipassd`; if k3s starts first at boot it fails and `Restart=always` brings it back once the bridge exists.

Server (`/etc/rancher/k3s/config.yaml`, then `sudo systemctl restart k3s`; template in `deploy/k8s/cluster/k3s-server-config.yaml.example`):

```yaml
node-ip: 10.97.0.1
advertise-address: 10.97.0.1
tls-san:
  - 10.97.0.1
flannel-iface: mpqemubrzone1
```

Changing the node IP of a running single-server cluster is safe with the default SQLite datastore; agents that joined through the old address must join again. Check what the cluster already runs before changing it.

### Registry

The images are built on the laptop and pulled by every node from a plain `registry:2` running as a hostNetwork pod on the server node, bound to `10.97.0.1:5000` only — not to the Wi-Fi interface, because the registry has no authentication and anything that can push to it can choose what the nodes run.

- Docker on the laptop pushes over HTTP to it: `/etc/docker/daemon.json` gets `{"insecure-registries": ["10.97.0.1:5000"]}`, then `sudo systemctl restart docker`.
- Every node (server and agents) pulls over HTTP: `/etc/rancher/k3s/registries.yaml` from `deploy/k8s/cluster/registries.yaml.example`, then restart `k3s` / `k3s-agent`.

### Nodes

1. Label the server node: `kubectl label node <server> kano-proxy.dev/role=server`. The database, API, tunnel, registry and monitoring select it.
2. Create the agents on the bridge, pinned to the server's k3s version (the token is `/var/lib/rancher/k3s/server/node-token` on the server):

   ```sh
   multipass launch 24.04 --name worker2 --cpus 2 --memory 2G --disk 15G --zone zone1
   multipass exec worker2 -- bash -c 'curl -sfL https://get.k3s.io | \
     INSTALL_K3S_VERSION=v1.36.5+k3s1 K3S_URL=https://10.97.0.1:6443 K3S_TOKEN=<node-token> sh -'
   ```

3. Copy `registries.yaml` into each agent and restart `k3s-agent`.
4. Label the agents: `kubectl label node worker1 worker2 kano-proxy.dev/role=worker`. Ollama runs only on them.

### Google OAuth client

Admin sign-in needs a Google OAuth client of type *Web application* with `http://localhost:8080/api/auth/callback` as an authorized redirect URI ([auth.md](./auth.md)). Its id and secret go into `deploy/k8s/app/secret.env`.

## Deploy

```sh
cd deploy/k8s
cp app/secret.env.example app/secret.env               # fill in; gitignored
cp monitoring/grafana.env.example monitoring/grafana.env
make cluster       # registry + Traefik timeouts (the images below are pushed to this registry)
make images        # build + push api, web, cli, ollama (first api build: 10–20 min)
make mirror        # nginx, python, k6, postgres and socat into the local registry (the manifests pull them from there)
make deploy        # app + ollama (+ pre-pull), pinned to the built tag
make policy backup monitoring
make grafana-db    # Grafana's read-only database login for the request panels (§ Monitoring)
make ui            # port-forward the app to http://localhost:8080 and the chat page to :8081 (keep it running)
```

`make ui` reports an error for `:8081` until the chat page is deployed (step 5 below); `:8080` works on its own. The chat page comes last because it needs an API key, and a key exists only after the first sign-in.

The registry runs on the server node, so the VMs do not need to be up for `make images`; start them after the build, which is the most memory-hungry step. `make prune` afterwards drops the build cache (several GB).

### First sign-in, the tunnel and the model group

1. Open `http://localhost:8080`, sign in with Google, accept the usage notice.
2. Sign the tunnel in (two phases, [cli.md](./cli.md) § CLI):

   ```sh
   make tunnel-login                     # prints the authorize URL — open it on localhost:8080
   make tunnel-login CODE=XXXX-XXXX      # the code the authorize page shows
   make tunnel-providers                 # registers lane-1, lane-2, lane-3 → http://ollama:11434/p/lane-N/v1
   ```

   The tunnel container waits until the state file holds a sign-in and providers, then runs `tunnel start`.
3. In the web UI create the model group `demo` with one model `chat` whose targets are `lane-1/qwen2.5:0.5b`, `lane-2/qwen2.5:0.5b`, `lane-3/qwen2.5:0.5b`, in that order.
4. Create an API key on the Access page and put it in `deploy/k8s/loadtest/secret.env` for the load test.
5. Deploy the chat page with the same key:

   ```sh
   cp chat/secret.env.example chat/secret.env           # KANO_API_KEY=<the key from step 4>; gitignored
   make chat                                            # the chat demo page (§ Chat demo page)
   ```

## Scaling and self-healing

- **Ollama HPA:** CPU utilization target 60 % of the request, 1–2 replicas, one per worker (§ Capacity ceiling below gives the measurement behind the maximum). Scale-up waits for a 60 s stabilization window. Scale-down also waits 60 s, then removes one pod per 30 s. Measured under the load test: the HPA asked for the second pod about 80 s after the test started, and it was serving at about 95 s, on the other worker. Going back to 1 takes about 90 s after the load ends. The scale-up window is there because one long chat answer runs a pod at its 2-CPU limit, about 250 % of its 800m request, for a few seconds. metrics-server refreshes a pod's figure only every 15–30 s, so that single burst can read as high for over 30 s. When the maximum was 4, one question with no window scaled Ollama to 4 pods, and with a 30 s window still to 3. `OLLAMA_NUM_PARALLEL=1`, `OLLAMA_CONTEXT_LENGTH=2048` and `OLLAMA_KEEP_ALIVE=-1` keep one pod's memory fixed and make load show up as CPU. Requests are sized from a measurement (~480 MiB with the model loaded right after start, ~700 MiB after two days of use including load tests) so two Ollama pods fit a 2 GB / 2 vCPU worker; Ollama runs on the workers only, because a scale-down ignores a mere scheduling preference and left the last pod on the server, whose memory is the tightest. The Deployment has no `replicas` field: the HPA owns the count, and a value in the manifest would reset it on every `kubectl apply`.
- **Spreading requests over the pods:** the `tag` sidecar closes each connection after its reply (`keepalive_timeout 0` in `ollama/tag.conf.template`). The tunnel reuses its connections to the `ollama` Service, and the Service picks a pod only when a connection opens. With keep-alive, every request stayed on the pod that existed when the load began. Measured before the fix: the HPA added 3 pods, and in the next 3 minutes they served 0 requests while the first pod served 89. With the fix, each request opens a new connection and lands on a pod at random. Opening one inside the cluster costs well under a millisecond. A request is bound to its pod when it is sent, so requests already waiting on a busy pod stay there when the HPA adds one: a burst of chat questions without the load test can scale Ollama to two pods while every answer still comes from the first. The chat page's ten-question button (§ Chat demo page) shows the spreading with the two pods the load test leaves behind.
- **Capacity ceiling:** each worker has 2 vCPUs, and one Ollama pod already uses both, so the HPA stops at one pod per worker (the red max line of the dashboard's replicas chart, and **AT MAX** on the chat page). The same load test, counted as requests finished per 30 s in `request_logs`: 1 pod about 15; 2 pods, one per worker, about 28; 4 pods, two per worker (the earlier maximum), about 13, no better than 1 pod, because two pods on a worker only share its CPUs. k6 with 2 pods: 214 of 214 requests answered, median 7.9 s, p95 16.7 s, 0.79 requests per second. With 4 pods: 111 of 111, median 12.9 s, p95 49 s. A single chat answer does not get faster with more pods: each answer takes the same compute, and scaling raises how many run at once. Adding capacity means adding nodes, which a cluster autoscaler does on a cloud ([§ Limits](#limits-compared-with-a-production-cluster)).
- **Warm pods only:** a startup probe preloads the model (`ollama run <model> ""`), so a pod is Ready only once the model is in memory; the pre-pull DaemonSet keeps the Ollama image on every node so a scaled-out pod does not wait for a pull. The pre-pull container exits on SIGTERM: a bare `sleep` as PID 1 ignores it, which held every VM shutdown (`multipass stop`) for systemd's 90 s stop timeout.
- **Node failure** (measured by stopping the worker that ran the only Ollama pod): the node turns NotReady about 55 s after it stops answering (the controller's node-monitor grace period). `web` and `ollama` tolerate `not-ready`/`unreachable` for 30 s instead of the default 300 s, so the Ollama pod is evicted and recreated about 85 s in, and Ready 6 s later. The web pages and `/health` answered throughout, because the API, database and tunnel are pinned to the server and `web` has a second replica. Chat requests failed for about 2 minutes. Until the node is NotReady, the tunnel still tries the dead pod, and each attempt hung for about 30 s. The first connection refused after that is an `offline` tunnel fault, which benches every provider for 60 s ([cli.md](./cli.md) § Failover semantics). Chat therefore came back when the bench ran out, half a minute after the new pod was Ready. Restarting the tunnel (`kubectl -n kano-proxy rollout restart deploy/tunnel`) reconnects it, and a reconnect clears the bench at once.
- **Pod failure:** a deleted `api` pod is replaced and Ready in about 5 s, a deleted `db-0` in about 13 s with its data intact (PVC). While the API or database is down, the tunnel CLI can exit: it treats any failed token refresh as a revoked sign-in, including a `500`. Kubernetes then restarts it, and the pod's restart count goes up. When only some providers fail that way, the process stays up with the rest, which Kubernetes cannot see. After a reboot this happened when the tunnel started before the API, so the tunnel container now waits until the API answers `/health` before it starts the CLI. `make tunnel-status` lists each provider's state, and `kubectl -n kano-proxy rollout restart deploy/tunnel` reconnects all of them. A chat request sent while the tunnel is reconnecting benches the providers for 60 s, as above.
- **Planned maintenance:** `web` has a PodDisruptionBudget (`minAvailable: 1`) and `RollingUpdate` with `maxUnavailable: 0`. Both `web` and `ollama` also pause in a `preStop` hook (5 s and 10 s), so a pod that is shutting down keeps answering while traffic moves to its replacement. Measured, a rolling update plus rollback of `web` failed 3 of 89 requests without the hook and 0 of 108 with it. With the hook, `kubectl drain` of the node that ran the only Ollama pod lost no chat request, against about 35 s of failures without it. For the rolling-update demo, `make web-v2` sets `web` to a `demo-v2` image (same content) with `kubectl set image` and leaves `.build/web.tag` alone, so the overlay always names the version `make images` built. `kubectl rollout undo` goes back one revision, and `make demo-reset` sets `web` back to the overlay's version in case the undo was skipped.
- **VM snapshots:** each worker has a `pre-demo` snapshot, taken after it joined the cluster. To restore one: `multipass stop worker2 && multipass restore --destructive worker2.pre-demo && multipass start worker2`.

## Monitoring

`kube-prometheus-stack` is installed through k3s's built-in HelmChart controller (no `helm` binary needed), trimmed for a laptop: Alertmanager off, 6 h retention, resource limits, and the control-plane scrapers that k3s does not expose (controller-manager, scheduler, etcd, kube-proxy) disabled. Grafana's admin password comes from a Secret, never the chart default. Grafana is a NodePort (`:30300`).

The **kano-proxy demo** dashboard (provisioned from a ConfigMap) is laid out to be read from across a room or in a screen recording, in three rows. **Cluster Overview:** node readiness (red when a node is NotReady, the server first) and the Ready pods of each service: API, Web (orange when only one of the two is left), PostgreSQL, Tunnel and Ollama. **Horizontal Pod Autoscaling:** a gauge of the CPU the HPA sees (the Ollama pods' average as a share of their request), red past its target; node CPU; current against desired replicas; and the Ready Ollama pods on each node. **Requests:** answers finished per 30 s, with the number of Ollama pods drawn over the bars, and failed requests per 30 s. Each panel is used by a step of the demo runbook ([DEMO.md](../deploy/k8s/DEMO.md)); memory, the time per answer and a success-rate gauge were tried and dropped, because no step of the demo talks about them. Every panel has a one-line description behind its ⓘ. An earlier version had an **AT MAX** light and a bar chart of all kano-proxy pods per node; both were dropped. The light repeated the replicas chart's max line and also lit up with no load whenever the minimum was raised to 2. The bar chart was a snapshot that counted the server's five pods, which never move.

Details. Desired replicas is a dashed line over a thick current line, so both stay visible when they are equal; the HPA's max (red dashes) and min (grey dots) are drawn too, so a change to either bound shows. **HPA CPU vs Target** shows the Ollama load the way the HPA computes it, as a percentage of the 800m request. Its red zone starts at the target (60 %, i.e. 0.48 core) and it ends at the 2-core limit (250 %); the target and the limit are read from kube-state-metrics, not written into the dashboard. The pods-on-each-node chart counts Ready pods only and shows 0 for a node with none: counted by phase, the pods of a stopped worker stay `Running` while they wait to be deleted, so a dead node would keep its count. Each node keeps one colour in both node charts (node CPU and pods on each node).

kano-proxy exports no Prometheus metrics, so the **Requests** panels read its `request_logs` table directly: Grafana has a PostgreSQL data source (uid `kano-db`) that logs in as `grafana_ro`. `make grafana-db` creates that role and the data source. The role may read four columns of `request_logs` (`created_at`, `started_at`, `group_name`, `error_code`; the current panels do not use `started_at`) and nothing else: no user, key or token column, no other table, no writes (`default_transaction_read_only`, at most 3 connections). Each run sets a new random password on the role and in the data source Secret, which Grafana's sidecar loads within seconds; the password is never written to a file. Run it after `make deploy` (the API creates the table) and again after a database restore, because roles are not part of the dumps. The panels count the `demo` group in 30 s buckets and leave out the bucket still filling, so the newest bar is never a partial one that looks like a drop. A request counts as failed when it has an `error_code`, except `client_abort` (the client went away), which counts as neither. Checked against the measurements above: the load test of § Scaling shows 11, 17 and 25 answers per 30 s as the load ramps up, and an outage recorded on 2026-12-07 shows as 25, 28 and 12 failed requests in three buckets, then 0. kano-proxy's own Overview and Logs pages ([admin-ui.md](./admin-ui.md)) show the same requests one by one, including which provider (`lane-1` … `lane-3`) served each.

## Network policy

`network-policy/` denies all ingress in the `kano-proxy` namespace and then allows only: Traefik → `api:8787` and `web:80`; tunnel and load test → `api:8787`; api and backup → `db:5432`; Grafana (namespace `monitoring`) → `db:5432`, as the read-only role of § Monitoring; tunnel → the `tag` sidecar of `ollama` (Service port 11434); `chat-demo` → `api:8787`. Egress stays open (the API reaches Google for sign-in). k3s enforces NetworkPolicy with its bundled kube-router controller.

`make security` shows this for the demo without changing anything. From the `chat-demo` pod it opens a connection to `db:5432`, `ollama:11434` and `api:8787` with a 3 s timeout and prints `BLOCKED` or `allowed` (measured: the first two blocked, the API allowed). It then asks `kubectl auth can-i` what `chat-demo`'s service account may do: list pods yes, delete pods no, get secrets no, from its read-only Role (§ Chat demo page). It runs in about 2 s.

## Backup and restore

A CronJob runs `pg_dump -Fc` daily at 03:00 Asia/Taipei (`spec.timeZone`; without it the schedule follows the server's local clock) into the `db-backups` PVC and keeps the newest 7. `make backup-now` runs one immediately. A run missed while the laptop was off starts when the cluster is back. File names carry the container's clock, which is UTC: `kano-2026-12-11-0102.dump` was written at 09:02 Taipei time.

The PVC is a `local-path` volume on the server's own disk, the same disk as the database. The dumps therefore cover a broken or wrongly edited database, not a lost disk: for that, copy them off the laptop (below).

The database dump is useless without `TOKEN_ENCRYPTION_KEY` (stored credentials are encrypted with it, [auth.md](./auth.md)): keep `secret.env` with the backups.

### Reading the dumps

The backup Job's pods have finished by the time you need a file, so a short-lived pod mounts the PVC read-only. It needs no network, so the network policy does not get in its way:

```sh
kubectl -n kano-proxy apply -f - <<'EOF'
apiVersion: v1
kind: Pod
metadata: { name: restore-helper }
spec:
  nodeSelector: { kano-proxy.dev/role: server }
  restartPolicy: Never
  containers:
    - name: files
      image: 10.97.0.1:5000/library/postgres:17.12
      command: ["sh", "-c", "trap 'exit 0' TERM; sleep infinity & wait"]
      volumeMounts: [{ name: backups, mountPath: /backups, readOnly: true }]
  volumes:
    - { name: backups, persistentVolumeClaim: { claimName: db-backups, readOnly: true } }
EOF
kubectl -n kano-proxy wait --for=condition=Ready pod/restore-helper
kubectl -n kano-proxy exec restore-helper -- ls -lt /backups
kubectl -n kano-proxy cp restore-helper:/backups/kano-YYYY-MM-DD-HHMM.dump ./kano-YYYY-MM-DD-HHMM.dump   # a copy off the cluster
```

`kubectl -n kano-proxy delete pod restore-helper` when done.

### Rehearsing a restore

A dump restored into a scratch database proves it is usable without touching `kano_proxy`, and the app keeps running throughout:

```sh
F=/backups/kano-YYYY-MM-DD-HHMM.dump
kubectl -n kano-proxy exec db-0 -- psql -U kano -d postgres -c "CREATE DATABASE kano_restore_test"
kubectl -n kano-proxy exec restore-helper -- cat "$F" \
  | kubectl -n kano-proxy exec -i db-0 -- pg_restore -U kano -d kano_restore_test --no-owner --exit-on-error
# compare row counts table by table between kano_proxy and kano_restore_test, then:
kubectl -n kano-proxy exec db-0 -- psql -U kano -d postgres -c "DROP DATABASE kano_restore_test"
```

Rehearsed on 2026-12-11 with that morning's dump: the file arrived intact (same SHA-256 as on the PVC) and `pg_restore` finished without an error. All 17 tables had the same row counts as the live database except `request_logs`, which had 233 rows fewer. Those 233 were exactly the requests of a load test run after the dump was taken.

### Restoring for real

This overwrites the live data; it has not been run on this cluster. Stop writes first, restore through the helper pod, then start the API again:

```sh
kubectl -n kano-proxy scale deploy/api --replicas=0
kubectl -n kano-proxy exec restore-helper -- cat /backups/kano-YYYY-MM-DD-HHMM.dump \
  | kubectl -n kano-proxy exec -i db-0 -- sh -c 'pg_restore --clean --if-exists -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
kubectl -n kano-proxy scale deploy/api --replicas=1
kubectl -n kano-proxy rollout restart deploy/tunnel   # its token refreshes failed while the API was down
make -C deploy/k8s grafana-db                         # roles are not in the dumps (§ Monitoring)
```

To restore a copy kept off the cluster, replace the first half of the pipe with `kubectl -n kano-proxy exec -i db-0 -- sh -c '…' < kano-YYYY-MM-DD-HHMM.dump`.

## Resource budget (14 GB laptop)

| | Memory |
|---|---|
| Desktop session, browser, editor | ~5 GB |
| k3s server + system pods | ~1 GB |
| Prometheus + Grafana + exporters | ~1.5 GB |
| db, api, web, tunnel, registry | ~0.5 GB |
| 2 worker VMs (2 GB each) | 4 GB |

Disk: the build peaks at roughly 22–28 GB (Rust build cache, the upstream Ollama image used only during the build, the registry, the server's image store, two VM disks) and settles near 17–20 GB after `make prune`.

Keep the server's disk below 85 %. Above that, the kubelet's image garbage collection deletes every image no running pod uses, every five minutes. Right after a reboot, before pods have started, that includes `pause`, which every pod sandbox needs, and the images of postgres, Grafana, Traefik and the registry itself. Observed after an offline reboot at 86–87 %: `pause` was gone, so no pod on the server could start until the network came back and it could be pulled again. The images built here and the ones `make mirror` copies (nginx, python, k6, postgres, socat) are safe in the local registry. Everything else pulled from Docker Hub or quay.io (`pause`, Grafana, Traefik, the registry itself) needs the internet to come back.

## Exposure on the local network

Traefik's ports 80/443 and NodePorts (Grafana `:30300`) listen on every node address, including the laptop's Wi-Fi address. The app still requires Google sign-in or an API key, and Grafana its admin password. The registry is the one unauthenticated service, which is why it binds the bridge address only.

## Limits compared with a production cluster

| Here | In production | Why here |
|---|---|---|
| All nodes are VMs on one laptop | Separate machines or cloud VMs | Hardware; node failure is simulated by stopping a VM |
| One control-plane node, also running the database | Three control-plane nodes; a managed database or a replicated operator (e.g. CloudNativePG) | Resources; the daily dump is the safety net, once a copy is kept off the laptop (§ Backup and restore) |
| HTTP registry, no TLS anywhere | A TLS registry (Harbor, a cloud registry); cert-manager certificates | No public domain to issue certificates for |
| Secret generated from a local gitignored file | Sealed Secrets, External Secrets, Vault | Single-operator demo |
| `socat` so the CLI can use HTTP on loopback | TLS inside the cluster | The CLI allows cleartext only to loopback; the hop stays inside the pod |
| Tunnel and server in the same cluster | The API calling an inference Service directly | The server's SSRF guard forbids private endpoints; the tunnel is the supported path |
| CPU inference, HPA on CPU | GPU node pools; scaling on queue depth or tokens/s (KEDA, custom metrics) | One GPU cannot show scaling or failover; neither the server nor Ollama exports such metrics |
| One Ollama replica at rest: losing its node stops chat for about 2 minutes (§ Scaling and self-healing) | At least two replicas on separate failure domains, so a lost node costs capacity rather than service | Memory: every Ollama pod holds its own copy of the model, and each worker has 2 GB |
| `make deploy` by hand | CI builds images, GitOps (Argo CD, Flux) deploys | Resources; nothing is pushed to a remote |
| Metrics only | Metrics, centralized logs and traces (Loki, Tempo) | Memory budget |
| Sign-in through a localhost port-forward | A real domain with HTTPS | Google OAuth refuses IP redirect URIs |
| The server node keeps the laptop's hostname, `chen` | Nodes named for their role when installed (`cp-1`, `worker-1`), or names a cloud generates, with the role read from labels | k3s names a node after its hostname. The local-path PVs (database, tunnel state, backups) are bound to that name, and a PV's node affinity cannot change, so a rename would mean migrating them |

Not done on purpose: more than one API replica (needs the in-process state moved out of the server), cluster autoscaling (needs a cloud provider), distributed storage (the server node already is the single point of failure as the only control plane).

## Teardown

```sh
# in deploy/k8s/
make undeploy                          # the workloads in kano-proxy, and monitoring; keeps the PVC data
kubectl delete namespace kano-proxy    # the rest of the namespace (ConfigMaps, Secrets, chat-demo's account), and the database volume
kubectl delete clusterrole,clusterrolebinding kano-proxy-chat-demo-nodes   # chat-demo's cluster-wide read access to nodes
kubectl delete -k cluster              # the registry and the Traefik timeouts; the images stay in /var/lib/kano-registry on the server
multipass delete --purge worker1 worker2
```
