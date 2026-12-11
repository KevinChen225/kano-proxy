# kano-proxy on k3s (docs/kubernetes.md). Run from deploy/k8s/.
# Images are built on this machine and pushed to the registry on the Multipass bridge;
# nothing is pushed to any remote.

ROOT      := ../..
REGISTRY  ?= 10.97.0.1:5000
NS        := kano-proxy
VERSION   := $(shell grep -m1 '^version' $(ROOT)/apps/api/crates/kano-proxy-core/Cargo.toml | cut -d'"' -f2)
GIT       := $(shell git -C $(ROOT) rev-parse --short HEAD)
DIRTY     := $(shell git -C $(ROOT) status --porcelain | grep -q . && echo "-dirty$$(date +%H%M%S)")
TAG       ?= $(VERSION)-$(GIT)$(DIRTY)
IMAGES    := api web cli ollama
BUILD     := .build

export KUBECONFIG ?= $(HOME)/.kube/config
KUBECTL   ?= kubectl
DOCKER    ?= docker
TUNNEL    := $(KUBECTL) -n $(NS) exec deploy/tunnel -c tunnel --
CLI       := kano-proxy --state /state/state.json --no-tui
WORKERS   ?= worker1 worker2

.PHONY: help images mirror chat prune cluster overlay deploy policy backup monitoring grafana-db render undeploy \
        ui tunnel-login tunnel-providers tunnel-status load load-stop backup-now \
        status watch web-v2 demo-reset security

help:
	@echo "images | image-<api|web|cli|ollama> [TAG=..] | prune"
	@echo "mirror | cluster | deploy | policy | backup | monitoring | grafana-db | chat | render | undeploy"
	@echo "ui | tunnel-login [CODE=..] | tunnel-providers | tunnel-status"
	@echo "load | load-stop | backup-now | status | watch | web-v2 | demo-reset | security"
	@echo "TAG=$(TAG)"

# ---- images -------------------------------------------------------------------------
images: $(addprefix image-,$(IMAGES))

image-%:
	@mkdir -p $(BUILD)
	$(DOCKER) build -f $(ROOT)/deploy/$*/Dockerfile -t $(REGISTRY)/kano-proxy-$*:$(TAG) $(ROOT)
	$(DOCKER) push $(REGISTRY)/kano-proxy-$*:$(TAG)
	@echo $(TAG) > $(BUILD)/$*.tag
	@echo "pushed $(REGISTRY)/kano-proxy-$*:$(TAG)"

# Third-party images the manifests pull from the local registry instead of Docker Hub, so a
# node that lost them (image GC) gets them back without the internet. Pinned versions.
MIRROR    := nginx:1.28-alpine python:3.13-alpine grafana/k6:1.8.3 postgres:17.12 alpine/socat:1.8.1.3

mirror:
	for i in $(MIRROR); do \
	  $(DOCKER) pull $$i && $(DOCKER) tag $$i $(REGISTRY)/library/$$i && $(DOCKER) push $(REGISTRY)/library/$$i || exit 1; \
	done

# Drops the build cache and dangling images (several GB after the Rust builds).
prune:
	$(DOCKER) builder prune -f
	$(DOCKER) image prune -f

# ---- apply --------------------------------------------------------------------------
cluster:
	$(KUBECTL) apply -k cluster

# A gitignored overlay pinning each image to the tag it was last built with.
overlay:
	@mkdir -p $(BUILD)
	@{ \
	  echo "apiVersion: kustomize.config.k8s.io/v1beta1"; \
	  echo "kind: Kustomization"; \
	  echo "resources: [../app, ../ollama]"; \
	  echo "images:"; \
	  for i in $(IMAGES); do \
	    t=$$(cat $(BUILD)/$$i.tag 2>/dev/null || echo dev); \
	    echo "  - name: $(REGISTRY)/kano-proxy-$$i"; \
	    echo "    newTag: \"$$t\""; \
	  done; \
	} > $(BUILD)/kustomization.yaml

deploy: overlay
	$(KUBECTL) apply -k $(BUILD)

policy:
	$(KUBECTL) apply -k network-policy

backup:
	$(KUBECTL) apply -k backup

monitoring:
	$(KUBECTL) apply -k monitoring

# Grafana's read-only login to the database, for the dashboard's request panels
# (docs/kubernetes.md § Monitoring). Each run sets a new random password on the role and in
# the datasource Secret that Grafana's sidecar loads; nothing is written to a file. The role
# may read four columns of request_logs and nothing else. Run after `make deploy` (the API
# creates the table) and again after a database restore (roles are not in the dumps).
grafana-db:
	@pw=$$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n'); \
	db=$$($(KUBECTL) -n $(NS) get cm kano-proxy-config -o jsonpath='{.data.POSTGRES_DB}'); \
	printf '%s\n' \
	  "SELECT 'CREATE ROLE grafana_ro' WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'grafana_ro')\gexec" \
	  "ALTER ROLE grafana_ro WITH LOGIN PASSWORD '$$pw' CONNECTION LIMIT 3;" \
	  "ALTER ROLE grafana_ro SET default_transaction_read_only = on;" \
	  "GRANT CONNECT ON DATABASE $$db TO grafana_ro;" \
	  "GRANT USAGE ON SCHEMA public TO grafana_ro;" \
	  "REVOKE ALL ON request_logs FROM grafana_ro;" \
	  "GRANT SELECT (created_at, started_at, group_name, error_code) ON request_logs TO grafana_ro;" \
	| $(KUBECTL) -n $(NS) exec -i db-0 -c postgres -- sh -c 'psql -q -v ON_ERROR_STOP=1 -U "$$POSTGRES_USER" -d "$$POSTGRES_DB"' \
	&& printf '%s\n' \
	  "apiVersion: 1" \
	  "datasources:" \
	  "  - name: kano-proxy DB" \
	  "    type: grafana-postgresql-datasource" \
	  "    uid: kano-db" \
	  "    url: db.$(NS).svc.cluster.local:5432" \
	  "    user: grafana_ro" \
	  "    editable: false" \
	  "    jsonData: { database: $$db, sslmode: disable, postgresVersion: 1700, maxOpenConns: 2 }" \
	  "    secureJsonData: { password: $$pw }" \
	| $(KUBECTL) -n monitoring create secret generic grafana-db-datasource --from-file=kano-db.yaml=/dev/stdin --dry-run=client -o yaml \
	| $(KUBECTL) label --local -f - grafana_datasource=1 -o yaml \
	| $(KUBECTL) apply -f - \
	&& echo "grafana_ro: new password set; Grafana reloads the datasource within a few seconds"

# The chat page that shows each answer's route; needs `make mirror` and chat/secret.env, an
# API key created after the first sign-in (docs/kubernetes.md § First sign-in).
chat:
	$(KUBECTL) apply -k chat
	$(KUBECTL) -n $(NS) rollout status deploy/chat-demo --timeout=120s

# Renders every kustomization without touching the cluster.
render: overlay
	@for d in cluster $(BUILD) network-policy backup monitoring loadtest chat; do \
	  echo "--- $$d"; $(KUBECTL) kustomize $$d > /dev/null && echo ok || exit 1; \
	done

# Takes the workloads down and keeps every PVC (database, backups, tunnel state).
undeploy:
	-$(KUBECTL) -n $(NS) delete deploy,sts,ds,svc,ingress,hpa,cronjob,job,pdb,networkpolicy --all
	-$(KUBECTL) delete -k monitoring

# ---- access -------------------------------------------------------------------------
# The whole app on http://localhost:8080 (sign-in needs this origin) and the chat page on
# http://localhost:8081 (docs/kubernetes.md § Chat demo page). Keep it running.
ui:
	@echo "kano-proxy: http://localhost:8080   chat page: http://localhost:8081   (Ctrl+C stops both)"
	@$(KUBECTL) -n $(NS) port-forward svc/chat-demo 8081:80 & pf=$$!; \
	trap 'kill $$pf 2>/dev/null' EXIT INT TERM; \
	$(KUBECTL) -n kube-system port-forward svc/traefik 8080:80

# ---- tunnel (one-time setup; docs/kubernetes.md § First sign-in) -----------------------
tunnel-login:
ifdef CODE
	$(TUNNEL) $(CLI) login --auth-code $(CODE)
else
	$(TUNNEL) $(CLI) login --base-url http://127.0.0.1:8787 --device-name k8s-tunnel
endif

tunnel-providers:
	for i in 1 2 3; do \
	  $(TUNNEL) $(CLI) tunnel add --slug lane-$$i --format openai --target http://ollama:11434/p/lane-$$i/v1 || exit 1; \
	done
	$(KUBECTL) -n $(NS) rollout restart deploy/tunnel

tunnel-status:
	$(TUNNEL) kano-proxy --state /state/state.json status

# ---- demo ---------------------------------------------------------------------------
load:
	-$(KUBECTL) -n $(NS) delete job loadtest --ignore-not-found
	$(KUBECTL) apply -k loadtest
	$(KUBECTL) -n $(NS) wait --for=condition=Ready pod -l app.kubernetes.io/name=loadtest --timeout=120s
	$(KUBECTL) -n $(NS) logs -f job/loadtest
	@if ! $(KUBECTL) -n $(NS) get job loadtest >/dev/null 2>&1; then echo "load test stopped (make load-stop)"; \
	elif $(KUBECTL) -n $(NS) wait --for=condition=complete --timeout=30s job/loadtest >/dev/null 2>&1; then \
	  echo "load test passed (at least 99% of requests answered 200)"; \
	else echo "load test FAILED: see the thresholds line in the summary above"; exit 1; fi

load-stop:
	$(KUBECTL) -n $(NS) delete job loadtest --ignore-not-found

backup-now:
	$(KUBECTL) -n $(NS) create job --from=cronjob/db-backup db-backup-$$(date +%Y%m%d%H%M%S)

# Read-only demo of the namespace's isolation: which Services the chat-demo pod can connect
# to (NetworkPolicy), and what its service account may do (RBAC). The probe exits 3 when the
# connection is refused or times out; any other failure is reported as an error.
PROBE := import socket,sys; h,p=sys.argv[1].split(':'); s=socket.socket(); s.settimeout(3); sys.exit(0 if s.connect_ex((h,int(p)))==0 else 3)

security:
	@$(KUBECTL) -n $(NS) get deploy chat-demo >/dev/null
	@echo "From the chat-demo pod (NetworkPolicy):"
	@for t in db:5432 ollama:11434 api:8787; do \
	  $(KUBECTL) -n $(NS) exec deploy/chat-demo -- python3 -c "$(PROBE)" $$t >/dev/null 2>&1; \
	  case $$? in 0) r=allowed;; 3) r=BLOCKED;; *) r="error (could not run the check)";; esac; \
	  printf '  %-15s%s\n' $$t "$$r"; \
	done
	@echo "What chat-demo's account may do (RBAC):"
	@for v in "list pods" "delete pods" "get secrets"; do \
	  printf '  %-15s%s\n' "$$v" "$$($(KUBECTL) auth can-i $$v -n $(NS) --as=system:serviceaccount:$(NS):chat-demo 2>/dev/null)"; \
	done

# Nodes, pods, the HPA and each tunnel lane: the pre-demo check in one command.
status:
	$(KUBECTL) get nodes -o wide
	$(KUBECTL) -n $(NS) get pods -o wide
	$(KUBECTL) -n $(NS) get hpa
	@$(MAKE) --no-print-directory tunnel-status

watch:
	$(KUBECTL) -n $(NS) get pods -o wide -w

# Runbook step 8: roll web to a "new version" (same content, tag demo-v2) without touching
# .build/web.tag, so `make deploy` and `make demo-reset` keep the version `make images` built.
web-v2:
	$(DOCKER) build -f $(ROOT)/deploy/web/Dockerfile -t $(REGISTRY)/kano-proxy-web:demo-v2 $(ROOT)
	$(DOCKER) push $(REGISTRY)/kano-proxy-web:demo-v2
	$(KUBECTL) -n $(NS) set image deploy/web web=$(REGISTRY)/kano-proxy-web:demo-v2

# Back to the starting point after a rehearsal: no load, workers up and schedulable,
# Ollama at one replica, and web on the version the overlay pins (in case step 8's
# `rollout undo` was skipped; a no-op otherwise).
demo-reset: load-stop
	-for w in $(WORKERS); do multipass start $$w; done
	-$(KUBECTL) uncordon $(WORKERS)
	$(KUBECTL) -n $(NS) scale deploy/ollama --replicas=1
	$(KUBECTL) -n $(NS) set image deploy/web web=$(REGISTRY)/kano-proxy-web:$$(cat $(BUILD)/web.tag)
	$(KUBECTL) get nodes
