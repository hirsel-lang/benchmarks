# setup.sh WORKLOAD SETUP HIRSEL COMMIT: builds both engines and fetches the recorded editing traces.
set -euo pipefail
workload=$1 setup=$2 hirsel=$3 commit=$4
traces=762fa6c51605c88a05ebe5c4b9d4540caca30b97
cd "$setup"

recordings() {
	git init -q traces
	git -C traces fetch -q --depth 1 --filter=blob:none https://github.com/josephg/editing-traces "$traces"
	git -C traces checkout -q FETCH_HEAD -- sequential_traces/{automerge-paper,seph-blog1,rustcode}.json.gz
	grep -E ' sequential_traces/(automerge-paper|seph-blog1|rustcode)\.json\.gz$' source/oracle/traces.txt |
		while read -r sha repo at path; do
			[[ $repo == josephg/editing-traces && $at == "$traces" ]]
			printf '%s  %s\n' "$sha" "traces/$path" | sha256sum --check --strict --quiet -
			echo checked
		done >checked
	[[ $(wc -l <checked) == 3 ]]
	python3 -I "$workload/traces.py" traces/sequential_traces .
}

# The compiler reads only below its working directory and locks path dependencies relative to it,
# so the workspace that holds both the replay and the package is the root.
replay() {
	cp -R "$workload/hirsel" driver
	echo 'pkg_v1.Workspace(members: ["driver", "source/packages/crdt"])' >hirsel.hdata
	"$hirsel" lock . >&2
	"$hirsel" build driver --frozen --release --dir . --grant Clock --grant Stdout --grant Args -o hirsel-crdt >&2
}

peer() {
	cp -R "$workload/loro" loro
	(cd loro && cargo build -q --release --locked --target-dir "$setup/target") >&2
	mv target/release/loro-replay .
}

git init -q source
git -C source fetch -q --depth 1 https://github.com/hirsel-lang/crdt "$commit"
git -C source checkout -q --detach FETCH_HEAD
jobs=()
for part in recordings replay peer; do
	(set -e; "$part") &
	jobs+=($!)
done
for job in "${jobs[@]}"; do wait "$job"; done
