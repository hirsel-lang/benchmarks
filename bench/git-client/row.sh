# row.sh ROW ENGINE SETUP: times one row and prints its nanoseconds and its answer.
set -euo pipefail
row=$1 engine=$2 setup=$3
# The client reads only below its working directory: its configuration, and in the read rows
# the setup.
export GIT_CONFIG_NOSYSTEM=1 HOME=$PWD
unset GIT_CONFIG_GLOBAL
case $engine in
hirsel-git) client=$setup/hirsel-git ;;
git)
	client=$(command -v git)
	export GIT_CONFIG_GLOBAL=$setup/gitconfig
	;;
esac
out=$PWD/out

now() { printf -v "$1" %s "${EPOCHREALTIME/./}"; }
digest() { sha256sum "$1" | cut -d' ' -f1; }
objects() { git -C "$1" count-objects -v | sed -n 's/^in-pack: //p'; }

count=1
case $row in
cat-file | batch-check | diff*) cd "$setup" ;;
esac
case $row in
cat-file)
	count=200
	now from
	for ((i = 0; i < count; i++)); do
		"$client" -C history.git cat-file -p "main:d$((i % 64))/f$((i / 4))"
	done >"$out"
	now to
	answer=$(digest "$out")
	;;
batch-check)
	count=413002
	now from
	"$client" -C history.git cat-file --batch-all-objects --batch-check >"$out"
	now to
	[[ $(wc -l <"$out") == "$count" ]]
	answer=$(digest "$out")
	;;
diff)
	mapfile -t commits <commits
	now from
	"$client" -C history.git diff "${commits[2000]}" "${commits[0]}" >"$out"
	now to
	answer=$(digest "$out")
	;;
diff-each)
	count=100
	mapfile -t commits <commits
	now from
	for ((i = 0; i < count; i++)); do
		"$client" -C history.git diff "${commits[i + 1]}" "${commits[i]}"
	done >"$out"
	now to
	answer=$(digest "$out")
	;;
fetch)
	git init -q --bare into.git
	cp -Rl "$setup/history.git" from.git
	now from
	"$client" -C into.git fetch -q --no-tags --no-write-fetch-head ../from.git refs/heads/early:refs/heads/main
	now to
	answer="$(git -C into.git rev-parse main) $(objects into.git)"
	;;
index-pack-large)
	git init -q --bare into.git
	now from
	"$client" -C into.git index-pack --stdin <"$setup/large.pack" >"$out"
	now to
	answer="$(cat "$out") $(objects into.git)"
	;;
receive-large)
	git init -q --bare into.git
	if [[ $engine == git ]]; then
		now from
		"$client" -C into.git index-pack --stdin <"$setup/receive.pack" >"$out"
		now to
		read -r tip <"$setup/large.reply"
		read -r _ sum <"$out"
		answer="$(objects into.git) $(git -C into.git rev-parse "$tip^{tree}") $sum"
	else
		mkdir spool
		cd spool
		now from
		"$setup/git-fixture" receive <"$setup/large.reply" >"$out"
		now to
		answer=$(cat "$out")
	fi
	;;
esac
printf '{"ns":%s,"count":%s,"answer":"%s"}\n' "$(((to - from) * 1000))" "$count" "${answer//[$'\t\n']/ }"
