# setup.sh WORKLOAD SETUP HIRSEL COMMIT SSH_COMMIT: builds the client and the inputs every row reads.
set -euo pipefail
workload=$1 setup=$2 commit=$4 ssh_commit=$5
export HIRSEL=$3 GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=$setup/gitconfig
printf '[pack]\n\tthreads = 1\n[gc]\n\tauto = 0\n[maintenance]\n\tauto = false\n' >"$GIT_CONFIG_GLOBAL"
cd "$setup"

cp -R "$workload/corpus" corpus-source
(cd corpus-source && "$HIRSEL" build . --release -o "$setup/corpus") >&2

client() {
	git init -q source
	git -C source fetch -q --depth 1 https://github.com/hirsel-lang/git "$commit"
	git -C source checkout -q --detach FETCH_HEAD
	git clone -q --depth 1 --revision "$ssh_commit" https://github.com/hirsel-lang/ssh source/ssh
	sed -i 's/ waits {$/ {/' source/ssh/*.hirsel
	sed -i 's|members: \[|members: ["ssh", |' source/hirsel.hdata
	sed -i '/^            "ssh",$/,/^                authority:/ {
		s/Published(/Path(/
		/^[[:space:]]*root:/,/^                ),$/c\                path: "../ssh",
	}' source/cli/hirsel.hdata
	sed -i '
		/^    let mut job = task.try_spawn(/i\    let packet: (Launch, H, Closing, fn(Launch, H, Sender[Event]) -> Result[(), Exit]) = (take launch, take extra, take closing, body)
		s/^        (take launch, take extra, take closing, body),/        take packet,/
	' source/cli/stopping.hirsel
	(cd source && "$HIRSEL" lock .) >&2
	make -s -C source install DEST=target/client >&2
	(cd source && "$HIRSEL" build perf --frozen --release -o target/git-fixture) >&2
	mv source/target/client/hirsel-git source/target/git-fixture .
}

history() {
	git init -q --bare history.git
	./corpus history 102210 | git -C history.git fast-import --quiet
	[[ $(git -C history.git count-objects -v) == *"in-pack: 413002"* ]]
	git -C history.git rev-list --max-count=2001 main >commits
	# The client refuses to serve a pack above 128 MiB, so a fetch takes the first tenth.
	git -C history.git update-ref refs/heads/early main~92000
}

large() {
	git init -q --bare large.git
	./corpus blobs 210 | git -C large.git fast-import --quiet
	cat large.git/objects/pack/*.pack >large.pack
	[[ $(stat -c %s large.pack) -gt 209715200 ]]
	tip=$(git -C large.git rev-parse main)
	printf '%s\n' "$tip" | git -C large.git pack-objects --revs --stdout -q >receive.pack
	[[ $(stat -c %s receive.pack) -gt 209715200 ]]
	{
		printf '%s\n' "$tip"
		{
			printf '0011command=fetch00010009done\n0032want %s\n0000' "$tip"
		} | GIT_PROTOCOL=version=2 git -C large.git upload-pack --stateless-rpc .
	} >large.reply
}

jobs=()
for part in client history large; do
	(set -e; "$part") &
	jobs+=($!)
done
for job in "${jobs[@]}"; do wait "$job"; done
