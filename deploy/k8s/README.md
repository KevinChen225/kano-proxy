# Kano Proxy on Kubernetes (k3s)

A school project that runs [Kano Proxy](../../README.md) on a small Kubernetes cluster and uses it to show what Kubernetes does: autoscaling, load balancing, self-healing, rolling updates and isolation, watched live in Grafana and on a chat page.

The cluster is one laptop and two virtual machines on that laptop. The AI model is a small local one (Ollama, `qwen2.5:0.5b`, CPU only), so the demo costs nothing and needs no subscription account. Kano Proxy itself is unchanged: the same server and web app images as the docker compose setup, plus Kubernetes manifests around them.

![Architecture: the laptop runs the control plane and kano-proxy; two VMs run the Ollama pods](../../docs/assets/k8s-architecture-simple.png)

## What the demo shows

| Kubernetes feature | What happens | Measured |
|---|---|---|
| Autoscaling (HPA) | A k6 load test drives Ollama's CPU up and the HPA adds a second pod on the other VM | 1 → 2 pods about 70 s after the load starts; answers per 30 s went from ~15 to ~28 |
| Load balancing (Service) | 10 questions sent at once spread over the two Ollama pods | about half on each pod |
| Self-healing | Stopping the VM that runs Ollama moves the pod to the other VM | new pod serving after about 1.5 min |
| Scale-down | After the load stops, the HPA goes back to one pod | about 1.5 min after the CPU drops |
| Planned maintenance, rolling update | `kubectl drain` and a new web version move pods one at a time (PDB) | no failed requests |
| Isolation | NetworkPolicy blocks the chat page from the database; RBAC lets it read pods but not delete them | checked by `make security` |
| Monitoring | Prometheus and a Grafana dashboard read from top to bottom: load → reaction → result → failures | |

The step-by-step script for presenting it is [DEMO.md](./DEMO.md).

## The cluster

| Node | Machine | Runs |
|---|---|---|
| `chen` (server, control plane) | the laptop: 8 cores, 14 GB | k3s, kano-proxy api, PostgreSQL, the tunnel, the chat page, monitoring |
| `worker1`, `worker2` | Multipass VMs: 2 vCPU, 2 GB each | Ollama (1–2 pods, at most one per VM) |

The two web pods are spread over the nodes, so losing one node leaves one serving.

All three nodes talk over the Multipass virtual network (`10.97.0.0/24`), so the cluster keeps working when the laptop changes Wi-Fi or goes offline. Images come from a registry on the laptop.

A request goes browser → chat page → kano-proxy api → one of three lanes → CLI tunnel → `ollama` Service → an Ollama pod, and the answer streams back the same way:

![Request flow from the browser to an Ollama pod](../../docs/assets/k8s-flow-simple.png)

## Run it

You need a k3s server, Multipass with two worker VMs joined to it, and Docker. Setting those up is in [docs/kubernetes.md § Cluster setup](../../docs/kubernetes.md#cluster-setup). Then, in this folder:

```sh
cp app/secret.env.example app/secret.env                # fill in; gitignored
cp monitoring/grafana.env.example monitoring/grafana.env
make cluster          # local registry and Traefik timeouts
make images           # build and push the api, web, cli and ollama images
make mirror           # copy the third-party images into the local registry
make deploy           # kano-proxy and Ollama
make policy backup monitoring
make grafana-db       # read-only database login for Grafana
make ui               # http://localhost:8080 (admin) and :8081 (chat page); keep it running
```

Then sign in, connect the tunnel, create the `demo` model group and an API key, and deploy the chat page with `make chat`, as [docs/kubernetes.md § First sign-in](../../docs/kubernetes.md#first-sign-in-the-tunnel-and-the-model-group) describes. `make help` lists every target.

## Files

| Path | Contents |
|---|---|
| `app/` | namespace, config, secrets, PostgreSQL, api, web, Ingress, PDB |
| `ollama/` | Ollama Deployment, Service and HPA; image pre-pull; the CLI tunnel |
| `network-policy/` | deny all ingress, then allow only the paths needed |
| `backup/` | daily `pg_dump` CronJob |
| `monitoring/` | Prometheus and Grafana, and the demo dashboard |
| `loadtest/` | the k6 load test |
| `chat/` | the chat page that draws each answer's route |
| `cluster/` | registry, Traefik settings, node config examples |
| `../ollama/`, `../cli/` | Dockerfiles for the Ollama and tunnel images |

## How it differs from a production cluster

This is a demo on one laptop, and some choices follow from that: every node is on one machine, there is one control plane, the registry and the cluster use HTTP, and Ollama scales on CPU rather than queue length. [docs/kubernetes.md § Limits](../../docs/kubernetes.md#limits-compared-with-a-production-cluster) lists each difference and what production would do instead.

k3s is a certified Kubernetes distribution: the manifests use standard Kubernetes objects. With a single server, k3s keeps the cluster state in SQLite instead of etcd; production clusters usually run three etcd members, or a managed control plane.

## More

- [docs/kubernetes.md](../../docs/kubernetes.md): the full design, measurements, backups and troubleshooting
- [DEMO.md](./DEMO.md): the demo runbook

Kano Proxy is by [yufeng-kano](https://github.com/yufeng-kano/kano-proxy), under the [MIT License](../../LICENSE). This Kubernetes setup is added on top of it in this fork.
