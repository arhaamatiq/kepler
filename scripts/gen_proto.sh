#!/usr/bin/env bash
# Regenerate gRPC code for the solver (Python) and the backend (Go).
# Needs protoc-gen-go and protoc-gen-go-grpc on PATH; protoc itself comes
# from grpcio-tools in the solver's environment.
set -euo pipefail
cd "$(dirname "$0")/.."

proto=proto/kepler/solver/v1/solver.proto
protoc="solver/.venv/bin/python -m grpc_tools.protoc"

$protoc -I proto/kepler/solver/v1 \
  --python_out=solver/kepler/gen --pyi_out=solver/kepler/gen --grpc_python_out=solver/kepler/gen \
  "$proto"
# grpc_tools emits an absolute import; the stubs live inside the kepler package.
sed -i.bak 's/^import solver_pb2 as/from . import solver_pb2 as/' solver/kepler/gen/solver_pb2_grpc.py
rm solver/kepler/gen/solver_pb2_grpc.py.bak

PATH="$PATH:$(go env GOPATH)/bin" $protoc -I proto \
  --go_out=backend/gen --go_opt=module=github.com/arhaamatiq/kepler/backend/gen \
  --go-grpc_out=backend/gen --go-grpc_opt=module=github.com/arhaamatiq/kepler/backend/gen \
  "$proto"
