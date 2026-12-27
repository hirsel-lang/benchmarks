# row.sh BYTES COMMAND...: user instructions of 16 more decodes, without the start and the digest.
set -euo pipefail
stat=(perf stat) back=()
if ! perf stat -e instructions:u true 2>/dev/null; then
	stat=(sudo -n perf stat)
	back=(setpriv --reuid="$(id -u)" --regid="$(id -g)" --clear-groups)
fi

bytes=$1
shift

run() {
	"${stat[@]}" -x ';' -o "$1.counts" -e instructions:u -- \
		"${back[@]}" taskset -c 2 "${@:2}" "$1"
}

count() {
	awk -F ';' '/instructions/ && $1 ~ /^[0-9]+$/ { n += $1 } END { printf "%d\n", n }' "$1.counts"
}

run 1 "$@" >first
run 17 "$@" >last
digest=$(grep -o '"digest":"[0-9a-f]*"' last)
[[ $digest == "$(grep -o '"digest":"[0-9a-f]*"' first)" ]]
printf '{"instructions":%d,"bytes":%d,%s}\n' $(($(count 17) - $(count 1))) $((16 * bytes)) "$digest"
