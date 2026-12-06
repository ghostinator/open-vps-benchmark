#!/bin/sh
# One command for a benchmark run. Runs locally; upload, publication, e-mail and messages each need their own flag.
#   sh scripts/benchmark.sh --accept-impact [--install-tools] [options]      (all options: --help)
# --install-tools installs the measuring tools from your distribution's signed packages (Debian, Ubuntu).
# --install-servers adds nginx, wrk, Redis and PostgreSQL for the extended profile (see scripts/install-servers.sh).
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)

install=0 servers=0 count=$#
while [ "$count" -gt 0 ]; do
  arg=$1; shift; count=$((count - 1))
  case "$arg" in
    --install-tools) install=1 ;;
    --install-servers) servers=1 ;;
    *) set -- "$@" "$arg" ;;
  esac
done

missing=''
for tool in python3 openssl sysbench fio iperf3; do
  command -v "$tool" >/dev/null 2>&1 || missing="$missing $tool"
done
if [ -n "$missing" ]; then
  if [ "$install" = 1 ]; then
    command -v apt-get >/dev/null 2>&1 || { echo "--install-tools supports Debian and Ubuntu. Install:$missing" >&2; exit 1; }
    as_root=''
    [ "$(id -u)" = 0 ] || as_root=sudo
    $as_root apt-get update
    # shellcheck disable=SC2086  # a word list on purpose; noninteractive keeps iperf3 from starting a service
    $as_root env DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends $missing ca-certificates
  else
    echo "Not installed:$missing. Their tests are skipped. To add them: sudo apt-get install$missing (or --install-tools)." >&2
  fi
fi
if [ "$servers" = 1 ]; then /bin/sh "$root/scripts/install-servers.sh"; fi
command -v python3 >/dev/null 2>&1 || { echo 'python3 is required.' >&2; exit 1; }
echo "Open VPS Benchmark $(git -C "$root" rev-parse --short HEAD 2>/dev/null || echo 'unknown version')"
exec python3 -B "$root/client/auto.py" "$@"
