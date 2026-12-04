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
