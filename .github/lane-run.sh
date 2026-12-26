set -eu
cd infra/helm/platform
n=0
grep -oE 'repository: https://[^ ]+' Chart.lock | sort -u | sed 's/repository: //' | while read -r url; do n=$((n+1)); helm repo add "r$n" "$url"; done
helm dependency build
cd ../../cellctl
env -u VIRTUAL_ENV -u UV_PROJECT_ENVIRONMENT uv sync --frozen
export PATH="$PWD/.venv/bin:$PATH"
python -m pytest -q -p no:cacheprovider --tb=short tests/test_platform_chart_headers.py
python -m pytest -q -p no:cacheprovider --tb=short tests
