def require($ok; $why): if $ok then . else error($why) end;
def sec: sub("\\.[0-9]+Z$";"Z") | fromdateiso8601;
def rounded: . * 1000 | round / 1000;
def drift: if first > 0 then (last / first - 1) * 100 | rounded else null end;
def resources($p):
  # The merged end is the last client to finish. Use the planned duration
  # from the earliest start to avoid counting the same sample twice.
  ($p.start | sec) as $start | ($start + $p.planned_s) as $end
  | map(select(.second > $start and .second <= $end))
  | require(length > 1; "missing resource samples for " + $p.name)
  | {samples: length,
     server_cores: (map(.ServerCores) | add / length | rounded),
     generator_cores: (map(.GeneratorCores | add) | add / length | rounded),
     rss_peak_bytes: (map(.RSSBytes) | max),
     store_bytes: last.DiskBytes,
     write_bytes_per_s: ((last.WriteBytes - first.WriteBytes) / (last.second - first.second) | round)};
def window($limit; $samples):
  . as $p | (.instance_p99_ms | [.[]] | max) as $worst
  | {name, scheduled, ok, failed, dropped, retries, p50_ms: .latency.p50_ms,
     p99_ms: .latency.p99_ms, p999_ms: .latency.p999_ms, worst_instance_p99_ms: $worst,
     pass: (.scheduled > 0 and .ok == .scheduled and .failed == 0 and .dropped == 0
            and .latency.count == .ok and .latency_source == "exact"
            and (.instance_p99_ms | length) == 3 and $worst > 0 and $worst <= $limit)}
    + (if $samples == null then {} else $samples | resources($p) end);


# Both readers start with the actual loadgen report. The local reader checks
# the persisted rows. For the published runs use the original app counters.
def summary($peak; $failed; $limit; $samples):
  ([(($peak * 70 + 50) / 100 | floor), 1] | max) as $target
  | require($peak > 0 and $failed > $peak and $limit >= 1000 and .workload == "w4"
            and (.instances | unique | length) == 3 and (.phases | length) == 9
            and .phases[0].measured == false and .phases[0].planned_s == 60
            and all(.phases[1:][]; .measured and .planned_s == 900 and (((.offered_rate - $target) | fabs) <= 0.0015));
            "invalid W4 maximum or incomplete S2")
  | (.phases[1:] | map(window($limit; $samples))) as $windows
  | ($windows | map(.ok) | add) as $completed
  | {peak_workflows_s: $peak, next_failed_rate: $failed, p99_limit_ms: $limit,
     target_workflows_s: $target, holds: (.unfinished == 0 and ($windows | all(.pass))),
     scheduled: ($windows | map(.scheduled) | add), completed: $completed,
     failed: ($windows | map(.failed) | add), dropped: ($windows | map(.dropped) | add),
     unfinished_including_warmup: .unfinished, retries: ($windows | map(.retries) | add),
     completed_workflows_s: ($completed / 7200 | rounded),
     completed_steps_s: ($completed * 24 / 7200 | rounded),
     max_window_p99_ms: ($windows | map(.p99_ms) | max),
     max_instance_p99_ms: ($windows | map(.worst_instance_p99_ms) | max),
     p50_drift_pct: ($windows | map(.p50_ms) | drift), p99_drift_pct: ($windows | map(.p99_ms) | drift),
     windows: $windows};

def local_run:
  .[0].build as $build | .[1] as $peak | .[2] as $s2 | .[3] as $audit | .[4] as $raw
  | (.[5:] | map(.second = (.At | sec))) as $samples
  | require($peak.Build == $build and $build.Generators == 3 and $peak.LimitMS == $s2.LimitMS
            and $s2.Name == "s2" and $s2.Verified and $s2.Client.Saturated == false
            and any($peak.Points[]; .Rate == $peak.Rate and .DurationS == 600 and .Verified and .Pass);
            "peak and soak do not match or generator was saturated")
  | ($raw | summary($peak.Rate; $peak.FirstFailure; $peak.LimitMS; $samples))
  | require($audit.verified and $audit.joins == $s2.Joined and $audit.steps_per_worker == $s2.StepCounts
            and ($audit.steps_per_worker | length) == $build.Branches
            and ($audit.steps_per_worker | add) == 24 * $audit.joins
            and ($raw.phases | map(.ok) | add) <= $s2.Joined
            and $s2.Joined <= ($raw.phases | map(.ok + .failed) | add) + $raw.unfinished;
            "retention and execution counters disagree")
  | .holds = (.holds and ($raw.phases | map(.ok) | add) == $s2.Joined)
  | require(.target_workflows_s == $s2.Rate and .holds == $s2.Pass
            and (.windows | map(.pass)) == ($s2.Windows | map(.Pass));
            "independent window scores disagree")
  | . + {deployment: "single host", binaries: ($build | del(.Host)), retention_including_warmup: $audit};

def published_run:
  .[0] as $peak | .[1] as $ev | .[2] as $raw
  | require(length == 3 and $peak.hold_s == 600 and ($peak.held_passed_rates | max) == $peak.max_rate
            and $peak.p99_limit_ms == $ev.p99_limit_ms and $ev.loadgen.saturated == false
            and $ev.steps_match and ($raw.phases | map(.ok) | add) * 24 == $ev.step_executions;
            "missing or inconsistent upstream evaluation")
  | $raw | summary($peak.max_rate; $peak.first_failing_rate; $peak.p99_limit_ms; null)
  | require((.windows | map(.pass)) == ($ev.phases | map(.pass)); "upstream scores disagree")
  | . + {deployment: "AWS, 3 zones", system: $published, steps_including_warmup: $ev.step_executions};

if $published == "" then local_run else published_run end
