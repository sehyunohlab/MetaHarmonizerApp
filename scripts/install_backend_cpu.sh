#!/usr/bin/env bash
# Install backend Python dependencies on Linux CI runners using the exact
# hash-pinned CPU-only PyTorch wheel declared in backend/Dockerfile.
#
# Avoids downloading ~3.3 GiB of unused NVIDIA CUDA/Triton packages on CPU-only
# GitHub Actions runners and keeps CI aligned with the production image.
# Pass --print-wheel to print the resolved wheel URL without installing.
set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo_root="$(cd "${script_dir}/.." && pwd)"
dockerfile="${repo_root}/backend/Dockerfile"
requirements="${repo_root}/backend/requirements.txt"

arch="$(uname -m)"
case "$arch" in
  x86_64|amd64) target_arch="amd64" ;;
  aarch64|arm64) target_arch="arm64" ;;
  *)
    echo "Unsupported CPU architecture for pinned PyTorch wheel: $arch" >&2
    exit 1
    ;;
esac

torch_wheel="$(
  python3 - "$dockerfile" "$requirements" "$target_arch" <<'PY'
import re, sys
from pathlib import Path

dockerfile = Path(sys.argv[1]).read_text(encoding="utf-8")
requirements = Path(sys.argv[2]).read_text(encoding="utf-8")
arch = sys.argv[3]

ver_match = re.search(r"^ARG\s+TORCH_VERSION=([0-9A-Za-z._-]+)\s*$", dockerfile, re.M)
if not ver_match:
    sys.exit("Could not find ARG TORCH_VERSION in backend/Dockerfile")
torch_version = ver_match.group(1)

req_lines = {line.strip() for line in requirements.splitlines()}
if f"torch>={torch_version}" not in req_lines:
    sys.exit(
        f"backend/requirements.txt does not contain torch>={torch_version} matching backend/Dockerfile"
    )

arch_match = re.search(
    rf"{re.escape(arch)}\)\s*\\\s*\n\s*torch_wheel=\"([^\"]+)\"",
    dockerfile,
)
if not arch_match:
    sys.exit(f"Could not find {arch} torch_wheel URL in backend/Dockerfile")

print(arch_match.group(1).replace("${TORCH_VERSION}", torch_version))
PY
)"

if [[ "${1:-}" == "--print-wheel" ]]; then
  printf '%s\n' "$torch_wheel"
  exit 0
fi

cd "${repo_root}/backend"
python -m pip install --upgrade pip
pip install "$torch_wheel"
pip install -r requirements.txt
pip check
