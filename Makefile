# Everything runs from the solver's uv environment.
PY := cd solver && uv run python
TIERS ?= S M
SEEDS ?= 1000 1001 1002

.PHONY: setup data test gate bench figures reproduce

setup:
	git submodule update --init
	cd solver && uv sync --extra data --extra bench --extra dev

# Source scenarios are committed under scenarios/data. This rebuilds any that
# are missing: tier S streams from Hugging Face in minutes, the generated
# tiers take hours of Orekit time.
data:
	$(PY) -m kepler.scenarios --tier $(TIERS)

test:
	cd solver && uv run ruff check . && uv run pytest -q -m "not slow"

gate:
	$(PY) -m kepler.bench.gate

# Held-out results: one disruption at a time, then rolling episodes.
bench:
	$(PY) -m kepler.bench.single_shot --split heldout --tier $(TIERS) --seeds $(SEEDS) \
		--out ../results/heldout/single_shot.jsonl
	$(PY) -m kepler.bench.rolling --split heldout --tier $(TIERS) --seeds $(SEEDS) \
		--out ../results/heldout/rolling.jsonl
	$(PY) -m kepler.bench.summarise ../results/heldout/single_shot.jsonl --by tier

figures:
	$(PY) -m kepler.bench.plots ../results/heldout/single_shot.jsonl --out ../docs/img

reproduce: setup data test bench figures

.PHONY: proto
proto:
	./scripts/gen_proto.sh

# The whole stack on a local Kubernetes cluster (kind).
.PHONY: images k8s-up k8s-smoke k8s-down
images:
	docker compose build solver backend console

k8s-up: images
	kind get clusters | grep -qx kepler || kind create cluster --name kepler
	kind load docker-image --name kepler kepler/solver:dev kepler/backend:dev kepler/console:dev
	kubectl --context kind-kepler apply -k deploy/k8s/overlays/kind
	kubectl --context kind-kepler -n kepler rollout status statefulset/backend --timeout=600s

k8s-smoke:
	./scripts/k8s_smoke.sh

k8s-down:
	kind delete cluster --name kepler

# Reliability runs against real Kafka and Postgres (docker compose up -d postgres kafka).
.PHONY: integration chaos burst
integration:
	cd backend && go test -race -tags integration -timeout 10m ./...

# About 20 minutes: 1,000 SIGKILLs and broker restarts under a stream of events.
chaos:
	cd backend && go build -o bin/kepler ./cmd/kepler && \
		go run ./cmd/chaos -out ../results/chaos/exactly_once.json

# Ten minutes at ten events a second against a freshly started stack.
burst:
	cd backend && go run ./cmd/burst -out ../results/burst/recovery.json

# The operator assistant. agent-up needs ANTHROPIC_API_KEY and
# AGENTGATE_JUDGE_API_KEY in .env; agent-eval calls the model a few hundred
# times against a freshly started stack.
.PHONY: golden agent-up agent-eval
AGENT := docker compose -f docker-compose.yml -f docker-compose.agent.yml
SET ?= heldout

golden:
	$(PY) -m kepler.bench.golden --out ../evals/agent

agent-up:
	$(AGENT) up -d --build

agent-eval:
	cd backend && go run ./cmd/agenteval -set ../evals/agent/$(SET).jsonl \
		-out ../results/agent/$(SET).json
