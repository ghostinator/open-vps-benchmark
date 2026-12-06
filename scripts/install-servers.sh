#!/bin/sh
# Installs what the extended profile needs for its server tests (nginx, wrk, Redis, PostgreSQL) on Debian or Ubuntu
# without touching services you already run. Called by `benchmark.sh --install-servers`. Packages come from your
# distribution's signed repositories, unpinned.
#   * only missing software is installed; an existing nginx, Redis or PostgreSQL is left exactly as it is
#   * new services are kept from starting during the install, then stopped and disabled, so nothing new listens
#   * no PostgreSQL cluster is created
set -eu
command -v apt-get >/dev/null 2>&1 || { echo '--install-servers supports Debian and Ubuntu only.' >&2; exit 1; }
as_root=''
[ "$(id -u)" = 0 ] || as_root=sudo

want='' new_units=''
{ [ -x /usr/sbin/nginx ] || command -v nginx >/dev/null 2>&1; } || { want="$want nginx-light"; new_units="$new_units nginx"; }
command -v wrk >/dev/null 2>&1 || want="$want wrk"
command -v redis-server >/dev/null 2>&1 || { want="$want redis-server"; new_units="$new_units redis-server"; }
command -v redis-benchmark >/dev/null 2>&1 || want="$want redis-tools"
ls /usr/lib/postgresql/*/bin/postgres >/dev/null 2>&1 || { want="$want postgresql"; new_units="$new_units postgresql"; }
if [ -z "$want" ]; then echo 'The server software is already installed.'; exit 0; fi

echo "Installing:$want"
echo 'New services stay stopped and disabled, and no database cluster is created. To remove them later:'
echo "  sudo apt-get remove$want"

policy=/usr/sbin/policy-rc.d dropin_dir=/etc/postgresql-common/createcluster.d dropin=/etc/postgresql-common/createcluster.d/ovb-no-cluster.conf
made_policy=0 made_dir=0
cleanup() {
  [ "$made_policy" = 1 ] && $as_root rm -f "$policy"
  $as_root rm -f "$dropin"
  [ "$made_dir" = 1 ] && $as_root rmdir "$dropin_dir" 2>/dev/null
  return 0
}
trap cleanup EXIT
trap 'exit 1' INT TERM

# Debian starts a service as soon as its package is installed unless policy-rc.d says no (exit 101).
if [ ! -e "$policy" ]; then
  printf '#!/bin/sh\nexit 101\n' | $as_root tee "$policy" >/dev/null
  $as_root chmod 755 "$policy"
  made_policy=1
fi
case "$want" in *postgresql*)
  if [ ! -d "$dropin_dir" ]; then $as_root mkdir -p "$dropin_dir"; made_dir=1; fi
  echo 'create_main_cluster = false' | $as_root tee "$dropin" >/dev/null ;;
esac

$as_root apt-get update
# shellcheck disable=SC2086  # a word list on purpose
$as_root env DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends $want

# Packages enable their service for the next boot: undo that for the services this script added, and only those.
if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
  for unit in $new_units; do $as_root systemctl disable --now "$unit" >/dev/null 2>&1 || true; done
fi
echo 'Done. Run the extended profile with --disk-dir to include the server tests.'
