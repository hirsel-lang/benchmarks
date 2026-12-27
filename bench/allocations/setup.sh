# setup.sh WORKLOAD SETUP HIRSEL COMMIT: builds the drivers, one against the pinned UI packages.
set -euo pipefail
workload=$1 setup=$2 hirsel=$3 commit=$4
export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null
cd "$setup"

hot() {
	cp -R "$workload/hot" hot-source
	(cd hot-source && "$hirsel" build . --release -o "$setup/hot") >&2
}

grid() {
	git init -q ui
	git -C ui fetch -q --depth 1 https://github.com/hirsel-lang/ui "$commit"
	git -C ui checkout -q --detach FETCH_HEAD
	cp -R "$workload/grid_edits" ui/examples/grid_edits
	sed -i 's|"examples/control_grid", |&"examples/grid_edits", |' ui/hirsel.hdata
	(
		cd ui
		"$hirsel" lock . --package-store "$PWD/.packages"
		"$hirsel" build examples/grid_edits --release --package-store "$PWD/.packages" -o "$setup/grid"
	) >&2
}

jobs=()
for part in hot grid; do
	(set -e; "$part") &
	jobs+=($!)
done
for job in "${jobs[@]}"; do wait "$job"; done
