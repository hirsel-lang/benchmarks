# row.sh HIRSEL BINARY MODE COUNT: what COUNT more operations allocate once warm. It captures every
# allocation of a run without them and of a run with them, and subtracts.
set -euo pipefail
hirsel=$1 binary=$2 mode=$3 count=$4

capture() {
	mkdir "$1"
	cd "$1"
	"$hirsel" prof exec "$binary" --mem --no-cpu --set host.prof.mem_rate=1 --out capture -- \
		"$mode" "$1" >log
	head -n 1 log >answer
	"$hirsel" prof stages capture --json >stages
	grep -q '"host.prof.mem_rate":1,' stages
}

total() {
	grep -o "\"$2\",\"[a-z]*\",[0-9]*,[0-9]*" "$1/stages" | awk -F, '{ n += $4 } END { if (n <= 0) exit 1; printf "%d\n", n }'
}

lost() {
	grep -oE '"mem_(records_lost|state_lost|unmatched|unwind_failed)":[0-9]+' 0/stages "$count/stages" |
		awk -F: '{ n += $NF; seen++ } END { print seen == 8 ? n : "null" }'
}

(capture 0) &
base=$!
(capture "$count")
wait "$base"
base_allocations=$(total 0 allocations)
base_bytes=$(total 0 allocated_bytes)
allocations=$(total "$count" allocations)
bytes=$(total "$count" allocated_bytes)
printf '{"allocations":%d,"allocated_bytes":%d,"operations":%d,"answer":%s,"lost":%s}\n' \
	$((allocations - base_allocations)) \
	$((bytes - base_bytes)) \
	"$count" "$(<"$count/answer")" "$(lost)"
