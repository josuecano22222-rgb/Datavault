#!/usr/bin/env bash
# Take one site through its whole life: install the previous version, upgrade, migrate
# twice, back up, restore elsewhere, uninstall, and install again. The data has to be
# identical after every step.
#
# Run in a bench that has Datavault, with a commit of the previous version:
#
#   lifecycle.sh <previous commit> <options for bench new-site...>
#
# It creates the sites lifecycle_site and restored_site, replacing existing ones.
set -euo pipefail

previous="$1"
shift
site_options=("$@")
# "bench restore" takes only the administrator's login from these options.
root_options=()
while [ $# -gt 0 ]; do
	case "$1" in
	--db-root-username | --db-root-password)
		root_options+=("$1" "$2")
		shift
		;;
	esac
	shift
done
here="$(cd "$(dirname "$0")" && pwd)"
bench="$PWD"
data="$(mktemp)"
site=lifecycle_site

step() { printf '\n=== %s\n' "$*"; }
site_data() { (cd sites && ../env/bin/python "$here/site_data.py" "$@"); }
new_site() { bench new-site "${site_options[@]}" --force --admin-password admin "$1"; }

current="$(git -C apps/datavault rev-parse HEAD)"
trap 'git -C "$bench/apps/datavault" checkout -q "$current"' EXIT

step "Install the previous version and create data"
git -C apps/datavault checkout -q "$previous"
new_site "$site"
bench --site "$site" install-app datavault
site_data create "$site"
site_data snapshot "$site" "$data"

step "Upgrade"
git -C apps/datavault checkout -q "$current"
bench --site "$site" migrate
site_data compare "$site" "$data"

step "Migrate again"
bench --site "$site" migrate
site_data compare "$site" "$data"
indexes="$(bench --site "$site" execute datavault.search.indexes.ensure_search_indexes)"
echo "$indexes"
grep -q '"created": \[\]' <<<"$indexes"

step "Back up and restore into another site"
bench --site "$site" backup --backup-path-db "$bench/lifecycle.sql.gz"
new_site restored_site
bench --site restored_site --force restore "$bench/lifecycle.sql.gz" "${root_options[@]}"
bench --site restored_site migrate
site_data compare restored_site "$data"
# A restored site has to accept new data, too.
site_data create restored_site

step "Uninstall and install again"
bench --site "$site" uninstall-app datavault --yes --no-backup
site_data removed "$site"
bench --site "$site" migrate
bench --site "$site" install-app datavault
site_data create "$site"

rm -f "$data" "$bench/lifecycle.sql.gz"
step "Done"
