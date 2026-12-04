# Build from the repository root: docker build -f solver/Dockerfile .
FROM python:3.12-slim AS base
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONUNBUFFERED=1
WORKDIR /app

# Dependencies first, so code changes do not reinstall them.
COPY solver/pyproject.toml solver/uv.lock solver/
RUN cd solver && uv sync --frozen --no-dev --no-install-project

# EOS-Bench's constraint model is the referee every plan is replayed through.
COPY third_party/eos-bench/schedulers third_party/eos-bench/schedulers
COPY third_party/eos-bench/algorithms third_party/eos-bench/algorithms
COPY scenarios scenarios
COPY solver/kepler solver/kepler
RUN cd solver && uv sync --frozen --no-dev

# Plan the demo scenario at build time; it takes about a minute and would
# otherwise delay the first request after every restart.
ARG DEMO_SCENARIO=s20_dist1-t096h-12h-1000
ENV KEPLER_SCENARIO=${DEMO_SCENARIO}
RUN solver/.venv/bin/python -c "import os; from kepler import service; service.initial(os.environ['KEPLER_SCENARIO'])"

RUN useradd --system --uid 10001 kepler && chown -R kepler /app/data
USER kepler
EXPOSE 50051 9102
ENTRYPOINT ["/app/solver/.venv/bin/python", "-m", "kepler.server"]
CMD ["--port", "50051", "--metrics-port", "9102"]
