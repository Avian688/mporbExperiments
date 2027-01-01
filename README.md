# MpORB multipath experiments

## Experiment overview

| Suite or experiment | What it measures |
| --- | --- |
| [Bulk-transfer evaluation](#mporb-evaluation) | Controlled MPOrb microbenchmarks. A and B isolate the utilisation boost and bandwidth shuffling. Experiments 1–5 compare controllers under asymmetric load, different subflow counts, RTT differences, changing route sharing and access limits. |
| [Mechanism experiments](#mechanism-experiments) | Short runs that switch off one OmegaPlus mechanism at a time: startup (M0), startup and reclaim (M1), Delta (M2 and M2rtt), and Alpha and starter counting (M3). A separate sweep varies the startup and reclaim values, with and without handovers. |
| [Finite-download evaluation](#mporb-workload-evaluation) | Runs Experiments 1–5 by default with SpaceGEN Web object sizes and seeded arrivals to measure transfer completion time, goodput and fairness under finite demand. |
| [LEO path availability](#leo-path-availability) | Measures how often 300 terminal pairs have 1–10 core edge-disjoint paths, and the propagation RTT overhead of those paths. Models and simulates how 18 Americas–Europe pairs share links. |
| [LEO workload](#experimentworkload) | Evaluates finite downloads with SpaceGEN Web sizes over the moving constellation. Includes the original `legacy` layout and three eastbound layouts with 72, 72 and 76 pairs. |
| [ExperimentLeo](simulations/experiments/experimentLeo/README.md) | Five persistent US–UK downloads on the constellation for 300 s. Compares controllers and subflow counts using saved routes. |
| [ExperimentLeoLoadBalance](simulations/experiments/experimentLeoLoadBalance/README.md) | Replays 70 s of the same five-pair scenario to measure goodput and connection fairness during changing contention. |
| [ExperimentLeoLoadBalanceBackground](simulations/experiments/experimentLeoLoadBalanceBackground/README.md) | Two New York–London connections share core paths. Five single-subflow background connections load A's private path at 20–40 s and B's at 60–80 s. |
| [ExperimentLoadBalanceBottleneckSharedBudget](simulations/experiments/experimentLoadBalanceBottleneckSharedBudget/README.md) | Uses the same burst scenario and divides a fixed 100 Mb/s budget among the shared paths. |
| [Earlier two-path suite](#earlier-two-path-suite) | Four older benchmarks covering responsiveness, loss and RTT differences. Their numbering belongs to the older suite. |

The repository also includes an [unloaded LEO ping baseline](simulations/experiments/experimentLeoPing/README.md), a [saved-route viewer](simulations/experiments/experimentLeoView/README.md), and three small IDE cases.

| IDE case | Setup |
| --- | --- |
| [ExperimentTest](simulations/experiments/experimentTest/omnetpp.ini) | One two-subflow connection on a dumbbell for checking individual controllers. |
| [ExperimentTestBug](simulations/experiments/experimentTestBug/README.md) | Reproduces connection-level head-of-line blocking around loss and competition on a third subflow. |
| [ExperimentTestLoadBalance](simulations/experiments/experimentTestLoadBalance/omnetpp.ini) | Three two-subflow connections run for 100 s, with a UDP burst on A's private path from 30 to 60 s. Includes Delta with and without Alpha weighting, and Omega with boost thresholds of 0.75 and 0.95. |

## LEO path availability

Build the release `leosatellites` and `mporbExperiments` libraries, then run from
`simulations/pythonScripts/experimentPathAvailability`.

```sh
python3 runExperimentPathAvailability.py
```

The default run uses the Starlink first-shell model and 292 live Starlink
gateways. The 100 terminal sites represent approximate city centres
across six regions. The fixed seed selects 100 unordered pairs in each
great-circle distance band (under 1,000 km, 1,000–4,000 km, over 4,000 km),
with at least one selected pair per site. The results include the exact
gateway, site and pair lists and a separate summary of sampled North
America–Europe pairs.

`ground_stations.csv` holds the gateways. They come from the community map
[Unofficial Starlink Global Gateways & PoPs](https://www.google.com/maps/d/viewer?mid=1805q6rlePY4WZd8QMOaNe2BqAgFkYBY)
by Nathan Owens, downloaded on 23 December 2026. A gateway is included if its
marker, operational fields or status show it as live, unless its status or notes
say it is not built, taken down, of unknown status, a satellite tracking site or
not a real gateway. Sites within 1 km of each other count once. Eight have only
rough positions, because the map says their locations are unknown or withheld.
The map's folders of community gateways, backbone sites and quad-band sites are
left out.

The experiment runs for 6,000 s with 100 ms mobility updates and 15 s handover
checks. It samples 300 pairs once per second, about 0.2 s after each integer
second. The existing core solver finds up to ten link-disjoint routes in a
minimum-total-delay set. Each sample records the path count, the ordinary
shortest-path propagation RTT and each selected rank's propagation RTT.
The terminal access links contribute to RTT and are excluded from the
disjointness test. Terminals on the same satellite have one direct route.
The study runs without traffic or forwarding route saves.

Results go under `simulations/experiments/experimentPathAvailability/results/6000s`.
The script stops if a finished run there used other gateways. Use `--rerun` to
replace that run.
`samples.csv.gz` holds the per-pair measurements and `attachments.csv` holds
the exact attachment changes. Plots and summary CSVs go under
`simulations/plots/experimentPathAvailability/6000s`. Path availability is
the fraction of sampled pair-seconds with at least K paths. If a check falls
inside a recorded break of at most one sampling interval, the plotter uses
the same pair's next saved check when both endpoints are attached. The
attachment-availability column still measures the exact connected time of
both endpoints. The RTT-budget plot counts selected routes within 20 ms of
the ordinary shortest path. The RTT overhead percentiles use the original
observations. One plot shows the available samples for each rank and another
uses only the pair-seconds with all ten paths. The availability CSV also
includes the four 25-minute blocks and the shared-satellite fraction.

The regional plots use the full saved run and group pairs by both terminal
locations. The Americas combine North and Latin America, and Asia
combines East Asia and Pacific with West and South Asia, including the Middle
East and Oceania.
`regional_path_availability.pdf` shows the mean fraction of pair-seconds with
at least K paths for each within-region or cross-region group. Error bars show
one standard deviation across the sampled pairs' time-averaged availability,
clipped to 0–100%. `regional_availability.csv` gives each group's pair count.
`regional_path_availability_selected.pdf` keeps the three within-region
groups for the Americas, Europe and Asia, plus Americas–Europe and
Asia–Europe. It conditions availability on both terminals being
attached to different satellites after the same brief-handover sample
replacement. Distinct-satellite pairs with no route count as unavailable.
The error bars use only each pair's qualifying seconds, and pairs with no
qualifying seconds do not contribute.
`regional_rtt_overhead.pdf` shows the same five groups. Solid lines show mean propagation RTT of the Kth path, with error bars of one
standard deviation each side of the mean. Dashed lines show mean shortest-path
RTT for the same pair-seconds where the Kth path exists. That set shrinks as K
grows, so the gap between the lines is the cost of the Kth path.
`regional_availability.csv` and `regional_rank_rtt.csv` contain the underlying
summaries for all groups, including RTT overhead variance in ms².
`regional_rtt_overhead_fibre.pdf` adds dotted lines for the great-circle fibre
RTT at two thirds of c over the same pair-seconds. `regional_rank_rtt.csv`
holds it as `mean_fibre_rtt_ms`.

`regional_rtt_cdf.pdf` is sized to span two paper columns. It has one panel
each for the 2nd to 5th paths. Each selected group's CDF shows that path's
extra RTT as a percentage of the same pair's shortest path at the same instant.
It uses pair-seconds with the two terminals on different satellites. A curve
levels off at the share of those pair-seconds in which the path exists, and the
x axis stops at 200%. `regional_rtt_cdf_quantiles.csv` lists 1% quantiles and
availability for each path, plus the shortest-path RTT in ms.
`path_rtt_Boston_London_600s.pdf` shows the RTT of each of the ten
Boston–London paths over the first 600 s, and `path_rtt_Boston_London_6000s.pdf`
covers the full run. `path_rtt_Boston_London.csv` holds the series. The
dashed line is the measured Internet RTT from
`internetRtt/examples/internet_rtt.csv`, which holds the median of six
16-packet pings. Three ran from a Boston datacentre probe to a London RIPE
Atlas anchor and three ran from London to an anchor near Boston.
`measureInternetRtt.py` makes these measurements with Globalping. To repeat
them, run it from `simulations/pythonScripts/experimentPathAvailability` with
`--pairs Boston:London --rounds 6 --output internetRtt/examples`. Without
`--pairs` it measures every sampled pair into `internetRtt/`, and the regional
RTT plot then gains an Internet line.

Use `--step plot` to regenerate the figures, `--step generate` to inspect
the inputs, or `--duration 17` to exercise the first handover in a short run.

`--isls 3` or `--isls 6` gives each satellite three or six inter-satellite
links instead of four. Those runs, plots and routes go in their own folders,
such as `6000s_ISL3`. `modelPathLoad.py` and `simulatePathLoad.py` take the
same option.

### Link sharing model

`modelPathLoad.py` reruns the study for only the 18 sampled Americas–Europe
pairs over 600 s. It uses the 100 ground stations of the other LEO experiments,
as the simulation below does. The configurator's `pathFile` parameter makes it
write the satellites and gateways of each pair's shortest path and edge-disjoint
paths every second, to `results/load-600s/paths.csv.gz`. The model orients every
path from the Americas end to the Europe end. It gives every link, including
each pair's access link, the same capacity, as in the simulations. Every pair
has an equal, saturating demand. Each second it computes each pair's max-min
fair rate in three cases:

- the shortest path alone;
- uncoupled subflows on up to K edge-disjoint paths, each subflow sharing
  links fairly with the others and with its own pair's access link;
- ideal load balancing, where each pair splits its traffic freely across up
  to K paths.

The ideal case is an upper bound on what multipath load balancing can reach.
`load_model_seconds.csv` gives, for each second, the most pairs whose shortest
paths share one link, plus Jain's index, the minimum rate and the total rate
for each case. `load_model_pairs.csv` gives every pair's rate.
`load_model_rate_cdf.pdf` plots the rates over all pair-seconds. Run it from
`simulations/pythonScripts/experimentPathAvailability`:

```bash
python modelPathLoad.py
```

Use `--step model` to rerun only the model on an existing run.

### Link sharing simulation

`simulatePathLoad.py` runs the model's 18 Americas–Europe pairs as TCP
simulations on the constellation. Each pair sends one backlogged connection
from its Americas site to its Europe site, starting between 1 and 2 s. Every
pair has its own two terminals, so pairs from the same city still have their
own access links, as in the model. Every link runs at 100 Mb/s with
300-packet PINT queues. Routes come from a saved catalog of up to ten
edge-disjoint paths per pair, with no practical RTT limit, as in the model.
The runs use the evaluation's controllers on the first K paths: MPOrb, OLIA,
BALIA, and uncoupled OrbCC, LeoCC and SaTCP. OrbCC single path runs on the
shortest path. Each controller uses the evaluation's transport, queues and
Delta settings, and every multipath sender stays backlogged. Two controllers
need a LEO equivalent of their evaluation inputs:

- LeoCC's subflows share the terminal's address, so one probe on the shortest
  path serves them all;
- SaTCP gets each terminal handover from the constellation's handover oracle,
  in place of the evaluation's handover schedule.

K defaults to 3, which gives seven simulations. Higher K spreads the subflows
so far that little contention is left to balance. `--ks` picks from 2 to 5,
and `--protocols` can add Alpha or Delta. Receivers record goodput only. The
measurement window runs from 10 s to the last second.

Figures and tables go under
`simulations/plots/experimentPathAvailability/simulation-600s`.
`simulation_rate_cdf_k<K>.pdf` plots the CDF of each pair's goodput in Mb/s
over all pair-seconds, for the K-path runs and OrbCC single path.
`simulation_seconds.csv` gives Jain's index, the minimum and the total rate in
each second. `simulation_pairs.csv` gives every pair's rate. Both tables give
rates as a fraction of the access link. `simulation_summary.csv` gives the
means for each run and, once `modelPathLoad.py` has run for the same duration,
for its model case.

The first step saves routes for the 36 terminals. It reuses primary routes
from `leosatellites/simulations/leoSaves` when they cover the duration.
`--primary-store` names another store, such as the Eastbound workload's
`../../experiments/experimentWorkload/eastbound/results/routes`. Otherwise one
route-only simulation generates them. Build `leosatellites`, `orbtcp`,
`mptcp`, `mporb`, `leocc`, `satcp` and `mporbExperiments` first, then run from
`simulations/pythonScripts/experimentPathAvailability`:

```bash
python simulatePathLoad.py --cores 7
```

`--step routes`, `--step simulate` or `--step analyse` runs one stage.
`--duration 20` makes a short check run.

## OmegaPlus

Every MPOrb run uses `OmegaPlus`, the newest model. This covers the evaluation,
the finite-download suite, ExperimentWorkload and the LEO experiments. The earlier
`Omega` and `OmegaStartup` run only when `--protocols` names them. Plots and
tables label `OmegaPlus` as MPOrb and leave out the earlier models. `PLOT_HIDDEN` in `evaluation.py`
sets this. CSV summaries and `boost_comparisons.csv` keep all controllers. If a
plotted experiment has `Omega` results but no `OmegaPlus` results, the plotter
leaves MPOrb out and prints a note to rerun it with `OmegaPlus`. Rebuild the release libraries in order after the PINT
queue and controller changes. From the OMNeT++ root with its environment loaded:

```sh
for project in orbtcp mporb mporbExperiments; do
    make -C "samples/$project" MODE=release -j8 || break
done
```

From `samples/mporbExperiments/simulations/pythonScripts`, a paired comparison
at 170 Mb/s uses the same aggregate demand at every capacity.

```sh
python3 runEvaluationWorkload.py --experiments 1 --variants static --values 20 60 100 --offered-mbps 170 --protocols Omega OmegaPlus --cores 6
```

`MpOrbOmegaPlus` inherits Alpha and Delta directly. It uses the larger of
Alpha and one candidate at each RTT commit below U = 0.95. Fast ACKs keep
the ordinary Alpha and congestion response. The old Omega boost is absent.

* A new subflow splits 30% of spare BDP with other starters. Its candidate
  is limited by the room from the committed window to 95% of BDP / N.
  BDP uses the smoothed queue-corrected RTT. Startup ends at that limit,
  on loss or on a path change. There is no round limit or mean-rate weight.
* An established subflow reclaims W × min(0.3 × (0.95 / U − 1), 0.5)
  bytes. W is its last committed window. The candidate is independent of N.
* Delta treats starters like any other subflow and grants either sign above
  U = 0.90. Each sign has a 10% link-rate budget per average RTT. Positive
  corrections cannot grow an application-limited window.

For manual configurations select `MpOrbOmegaPlus` with `MpOrbDeltaQueue`.
Set `pintCountStartingSubflows = true` on forward PINT and Delta queues. This
counts each connection once for N and each starting TCP port pair within
that connection once for S. The TCP defaults are `omegaJumpStart = 0.3`,
`omegaReclaimGain = 0.3` and `omegaReclaimCap = 0.5`.

### Earlier connection-aware Omega startup

The earlier controller remains available explicitly in `runEvaluation.py`.

For a manual run select `OmegaStartup` in `experimentTestLoadBalance`, or
set `**.tcp.tcpAlgorithmClass = "MpOrbOmegaStartup"` with `MpOrbDeltaQueue`.
Leave `deltaMinAckedBytes` at zero for immediate rate advertisement.

The selected bottleneck echoes the previous shared Delta round's mass-weighted
mean connection rate in the PINT record. The simulation assumes exact feedback
with no added packet length. Each starting subflow compares its connection's
aggregate nominal rate X with this mean M once per committed RTT. At or above
the Omega boost threshold the startup weight is max(0, 1 − X/M). Below the
threshold the sender also allows growth into spare capacity, taking the larger
of that weight and (threshold − U)/gain, capped at one. Without a shared mean,
only a single-connection link can use the spare-capacity allowance.

The startup candidate is weight × gain × link bandwidth × estimated base RTT
divided by the number of starters. The default gain is 0.05. The candidate is
limited to the room below the OrbCC fair window and competes with ordinary
Omega growth by maximum. Congestion reductions still apply. Startup packets
receive Delta corrections of either sign, like every other subflow.
Each subflow exits startup on reaching the fair window, catching up on a busy
link, a path change, recovery, or `omegaStartupRounds` committed updates
(default 20, zero disables startup). The manual configuration records
`omegaStartupMeanRate` in bit/s, `omegaStartupWeight` and the candidate
`omegaStartupIncrease` in bytes before the growth gate.

## MPOrb workload evaluation

Run Experiments 1–5 with **SpaceGEN Web** from `simulations/pythonScripts`
after building the release libraries.

```sh
python3 runEvaluationWorkload.py --cores 25
```

This selects 1,530 runs of 300 s across 42 settings and six controllers, with
five trials per setting, or 50 for dynamic Experiment 1. Use `--trials 5` for
five throughout (1,260 runs). The controllers are MPOrb (`OmegaPlus`), OLIA, BALIA,
uncoupled OrbCC, uncoupled LeoCC and uncoupled SaTCP. Add `--protocols` with
`Omega` to include the earlier model. Experiment 4 includes handovers by default. Add
`--experiment4-handover both` to also run the cases without outages
(1,710 runs total). Use `--dry-run` to list cases, `--step generate` to
inspect schedules or `--step plot` to replot the selected results.
`--experiments`, `--protocols`, `--values` and `--trials` narrow the selection.

`--duration` is the arrival cutoff. The simulation keeps
running until the cutoff has passed and every scheduled download completes or
reports a socket failure. The final configured topology remains in effect
during the drain, after any scheduled handover has reconnected. FCT includes
completions during the drain. Aggregate goodput, pair fairness and utilisation
use the arrival window. The existing wall-clock timeout still applies.

New runs and plots go under the `drain/` subdirectory of the workload results
and plot directories. Rebuild `mptcp` and then `mporbExperiments` before running them. Use
`--fixed-stop` for the original schedules and fixed simulation stop.

Every drained download has exactly one of `completion_s` and `failure_s`
set. Failed downloads retain their delivered byte count and contribute to
the offered count. Only complete downloads contribute FCT samples.
`runs.csv` records both `completed` and `failed`. A master peer FIN may
precede delivery on other subflows. A definitive receiver close with
missing bytes is a failure.

After arrivals stop, `*.workloadMetrics.drainIdleTimeout` defaults to 600 s
of inactivity across outstanding downloads. The recorder tracks establishment,
application bytes and terminal outcomes, and samples cumulative ACK and
receive sequence numbers at most 30 s apart. Ongoing progress extends the
drain without a fixed end time. On a stall, the run fails and writes
`results/<config>.staged.flows.csv.drain.txt` beside the staged results.
The report lists the outstanding flows, sockets, TCP states, retransmission
counters and pending timers. The fixed-stop mode has no drain watchdog.

The numbered layouts, rank assignments and route changes match the bulk
suite, as do the random link capacities in dynamic Experiment 1. Its figures are
CDFs over runs. In Experiment 5, A's two subflows share a constrained access link.
At that link, both MPOrb controllers and uncoupled OrbCC use a standard
`PintQueue` sized to one bandwidth-delay product. MPOrb still uses
`MpOrbDeltaQueue` on the forward core links. The other controllers retain
their usual queues.

Inputs and results go under
`simulations/experiments/evaluationWorkload/drain/poisson-uniform/web/`, with matching
subdirectories in `simulations/logs` and `simulations/plots`. Each experiment,
mode, duration and total offered rate has its own directory, for example
`experiment2/handover/300s/85Mbps/`. Use `--workload downloads` to select
the previous SpaceGEN Downloads distribution. Use `--fixed-stop` to access
its original results directly under `poisson-uniform/`. The same selection
applies to `--step plot`.

### 85% capacity suite

`--capacity-load` replaces the fixed total with a load that follows each
setting's capacity. Web sizes, Poisson arrivals, trials and the drain stay the same.

```sh
python3 runEvaluationWorkload.py --capacity-load --cores 25
```

| Experiment | Expected offered payload |
| --- | --- |
| 1 | `0.85 × (x + 200)` Mb/s for link 1 capacity `x`, split equally among A, B and C. The static sweep offers 187, 204, 221, 238 and 255 Mb/s. The dynamic variant offers 85% of its three random capacities, and the arrival rate changes whenever the links reconnect. |
| 2 | 85 Mb/s for every K, with the same schedules as the default mode. This is 85% of core capacity at K=1 and 17% at K=5. |
| 3 | 170 Mb/s in both RTT sweeps, split equally between A and B. |
| 4 | 255 Mb/s for both route variants, split equally among the pairs. Download times and sizes stay the same for every number of pairs. |
| 5 | B offers 85 Mb/s. A offers 85% of its uplink, or 17, 34, 51, 68 and 85 Mb/s. Each request picks a pair in proportion to these rates. |

The target is expected payload, without headers or retransmissions. Sizes are
heavy-tailed, so each schedule offers somewhat more or less, as
`realised_offered_mbps` shows. In Experiment 5, A's payload alone exceeds its
uplink rate in 8 of the 25 default schedules, or 11 with headers. In Experiment 4,
random routes sometimes put four of five pairs on the same two links, which
offers 204 Mb/s on 200 Mb/s of capacity for a 15 s interval. With 10 pairs,
trial 1 starts with nine on the same two links, at 229.5 Mb/s until 15 s.
In dynamic Experiment 1, B and C together offer more than links 2 and 3 can
carry in 19% of the 5 s intervals.

Inputs, results, logs and plots go under `drain/poisson-capacity85/web/`, for example
`experiment1/static-handover/300s/`. Add `--capacity-load` to `--step plot` or
`--step fairness` to use them. For the dynamic variant, `offered_mbps` is the
average over the arrival window, and `offered_steps` in `matrix.json` lists
each rate with its start time.

### Connection-level fairness

The workload recorder includes a download in a full one-second bin if it has
established and queued its object by the start and remains outstanding throughout
the bin. This uses outstanding application demand as the measure of backlog.
Downloads that deliver zero bytes during the bin still count. The recorder adds
counts, byte sums, sums of squared bytes and P10/P90 bytes to the existing bins
CSV, with no per-download vectors.

`--step plot` reports mean per-second Jain and Astraea R-fair over seconds with
at least two eligible downloads and some delivered bytes. R-fair is the
population standard deviation divided by the sum of rates. The plots show
`1 − R-fair`. P10 is the mean of the per-second P10 rates across competition
seconds, including zero rates. The finite P90/P10 mean remains in `runs.csv` along with counts
of infinite ratios and all-zero seconds. Its PDF is retired.
The utilisation scatter plots use forward core capacity during the same
seconds as fairness, adjusted for handovers. Each point represents one run.
Pair-level fairness remains available alongside these figures.

#### Supplementary fairness for Experiments 1 and 2

From `simulations/pythonScripts`, use the saved run matrix and one-second
CSVs without loading flow files, generating inputs or running simulations.

```sh
python3 runEvaluationWorkload.py --step fairness --experiments 1 2 --offered-mbps 170
```

The standard plot step also includes these outputs. The main directory uses
the full run including drain. The `arrival_window/` subdirectory uses only
complete bins inside 2–300 s and the recorded arrival interval.
Utilisation divides transmitted wire bits by available forward core capacity
over the same eligible seconds, accounting for outages.

Each second needs at least two competing downloads and positive total delivery.
Zero rates and zero P10s count. All-zero seconds are counted separately.
Each trial contributes one mean per point. Error bars show sample standard
deviation across contributing trials and are omitted for a single trial.

* `connection_r_fair_by_concurrency.pdf` shows mean per-second 1 − R-fair at
  every observed exact concurrency. K = 1 has its own page. Faint
  markers, open where the shape allows, have fewer than five eligible seconds
  or fewer than two trials.
* `connection_cv.pdf` uses population standard deviation divided by mean
  goodput, equal to n × R-fair **within a second**. Lower is better.
  `connection_cv_vs_utilization.pdf` shows trials as small faint markers and
  protocol means as large ones.
* `connection_relative_p10.pdf` shows P10 as a percentage of the same
  second's mean goodput. Higher is better.
* `connection_concurrency.pdf` averages concurrency over eligible seconds.
  The older `runs.csv` concurrency field also counts all-zero seconds.

`connection_fairness_trials.csv` and `connection_fairness_summary.csv` record
trial means, aggregate means, spread and support. The corresponding exact-count
files are `connection_r_fair_by_concurrency_trials.csv` and
`connection_r_fair_by_concurrency.csv`. The `value` column is Link 1 capacity
in Mb/s, K, or `Random` for dynamic Experiment 1. Undefined relative metrics are NaN.

Rebuild `mporbExperiments` before recording the new columns. Earlier results
can still be replotted for pair-level fairness.

Object sizes come from the [SpaceGEN](https://github.com/ConnectedSystemsLab/SpaceGEN)
models released with [StarCDN (SIGCOMM 2025)](https://doi.org/10.1145/3718958.3754345).
The bundled 84-point Web distribution comes from `data/web/correlation.txt`
at commit `158cd35785ab1e2236d830f4eeef8a7f944c1790`. Each row's object weight
is multiplied by its total popularity across the nine locations to sample
requests. Size buckets are converted from decimal KB to bytes. Use
`--spacegen-dir /path/to/SpaceGEN` to derive the selected distribution directly
from a checkout. Web has a mean of 303.72 kB and sizes from 1 kB to 1.5 GB.

The workload uses a single open-loop Poisson process, following the central
scheduling of short flows in [MMPTCP, Table I experiment](https://www.research.ed.ac.uk/files/28663685/mks_infocom_paper.pdf#page=5).
Here each arrival independently selects one configured endpoint pair uniformly
and samples a SpaceGEN size. The next request does not wait for a completion.
The arrival rate in requests/s is `100e6 × load / (8 × mean size in bytes)`.
The default `--load 0.85` gives about 34.98 Web requests/s and **85 Mbps total**
expected payload during the arrival window. Use `--offered-mbps 170` to run at
**170 Mbps total**, or about 69.96 Web requests/s. Use the same flag with
`--step plot` to select those results. Requests start after 2 s and stop at
the configured arrival cutoff in drain runs. In `runs.csv`, `offered_mbps`
records the target and `realised_offered_mbps` counts all requested payload,
including unfinished downloads, divided by the arrival window in seconds.

**Experiment 1 boost ablation.** Rebuild the changed release libraries before
running from `simulations/pythonScripts`. Older MPOrb binaries ignore the new
gain settings.

```sh
python3 runEvaluationWorkload.py --boost-ablation --cores 6
```

This selects 170 Mb/s aggregate Poisson Web traffic, handovers, a 300 s
arrival cutoff and drain. Link 1 stays fixed at 20, 60 or 100 Mb/s per run.
Links 2 and 3 stay at 100 Mb/s. All six controllers share each schedule.
Three capacities and five trials give 90 runs. Add
`--trials 1` for 18 runs or `--step generate` for inputs only.
Results and plots use the separate `drain/poisson-uniform/boost-ablation/web`
subtree.

OrbCC uncoupled retains OrbCC startup. Delta and all Omega cases use Alpha,
a 10% shuffle budget and a strict U > 0.90 shuffle gate. Delta has no boost.
Omega proposes min(0.10, 0.2 × (0.90 − U)) times the fair
window for U < 0.90. OmegaSlope04 substitutes 0.4 for 0.2. OmegaFlat90 uses
a constant 0.10 below the gate. The controller takes the larger of the
ordinary increase and the proposal. OmegaPlus uses its own startup and
reclaim rules below 0.95. Its comparison with Omega measures both changes
together. Use Omega versus Delta to isolate the original boost.

Alongside the workload tables, `boost_comparisons.csv` reports each controller
minus its reference for matching Link 1 capacity and trial, with completion and failure
counts. Compare Delta with OrbCC, Omega with Delta, and each Omega variant
with Omega. A negative short-flow p95 change means faster completions.

With a fixed load, neither K nor link capacity changes the total offered rate. In Experiment 2
each of A, B and C receives a third of the requests in expectation (28.33 Mbps
each). Experiment 5 offers 42.5 Mbps per pair even when A has a 20 Mbps link.
The three links of dynamic Experiment 1 add up to 179 Mbps on average, so
`--offered-mbps 170` fills them once headers are counted.
Independent random streams for times, pairs and sizes let every controller
and every K replay the same requests for a given trial. Changing the number
of pairs preserves the request times and sizes.

For the historical capacity-weighted Downloads workload use `--arrival-model lognormal`.
`--arrival-sigma` also selects that mode. To replot tuned Omega results for
Experiments 1 and 2 with matching saved baselines, run

```sh
python3 runEvaluationWorkload.py --experiments 1 2 --arrival-model lognormal --step plot
```

These results use `omega-shuffle10-boost095/` and the earlier
`load0.85-sigma1/` layout. Use `--legacy-results --step plot` for the
pre-tuning figures. The mechanism and Delta admission sweeps keep their
original log-normal schedules for reproducibility.

The runner records one compact row per download and one-second counters
for application goodput, received payload by rank, and core-link wire bytes.
It plots goodput, demand-aware Jain fairness and `1 − R_fair`, and median and
P95 completion time by download size. Both fairness metrics use the same
one-second bins and pairs. A pair qualifies with demand for at least half the
bin, and its rate is its delivered bytes divided by its time with demand.
Bins need at least two qualifying pairs and positive combined goodput.
`runs.csv` stores the mean per-second Jain and raw `R_fair` for each run.

`long_flow_goodput.pdf` shows the mean goodput for completed downloads larger
than 10 MB. Each download's goodput is its size divided by its FCT. FCT starts
at the scheduled request time and includes connection setup. Each point
averages the per-trial means, and its bars show ±1 sample standard deviation
when at least two trials have completed long downloads. Offered and completed
counts are in `fct_by_size.csv`. The default Web schedules contain 77 requests
over 10 MB per setting, or 738 for dynamic Experiment 1. Check completion counts
because large requests can still be active at the cutoff.

Experiments 1 and 2 also produce `workload_summary_table.pdf` and
`workload_breakdown_table.pdf`, with one page per selected sweep point. The
summary reports FCT for downloads of at most 100 kB and goodput for downloads
over 10 MB. The breakdown reports FCT for all four size bands, the percentage
of offered downloads completed across trials, and goodput for downloads over
10 MB separately for A, B and C. Both tables report FCT in
seconds. Flow metrics show the mean and sample standard deviation for
completed downloads pooled across trials.
Forward-core utilisation divides forward wire bits by capacity available
during the arrival window, accounting for capacity changes and outages.

### Experiment 2 handshake and window diagnostics

From `simulations/pythonScripts`, prepare the Omega and uncoupled OrbCC
K=3 trial-2 replays from the saved 300 s evaluation workload inputs.

```sh
python3 runEvaluationWorkloadDiagnostic.py --step prepare
```

Preparation copies the original arrivals and handovers into each dedicated
case directory under `diagnostics/handshake-mechanisms` in the saved workload
directory. `--source` selects a different saved workload directory.
`--output` selects a fresh diagnostic directory.

Rebuild the release libraries in this order before running the two cases.
From the OMNeT++ root with its environment loaded, run the build command,
then run the diagnostic command from `simulations/pythonScripts`.

```sh
for project in orbtcp mptcp mporb mporbExperiments; do
    make -C "samples/$project" MODE=release -j25 || break
done
```

```sh
python3 runEvaluationWorkloadDiagnostic.py --step run --cores 2
```

Each replay starts at 0 s. The recorder traces handshakes from 250–270 s
arrivals through 295 s. From 235–295 s, it collects committed Omega window
updates and 100 ms sender, directional core queue and app-delivery bins.
Retransmitted bytes count repeats of subflow TCP sequence space. An MPTCP
reinjection on fresh subflow sequence space counts as a new subflow send.
The summary lists the last observed component when the simulator emits no
explicit drop or removal. Both replays must finish before the summary and
matched-download timeline are written. Use `--step summarize` to regenerate
them from completed traces.

### Experiment 2 short bypass diagnostic

From `simulations/pythonScripts`, prepare and replay `Omega_V5_Run3` and
`OrbUncoupled_V5_Run3` in parallel. Rebuild `mporbExperiments` first.

```sh
python3 runEvaluationWorkloadDiagnostic.py --case bypass --step prepare && \
python3 runEvaluationWorkloadDiagnostic.py --case bypass --step run --cores 2
```

The diagnostic copies the original 300 s `V5_Run3` arrivals and handover
scenario. Both simulations start at 0 s and stop at 38 s, with a 600 s
wall-clock timeout per run. The controller and scheduler settings come
from the saved configurations.

The traces cover 30–38 s and are saved under `diagnostics/bypass-V5-Run3-38s`
in the saved workload directory. Sender bins report B/C's first-transmission
payload by download and rank. The recorder remembers transmitted data
sequence ranges before 30 s so later retransmissions and reinjections do
not count as fresh payload. The trace also includes sender state, directional
core queues, app delivery and Omega window commits. The short replay skips
handshake tracing.

`summary.md` and `rank_payload.csv` compare 32–38 s. `bypass_opportunities.csv`
identifies downloads that send new payload on rank 1 in the same 100 ms bin
that an active, backlogged bypass has low queue occupancy and spare wire
capacity. Its Omega columns sum window updates on the matching bypass.

For the matched Omega-only test with a boost gate of `U < 0.95`, rebuild `mporb`
and `mporbExperiments` and run:

```sh
python3 runEvaluationWorkloadDiagnostic.py --case bypass-boost --step prepare && \
python3 runEvaluationWorkloadDiagnostic.py --case bypass-boost --step run --cores 1
```

This uses the same arrivals, scenario, capture and comparison windows. It
writes to `diagnostics/bypass-V5-Run3-38s-boost095`. The `bypass` replay pins
the historical `0.75` gate and uses the saved queue settings.

To compare the utilization-aware scheduler against `bypass-boost`, rebuild
`mptcp`, `mporb` and `mporbExperiments`, then run:

```sh
python3 runEvaluationWorkloadDiagnostic.py --case bypass-boost-scheduler --step prepare && \
python3 runEvaluationWorkloadDiagnostic.py --case bypass-boost-scheduler --step run --cores 1
```

This runs `OmegaBoost095UtilizationScheduler_V5_Run3` with the `0.95` boost gate
and the same saved inputs, capture and summary metrics. Results go under
`diagnostics/bypass-V5-Run3-38s-boost095-scheduler-verified` in the saved workload
directory. The replay checks that each actual scheduler is cwnd-bounded
`utilizationAware`. `trace/scheduler.csv` records the verified mode and redirect
counts per 100 ms, including redirects from B/C rank 1. The runner requires this
trace before it accepts a completed replay.

### Experiment 2 Delta admission sweep

Run the paired K=5, trial 3 comparison from `simulations/pythonScripts`
after building the release libraries for all controllers, including the
updated `orbtcp`, `mporb`, `mporbExperiments` and `leocc`.

```sh
python3 runDeltaAdmissionSweep.py --cores 4
```

The runner regenerates the 300 s SpaceGEN schedule at load 0.85 and sigma 1,
then stops each simulation at 60 s with arrivals still active. It tests
`Omega` and `OmegaPlus` at 0, 64, 100, 250, 500 and 1000 decimal kB
of cumulative acknowledged payload. Zero admits the connection immediately.
The threshold delays Delta advertisement. OmegaPlus still uses PINT for
startup and reclaim while the gate is closed. Both controllers use the
10% shuffle budget above U = 0.90. Each comparison protocol runs once
on the same inputs.

The output folder is
`simulations/experiments/evaluationMechanismSweep/experiment2-V5-Run3-60s-delta-admission-plus/`.
Open `summary.html` or `summary.md` for the two tables. `short_fct.csv` and
`large_goodput.csv` include completion counts and unrounded statistics.
FCT uses each case's completed requests. Goodput for downloads over 1 MB
through 10 MB uses median rates for the same requests completed by every
selected case. Changing the set of thresholds can change this common sample.
The CSV also includes the median and mean across each case's own completions.
Each controller has a separate log and per-request CSV in `logs/` and `results/`.

Use `--thresholds-kb 0 50 100 200` to select a different set and
`--output PATH` for a separate directory. `--step prepare` writes the inputs.
The default command reuses matching completed runs. `--step summarize`
rebuilds just the tables using the selected thresholds, without loading
the simulator. Supply the same thresholds and output directory for this step.

### Omega mechanism sweep

Run from `simulations/pythonScripts` after rebuilding `mporb` and `mporbExperiments`:

```sh
python3 runEvaluationMechanismSweep.py --step all --cores 4
```

The sweep uses the static Experiment 1 topology with 40/100/100 Mb/s links,
50 ms base RTTs and no handovers. The same trial-1 SpaceGEN download schedule
offers 80 Mb/s per endpoint pair from 2 to 34.2 s. Each run stops at 38 s.
One Omega baseline uses a 5% shuffle fraction and `0.75` for both thresholds.
Eleven further configurations vary one setting each. The shuffle fraction
changes both the correction coefficient and the separate per-sign round budgets.
The boost uses `U < threshold` and the shuffle gate uses `U > threshold`.

Outputs go under `simulations/experiments/evaluationMechanismSweep/experiment1-V40-38s/`.
The diagnostic CSVs under `trace/` cover 8–38 s and include committed window
updates, per-flow and per-rank sender bins, core queues and application delivery.
`summary.csv`, `per_rank.csv` and `per_link.csv` compare 10–34 s. The FCT and
completion counts use the full arrival schedule, with unfinished downloads counted
separately. Use `--step prepare` for inputs only or `--step summarize` to recreate
the comparisons from saved results.

The same 12 settings can replay Experiment 2, K=5, trial 3:

```sh
python3 runEvaluationMechanismSweep.py --experiment 2 --step all --cores 4
```

This copies the saved 300 s `V5_Run3` arrivals and handover scenario. The
default source is the workload directory used by `--case bypass` and can be
set with `--source`. The replay keeps the saved scheduler and stops at 38 s.
It captures all three pairs from 30–38 s and compares rates and mechanism
activity over 32–38 s. `summary.csv` also reports how much fresh B/C payload
went to link 1 and to the bypasses. FCT and completion counts include only
downloads scheduled before 38 s.

Outputs go under `simulations/experiments/evaluationMechanismSweep/experiment2-V5-Run3-38s/`.
Use `--experiment 2 --step run` to resume an interrupted sweep from its
prepared inputs.

To compare only the two boost thresholds at 10% shuffling, use:

```sh
python3 runEvaluationMechanismSweep.py --experiment 2 --suite boost-shuffle10 --step all --cores 2
```

The two cases use boost thresholds `0.75` and `0.95`, a `0.75` shuffle gate, and
`defaultCwnd`. Both run against the same build and saved inputs, stop at 38 s,
and write the usual diagnostics under `experiment2-V5-Run3-38s-boost-shuffle10/`.
Keep `--suite boost-shuffle10` when resuming with `--step run`.

To compare current MPOrb with Delta rate advertisement delayed until 1 MB of
payload is acknowledged, rebuild `mporb` and run:

```sh
python3 runEvaluationMechanismSweep.py --experiment 2 --suite shuffle-after-1mb --step all --cores 2
```

Both cases replay the original K=5 trial-3 arrivals and handovers from 0 to
60 s on the same build. They use 10% shuffling, shuffle `U > 0.75`, boost
`U < 0.95`, and `defaultCwnd`. The trace covers 20–60 s. The summary compares
32–60 s and `matched_large_downloads.csv` pairs downloads over 1 MB by ID,
including C's 20 MB transfer. Empty FCT and goodput cells indicate downloads
still unfinished at the replay stop. Outputs go under
`experiment2-V5-Run3-60s-shuffle-after-1mb/` in the mechanism-sweep directory.
Use `--step prepare` to copy the inputs and write the INI, or `--step run` to
run previously prepared inputs.

For the static 20 Mb/s sweep point in Experiment 1 with the current 85 Mb/s
SpaceGEN Web workload, run the shuffle diagnostic from `simulations/pythonScripts`.

```sh
python3 runEvaluationMechanismSweep.py --experiment 1 --suite workload-shuffle --step all --cores 5
```

Each trial compares current MPOrb, `OmegaBoost10` and uncoupled OrbCC. Both MPOrb
cases use 10% shuffling with a `0.90` shuffle threshold and enable the tapered
boost below `0.95`. Current MPOrb caps the boost gain at 10%. The variant
registered as `OmegaBoost10` caps it at 20%. All three cases use
`defaultCwnd`.
Preparation copies the saved 300 s Poisson arrivals and handovers when available.
Without saved inputs it uses the current generator and trial seeds for the same
300 s schedules. `--source` selects a saved workload directory explicitly.

Trial 1 captures 220–270 s and compares 226–270 s around B's 100 MB download at
226.030551 s. Trial 2 captures 92–115 s and compares 97–104 s. Both replay from
0 s. The six runs write to `evaluationMechanismSweep/experiment1-V20-Run1-Run2-workload-shuffle090-boost10-vs20/`
under the simulations' `experiments` directory. `summary.csv` includes A's
goodput and `per_link.csv` and `per_rank.csv` show where the traffic went.
`window_updates_by_size_age.csv` groups Omega commits by pair, rank, link,
download size, age since arrival and cwnd-limited state. Its positive and negative
Delta totals report requested and applied bytes separately. `focused_downloads.csv`
reports completion and bytes delivered by the replay stop. `focused_download_paths.csv`
reports new payload by path during the comparison windows.

For three continuously backlogged MPTCP connections on static Experiment 1,
rebuild `mporbExperiments` and run:

```sh
python3 runEvaluationMechanismSweep.py --experiment 1 --suite long-flows --step all --cores 4
```

All 13 runs use the native evaluation session and sink apps, fixed 50 ms base
RTTs, the 40/100/100 Mb/s topology, `defaultCwnd`, staggered trial-1 starts,
and a 38 s stop. All cases share hard handovers at 15 s and 30 s, with outages
of 117 ms and 81 ms from the standard trial-1 schedule. There is one baseline, eleven
one-parameter variants, and one combined case with a `0.95` boost gate, a
`0.75` shuffle gate and 10% shuffling.

Results go under `experiment1-V40-38s-long-flows-handover/` in the mechanism-sweep
directory. The 100 ms counters include goodput, per-rank received payload and
RTT, core utilization and drops, and committed Omega/Delta activity. The
summary separates startup (1–8 s), handover and recovery (15–21 s and 30–36 s),
and steady periods (10–15 s, 21–30 s, and 36–38 s). It includes fairness and
deviation from the feasible 80/80/80 Mb/s allocation. Use
`--step run` with the same suite to resume.

### Diagnosing a stalled workload run

To retry the static 20 Mb/s LeoCC case, choose a diagnostics directory on the
Mac's internal drive. Run from `simulations/pythonScripts`.

```sh
python3 runEvaluationWorkload.py --experiments 1 --variants static --values 20 --protocols LeoCCUncoupled --trials 1 --cores 1 --step simulate --stall-diagnostics "$HOME/mporb-workload-stalls"
```

The runner prints the new directory for the attempt. `simulator.log` gets this
attempt's console output. `case.json` records the configuration fingerprint and
staged result paths. `progress.jsonl` records the last OMNeT++ event, simulated
time, process state and CPU time every five seconds. After about 30 seconds
without simulated time advancing, macOS `sample` captures the simulator's stack.
The first stall and the wall-clock timeout also capture recent macOS storage
messages. `--stall-after` sets the delay before stall sampling.

The simulator still runs in the existing experiment directory and writes its
result CSVs there. The diagnostic attempt writes console output to the internal
drive, so it can continue logging if the external log path fails. Its directory
is unique per attempt and keeps the previous log available for comparison.

## Mechanism experiments

These experiments show what each OmegaPlus mechanism adds. They use the evaluation
dumbbell with 100 Mb/s links, a 50 ms base RTT (100 ms in M0), a 1 BDP buffer, and
no outages or route changes. Every connection in a run uses the same controller.

| Experiment | Setup | Mechanisms | Variants |
| --- | --- | --- | --- |
| M0, startup on empty links | Two links with a 100 ms RTT. S starts alone at 1 s with one subflow on each. The run ends at 12 s. | Startup | MPOrb, without startup, OrbCC uncoupled |
| M1, join and leave | Two links. Every connection has one subflow on each. S1 starts at 1 s and S2 at 15 s. J1–J4 join at 30 s and leave at 60 s. The run ends at 90 s. | Startup at 1 s, reclaim at 60 s | MPOrb, without startup, without reclaim, Delta, OrbCC uncoupled |
| M2, shift off a shared link | Two links. A uses both from 1 s. B uses link 2 only from 20 s. The run ends at 80 s. Max-min gives 100 Mb/s each. | Delta shuffling | OrbCC uncoupled, Alpha, Delta, MPOrb |
| M2rtt | M2 with a 20 ms RTT for A and 200 ms for B | Delta shuffling with unequal RTTs | As M2 |
| M3, shared bottleneck | One link. S has one subflow from 1 s. M joins at 20 s with four subflows on the same link. The run ends at 60 s. | Alpha and starter counting | OrbCC uncoupled, Alpha, MPOrb, without starter counting |

Each ablation switches off one mechanism with an ini setting:
`omegaJumpStart = 0`, `omegaReclaimGain = 0` or
`pintCountStartingSubflows = false`. The settings go straight after each
configuration header, because the first matching line wins. Every variant uses
OmegaPlus's Delta queue settings: a 10% budget above U = 0.90. Starts are delayed
by up to 0.1 s per trial and match across variants. Leaving connections abort
at 60 s.

From `simulations/pythonScripts/experimentMechanisms`:

```sh
python3 runExperimentMechanisms.py --cores 8
```

This runs 100 simulations: five trials of 20 configurations. Use `--experiments`,
`--variants` or `--trials` to select fewer, `--step plot` to replot and `--dry-run`
to list the runs. Inputs and results go under `simulations/experiments/experimentMechanisms/<experiment>/`.
Plots, `metrics.csv` and `summary.csv` go under `simulations/plots/experimentMechanisms/<experiment>/`.

Lines show a 0.5 s trailing mean of the 100 ms bins. Variant comparisons average
the trials, and dashed lines show the max-min share. Each variant keeps one colour
in every figure, and connection lines are black and grey.

* M0: `goodput` shows S for each variant. Metrics give the times for the links
  to be 50% and 90% full, and drops in the first 10 s.
* M1: `timeline_OmegaPlus` shows the first trial. Each `events` panel compares
  MPOrb with the ablation for that event: without startup when S1 starts, and
  without reclaim when J1–J4 leave. `cwnd` shows S1's first subflow at its start and after the leave. Metrics give the times to fill the links, for S2 and the joiners to
  reach 80% of their share and for the stayers to recover. They also give drops
  in the 2 s after each join and Jain's index.
* M2 and M2rtt: `b_goodput` shows B against its max-min and per-subflow shares.
  `a_link2` shows A's traffic on the shared link. Metrics give B's goodput 5 s and
  30 s after it joins, its time to 90 Mb/s and Jain's index over the last 20 s.
* M3: `goodput` shows S and M for each variant. Metrics give S's lowest goodput
  in the 3 s after M joins, S's share and Jain's index over the last 30 s.

### Startup and reclaim sweep

This sweep tests the 0.3 that MPOrb uses for startup (`omegaJumpStart`) and reclaim
(`omegaReclaimGain`), and its 0.5 cap on reclaim (`omegaReclaimCap`). Startup and
reclaim take 0.1, 0.2, 0.3, 0.4, 0.5, 0.7 and 1, and the cap takes 0.25, 0.5, 0.75
and 1. One setting changes at a time. Every run uses OmegaPlus with a 50 ms RTT and a
521-packet buffer (1 BDP at 100 Mb/s).

| Test | Setup | Settings |
| --- | --- | --- |
| `Start` | One connection starts on an empty 100 Mb/s link. | Startup |
| `Burst` | 20 connections start within 50 ms on an empty 100 Mb/s link. | Startup |
| `Double3`, `Double50` | 3 or 50 connections share a 50 Mb/s link that doubles to 100 Mb/s at 10 s. | Reclaim |
| `Capacity` | Dynamic Experiment 1 for 60 s. Every link gets a new random capacity in a hard handover every 5 s. | Reclaim, cap |
| `Routes` | Random Experiment 4 with 10 connections for 60 s. They change routes in a hard handover every 15 s. | Reclaim, cap |
| `Joins` | 3 connections share a 100 Mb/s link that goes down at 10 s for 45–120 ms. 20 more start within 50 ms of its return. | Startup, reclaim |

From `simulations/pythonScripts/experimentMechanisms`:

```sh
python3 runStartupReclaimSweep.py --cores 8
```

This runs 305 simulations: five trials of 61 configurations. Use `--tests` to select
fewer tests. The other options match `runExperimentMechanisms.py`, except that
`--step plot` redraws every test that has results, with the trials it last ran. Inputs
and results go under `simulations/experiments/experimentMechanisms/startupReclaimSweep/<test>/`.
Plots, `metrics.csv` and `summary.csv` go under `simulations/plots/experimentMechanisms/startupReclaimSweep/`.

Points show the mean over the trials, bars show their range and the dotted line marks
the value MPOrb uses.

* `no_handovers`: the link time left unused in the first 2 s after the start or the
  doubling, and the longest queue. The first 0.1 s alone leaves about 90–100 ms unused
  after a start and 40–45 ms after a doubling, at every value. Once settled, the link is
  99–100% full, because MPOrb's 95% target counts payload only.
* `handovers`: goodput in the first 2 s after the links return, Jain's index from then
  until the next handover, and the peak queue after a handover, averaged over the links
  and handovers. Packet headers count towards capacity, so goodput cannot exceed 95.3%.
  Jain's index compares each connection's goodput with its max-min share. The peak queue
  comes from the RTT between 0.2 s, when it no longer includes the outage, and 2 s after
  the links return.

The CSV files also give the packets dropped by full queues, the lowest connection's
share of its ideal goodput and the results for the cap.

## MPOrb evaluation

Run from `simulations/pythonScripts` after building the release libraries.
Rebuild `mptcp` and `leocc` for the uncoupled baselines. SaTCP uses the
existing `satcp` library and its `leosatellites` and `os3` dependencies.

```sh
python3 runEvaluation.py --cores 30
```

Use `--step generate` to prepare inputs, `--step plot` to replot completed
runs, or `--dry-run` to list the matrix. For a small pilot, select a trial,
controller and sweep value, such as
`python3 runEvaluation.py --experiments 1 --variants static --values 60 --protocols OmegaPlus --trials 1 --cores 1`.
Use `--variants static` or `dynamic` for Experiment 1, `inter` or `intra` for
Experiment 3, and `deterministic` or `random` for Experiment 4.
Experiment 4 can also use `--experiment4-handover off`
for uninterrupted route changes or `--experiment4-handover both` for paired runs.

### Lettered mechanism microbenchmarks

| Test | Mechanism | Setup and measurements |
| --- | --- | --- |
| A | Underutilisation-aware additive increase | One K=2 connection. Offer 20, 40, 60, 80 or 95 Mb/s of UDP wire traffic on rank 1, ending at 60 s. Compare Delta and MPOrb on suppressed-rank recovery, unused capacity, reported U and applied boost. |
| B | Connection-level bandwidth shuffling | Use Experiment 1's topology and capacity sweep. Compare OrbCC uncoupled, Alpha, Delta and MPOrb against the same connection-level max-min target. Record applied Delta correction and the advertised connection-rate estimate for the shuffling variants. |

Experiment A asks the same recovery question as the BALIA paper's responsiveness
test, which uses five competing single-path TCP flows on one path. Experiment A
uses fixed-rate UDP to control the competing load. See [Peng et al., §V-B](https://arxiv.org/pdf/1308.3119#page=8).

### Numbered main benchmarks

| Test | Sweep | Main measurements |
| --- | --- | --- |
| 1 | **Asymmetric load balancing.** A uses links 1/2, B and C use 2/3. The static variant fixes link 1 at one rate per run. The dynamic variant gives all three links new random rates of 20–100 Mb/s after a handover every 5 s, over 50 runs. | Connection goodput against max-min, per-rank throughput, fairness and utilisation. Dynamic results are CDFs over runs of goodput, gap from the ideal rates and `1 − R_fair`. |
| 2 | **Heterogeneous subflow counts.** A stays on link 1 and B/C each use K=1–5 links. | Per-connection goodput against feasible max-min and fairness relative to that allocation. |
| 3 | **RTT heterogeneity.** Inter-connection uses A=(20,20), B=(R,R). Intra-connection uses A=B=(20,R), with the long ranks on the same link. R sweeps 20–200 ms. | Goodput ratio, aggregate goodput, per-rank throughput and measured RTT, and utilisation. |
| 4 | **Dynamic bottleneck sharing.** Every 15 s, route changes rotate exclusive use of link 1 among three connections, or redraw routes for 3, 5, 10, 15 or 20 connections. | Traffic redistribution and fairness around each change, including convergence and per-link utilisation. |
| 5 | **Shared access-link constraints.** A and B use both 100 Mb/s core links. A's two subflows share one 20–100 Mb/s sender access link. B's shared sender access link runs at 10 Gb/s. | A and B goodput against max-min, access and core utilisation, and whether B uses spare core capacity. |

Experiments 1–5 compare MPOrb, OLIA, BALIA, uncoupled OrbCC,
uncoupled LeoCC and uncoupled SaTCP. MPOrb runs `OmegaPlus`. Each benchmark
uses one controller throughout each run and the same `defaultCwnd` scheduler
for every controller. Starts are staggered within 1–2 s and matched across
controllers along with routes and outages. The default is five trials per
point, or 50 for dynamic Experiment 1, and 300 s per run. Experiments A, B and 1–5 account for 1,680 runs,
including both routing sequences in Experiment 4. The R=20 ms point serves
as the equal-RTT control in each RTT configuration.

### Evaluation settings and analysis

In Experiments 1–5, both directions of all core bottlenecks disconnect
every 15 s for 45–120 ms, using the outage range in OrbCC's responsiveness
experiment. Dynamic Experiment 1 also uses that experiment's 5 s interval. The outage length is matched across controllers by trial. In
Experiment 4, routes change once the links return. In the clean version,
routes change at the start of the corresponding 15 s interval while the
old paths can still deliver in-flight packets. This controlled model uses
synchronised core outages and omits independent terminal attachment.
A and B run with continuous links.

LeoCC runs independently on each subflow and uses one source- and
destination-bound `LeoccPingApp` per sending path. The probes start at 0 s
and send 1-byte pings every 10 ms through `LeoccQueue`, as in the
single-path suite. SaTCP runs independently on each subflow and reads the
same scenario XML that disconnects and reconnects the bottlenecks. It uses
the single-path defaults of 500 ms report lead time and a 1.3 s freeze.

Core queues hold one BDP at the link rate and the mean configured base RTT of
the run, using a common 1,200-byte MSS. Dynamic Experiment 1 keeps
every core queue at one BDP of 100 Mb/s to keep the packet limit fixed across
handovers. Access links run at 10 Gb/s except for A's shared link
in Experiment 5, which has a one-BDP queue with LeoCC probe priority in LeoCC runs.
That access queue provides no PINT feedback. The experiment therefore checks
whether the controller leaves core capacity unused when A is access-limited.

The recorder writes 100 ms bins of application bytes delivered per connection,
TCP payload received and sampled RTT per rank, and forward PPP bytes
transmitted per bottleneck. Rank payload can include retransmissions.
Link utilisation includes packet headers and is measured against provisioned
capacity. Application goodput is compared with the wire-rate allocation as an
upper bound. Experiment A records cwnd and distinguishes a candidate Omega
increase from an actual increase applied at the sender. UDP consumes the
physical link, but the PINT measured-rate term counts TCP payload. Use the
observed U and boost records to establish whether the underutilisation gate
was reached after release.

Experiments B and 1 use a per-connection max-min target of `(x+200)/3` Mb/s
for link-1 capacity `x`. The dynamic variant compares each second of goodput
with the max-min rates for the link capacities at that time, counting outages
as zero capacity. It averages these from 10 s to the last second, giving one
value per run for each CDF:

* `goodput_cdf.pdf` shows total goodput, with the mean total capacity as optimal.
* `allocation_gap_cdf.pdf` shows the gap from the ideal rates, `Σ|rate − ideal| / Σ ideal`.
* `r_fair_cdf.pdf` shows `1 − R_fair`, with each rate divided by its ideal rate first.

`goodput_example.pdf` shows 60–90 s of the first run against the ideal rates.
`runs.csv` holds the values behind the CDFs, and `bandwidth_epochs.csv` the
capacities, goodput and ideal rates between handovers. The workload suite uses
the same link capacities and handover times.

For Experiment 2, the feasible A, B and C reference is
`(100/3,100/3,100/3)`, `(200/3,200/3,200/3)`, `(100,100,100)`,
`(100,150,150)`, and `(100,200,200)` as K increases from 1 to 5.
Experiment 5 targets `(x,200−x)` Mb/s. Allocation-normalised fairness divides
each connection's goodput by its own feasible share first. R_fair divides
the population standard deviation by the sum of the connection rates,
and figures show `1 − R_fair`. All-idle bins are excluded from fairness.

MPOrb (`OmegaPlus`) uses 10% Delta shuffling, a shuffle gate of `U > 0.90`
and starter counting in every benchmark, Experiments A and B included, with the
`defaultCwnd` scheduler. The earlier Omega, when requested, uses the same queue
settings and a boost gate of `U < 0.95`. In Experiments A and B,
Delta and the earlier Omega keep the historical 5% shuffle fraction and `0.75` gates.

Inputs, results, logs and bulk-transfer figures for new runs use
`evaluation/omega-shuffle10-boost095/experimentX/<mode>/<duration>s/` beneath
their respective simulation directories. The [finite-download suite](#mporb-workload-evaluation)
uses `evaluationWorkload/poisson-uniform/web/experimentX/<mode>/<duration>s/<rate>Mbps/` by default.
Use `--step plot --legacy-results` with either runner to plot pre-tuning
results. A/B use `clean` and Experiments 2 and 5 use `handover`.
Experiments 1, 3 and 4 include the variant in `<mode>`. The two Experiment 1
variants use `static-handover` and `dynamic-handover`. The new matrix requires
fresh endpoint CSVs. Combined figures also have standalone PDF panels.

## Earlier two-path suite

The earlier suite contains four experiments: two-path responsiveness, responsiveness
with loss, inter-connection RTT, and intra-connection RTT. Every connection has
**two subflows**, one bound to each physical path. The controller order is
**Delta, Omega, Alpha, OrbCC uncoupled, CUBIC uncoupled**. Delta selects `MpOrbDelta`, the
consolidated former Theta controller; Omega adds its underutilisation boost.
The OrbCC baseline uses selector `OrbUncoupled` and algorithm `MpOrbUncoupled`,
with independent OrbCC control on each of its two subflows.

| Experiment | Setup | Default runs |
| --- | --- | ---: |
| 1 | One two-subflow connection; independent path RTT/bandwidth and brief outages every 15 s. | 250 |
| 2 | Experiment 1 plus independent forward packet loss on each path. | 250 |
| 3 | Two connections sharing both bottlenecks throughout; A RTTs=(50,50) ms, B=(R,R). | 275 |
| 4 | Two connections sharing both bottlenecks throughout; A=(20,20) ms, B=(20,R), with mirrored B=(R,20). | 475 |

All five controllers use **50 paired trials each in experiments 1/2**, matching
OrbTCP's responsiveness trial count. Each controller's CDF therefore contains
50 per-run averages when all trials complete. Experiments 3/4 retain **five
paired seeds per controller and RTT/layout case**. Experiment 3 sweeps
R=20,40,50,60,80,100,120,140,160,180,200 ms;
50 ms provides an equal-RTT control. Experiment 4 sweeps R=20,40,...,200 ms;
the symmetric R=20 control runs once per seed/controller, while the other nine
values have both path assignments. Total: **1,250 simulations**, not launched by
input generation. The default duration is 300 s, measuring [10 s, 299 s].

## Traffic and paths

`simulations/networks/twoPathDumbbell.ned` supplies two independent bottlenecks.
The RTT experiments have two separate sender/receiver pairs, with one subflow
from each connection on each bottleneck. Client/server PPP index p is path p.
Paths share neither core links nor access links; the two connections contend at
each core link. Access capacity is 10 Gbps, so aggregate traffic is not limited
by one common sender access link. End hosts do not forward other hosts' traffic.

The second subflow opens once the first has carried data. Both use
`defaultCwnd`. Their
source interfaces and destination interface addresses are pinned to their
respective paths. Starts are independently drawn in [1 s, 2 s] per connection,
with identical draws across controllers and RTT cases. An initial 1 MiB write
enables the existing transport's persistent queue refill. Applications close
after the simulation horizon. No congestion-control code was changed.

Experiments 3/4 isolate two different effects. In inter-RTT, each connection is
internally symmetric, so the difference is between connections. In intra-RTT,
one connection has heterogeneous subflows and the other is the symmetric
reference. B's mean RTT also changes, so this test does not hold connection-mean
RTT equal. The mirrored case checks whether the conclusion depends on which
physical path has the longer RTT. Both connections compete for the full run;
there are no 100/200 s route-sharing phases. With two saturated 100 Mbps links,
100 Mbps per connection is an ideal equal-share reference, not a prediction of
application goodput or a property assumed of any controller.

## Responsiveness conditions

Each path draws bandwidth uniformly as integer 50–100 Mbps and propagation RTT
as integer 1–100 ms, initialized at t=0. At t=15,30,...,285 s, **both paths are
disconnected**. Each independently reconnects after a random 45–120 ms outage,
with its own new RTT/bandwidth. Thus both paths can be unavailable together;
this experiment measures that recovery case as well as adaptation after a step.
Only bottleneck PPP modules crash/restart; application and access interfaces stay up.

Experiment 2 adds independently sampled forward packet-error probability
0–0.01, rounded to four decimals; reverse/ACK channel error probability is zero.
RTT, bandwidth, outage timing, and transport starts match experiment 1 for every
seed. The paths use independent random streams, shared by all controllers.
One-way propagation delay is RTT/6 on each of the three physical links in both
directions. Reconnect events update channels, restart core PPP, and refresh routes.

The XML scenarios and adjacent JSON condition histories are generated under
each experiment's `scenarios/` directory. No LEO constellation, saved routes,
ground stations, or terminal-specific catalogs are involved.

## Queues and telemetry

Only forward bottleneck queues `left[0].ppp[0].queue` and
`left[1].ppp[0].queue` use PINT. Alpha, OrbCC uncoupled, and the CUBIC comparison use `PintQueue`;
Delta and Omega use `MpOrbDeltaQueue` with coefficient 0.05 and
RTT-based interval selection. Access and reverse queues are ordinary DropTail,
so they issue no shuffle. Base `PintQueue` is not changed.

PINT values/counts are exact, feedback probability is one, and the sketch is
disabled; all controllers retain the same base gains. MSS is 1200 bytes on all
controllers to leave space for TCP/MPTCP/PINT options. Bottleneck buffers stay
fixed while conditions change: 395 packets for responsiveness (75 Mbps × 50.5 ms
reference BDP), and 521 packets for RTT comparisons (100 Mbps × 50 ms). The RTT
core links contribute 1 ms propagation RTT; four access directions contribute
the remainder. Buffer size does not change with the swept RTT.

The vector set matches the enabled OrbTCP experiment 1–4 set:
`goodput`, `cwnd`, `rtt`, `srtt`, `throughput`, `mbytesInFlight`, `queueLength`,
`bandwidth`, and `retransmissionRate` (experiments 1–3, matching OrbTCP).
Exactly two multipath additions are retained: receiver `holBlockedBytes` and
sender `metaReinjectedBytes`. No U, tau, controller-specific correction/rate
vectors, scheduler internals, or other multipath counters are enabled.

TCP vectors retain separate meta/subflow connection IDs. Queue length/bandwidth
recording is restricted to the two bottleneck links' forward/reverse egresses;
access and loopback queues are excluded. Native bandwidth signals are retained
where the queue provides them; the JSON conditions remain authoritative for the
time-varying capacity used by the responsiveness comparison.

Goodput/throughput samples stay periodic at 100 ms, including repeated values
and zeros for correct integration. Other vectors use `vector(removeRepeats)`.
One `bytesRcvd` scalar per receiver validates delivery. All other statistic,
vector, scalar and histogram recording defaults to false. Application goodput
is never calculated by summing subflow throughput. The sampling does not support
precise millisecond-scale recovery-time claims.

## Running

From `/Users/av288/omnetpp-6.4.0`, with the normal built INET, TCP, MPTCP, and
MpORB libraries and the workspace Python environment:

```sh
# Generate all INIs, scenarios, and manifests; no simulations.
.venv/bin/python samples/mporbExperiments/simulations/pythonScripts/experiments.py

# Complete simulation/export/extraction/plots for each experiment in order.
.venv/bin/python samples/mporbExperiments/simulations/pythonScripts/runExperiments.py --experiments 1 2 3 4 --cores 30 --plots all

# Inspect a small selection without executing it.
.venv/bin/python samples/mporbExperiments/simulations/pythonScripts/runExperiments.py --experiments 1 2 --runs 1 --dry-run

# Run one responsiveness configuration, then export, extract and plot it.
.venv/bin/python samples/mporbExperiments/simulations/pythonScripts/experiment1/runExperiment1.py --configs Alpha_Responsiveness_Run1 --cores 1

# Run only the two RTT experiments, selecting selected RTT values and controllers.
.venv/bin/python samples/mporbExperiments/simulations/pythonScripts/runExperiments.py --experiments 3 4 --protocols Delta Omega Alpha OrbUncoupled CubicUncoupled --rtts 20 50 100 200 --cores 10

# A bounded smoke check that crosses the first 15 s outage.
.venv/bin/python samples/mporbExperiments/simulations/pythonScripts/experiment2/runExperiment2.py --configs Delta_ResponsivenessLoss_Run1 --sim-time 18 --cores 1

# Re-extract and plot existing full-duration exports.
.venv/bin/python samples/mporbExperiments/simulations/pythonScripts/experiment3/runExperiment3.py --start-step 3 --skip-generate --cores 10

# Replot selected individual metrics without rerunning simulations.
.venv/bin/python samples/mporbExperiments/simulations/pythonScripts/experiment3/runExperiment3.py --start-step 4 --skip-generate --plots cwnd rtt queueLength holBlockedBytes metaReinjectedBytes

# Standalone per-run plot command; reads duration from the extracted summary.
.venv/bin/python samples/mporbExperiments/simulations/pythonScripts/experiment1/plotCwnd.py --configs Alpha_Responsiveness_Run1

# Separate no-loss/loss CDFs, using existing extracted results only.
.venv/bin/python samples/mporbExperiments/simulations/pythonScripts/experiment1/plotGoodputCumulativeDistribution.py
.venv/bin/python samples/mporbExperiments/simulations/pythonScripts/experiment2/plotGoodputCumulativeDistribution.py

# Aggregate RTT CDFs from the existing recorded sender RTT vectors.
.venv/bin/python samples/mporbExperiments/simulations/pythonScripts/experiment1/plotRttCumulativeDistribution.py
.venv/bin/python samples/mporbExperiments/simulations/pythonScripts/experiment2/plotRttCumulativeDistribution.py

# RTT goodput-ratio plots, using existing extracted results only.
.venv/bin/python samples/mporbExperiments/simulations/pythonScripts/experiment3/plotGoodputRatio.py
.venv/bin/python samples/mporbExperiments/simulations/pythonScripts/experiment4/plotGoodputRatio.py

# Direct plotting of particular extracted CSV files is also supported.
.venv/bin/python samples/mporbExperiments/simulations/pythonScripts/experiment1/plotQueueLength.py path/to/left_queue.csv path/to/right_queue.csv --output /tmp/bottleneck_queues
```

Steps are 1=simulate, 2=export, 3=extract, 4=plot. By default, all 50 trials per
controller are selected for experiments 1/2 and all five seeds for experiments
3/4. `--runs N` limits selection to seeds 1..N, capped at each experiment's
default; `--runs 50` never increases RTT experiments beyond five seeds.
`--protocols`, `--configs`, `--rtts`, and `--experiments` restrict the matrix.
Selected experiments run in ascending order. Each completes all selected steps
before the next starts: experiment 1 simulate → export → extract → plot, then
experiment 2, then 3, then 4. Runs within an experiment use the requested worker
count. Aggregate and requested individual plots are available before the next
experiment's simulations start. `--start-step` / `--end-step` apply separately
to each experiment, and failures stop later experiments while keeping completed
outputs. The console identifies each experiment and stage.
`--skip-generate` preserves manual input edits. Simulations resume automatically
only when configuration, input content, library metadata, and result-file
metadata still match the completion marker. `--rerun` forces selected repeats.
The runner never builds libraries. The project adds no C++ model, so its empty
project library is not needed by the command-line runner.

`--sim-time` supports shorter smoke runs, and is part of completion metadata;
an 18 s result is not reused for a 300 s run. Keep the same duration when
resuming later processing steps. Extraction needs a nonempty window after 10 s;
shorter checks can stop at step 1. Five-hour per-simulation timeout and one retry
are defaults; failed processes are not treated as zero-goodput successes.
`--cores` bounds simulation/export workers, and extraction workers subject to
the RAM budget. CSV-R extraction spools bounded chunks, retains original
connection/thread IDs, and uses disk-backed arrays. Generic streaming/resource
helpers were copied from the existing MPTCP suite; runtime analysis does not
import another experiment's configurations.

## Outputs

Each experiment has `results/`, `csvs/raw/`, and `csvs/extracted/<config>/`.
Extracted runs include the retained per-module vectors, `connections.csv`,
`timeseries.csv`, and `summary.json`; `csvs/summary.csv` covers selected runs.
Missing receiver counters cause extraction failure. A late first goodput sample
leaves the steady-window mean missing. All-zero goodput has undefined fairness.

Experiments 1/2 have **two separate CDF figures**, one without loss and one with
loss: `simulations/plots/experiment1/goodput_cdf.png` / `.pdf` and
`simulations/plots/experiment2/goodput_cdf.png` / `.pdf`. All controllers appear
on each figure with consistent colours. Each observation is **one run's
time-weighted average application goodput** over the measurement window. The
empirical CDF uses the actual number of valid runs in each curve. Its black
capacity reference is the time-weighted sum of both paths' raw capacities,
including outages, once per seed. This reference does not model protocol
overhead or loss. Each directory's `plot_data.csv` contains trial-level means
and inclusion flags; `capacity_reference.csv` contains the reference observations.
Each experiment plots independently as it finishes, using only its own trials.
The earlier combined `experiment1and2/joined_goodput_cdf.*` outputs are retired
when a new CDF is generated.

Each responsiveness experiment also writes `rtt_cdf.png` / `.pdf` in its own
plot directory, without loss for experiment 1 and with loss for experiment 2. As in OrbTCP, positive finite sender RTT samples are averaged
within integer-second bins, then those bin means are averaged. For multipath,
this is done separately for each of the two sending subflows, and their means
receive equal weight. Each complete trial contributes one average RTT in ms to
its controller's CDF (50 observations when all trials have valid RTT data).
The measurement window is the same [10 s, 299 s) window used for the other
steady-state comparisons. Only bins containing valid recorded RTT samples
contribute; missing seconds are not filled with zeros or stale values.

Empty meta-connection vectors and receiver-side handshake RTTs are excluded.
A trial without measurements for both sending subflows is marked incomplete
and omitted; it does not become a zero-delay result. `rtt_plot_data.csv` gives
each trial's mean and inclusion/coverage counts, and `rtt_subflows.csv` gives
the original sender module IDs, individual means and sample/second counts.
The black **Propagation RTT** reference averages the paths' configured base
RTTs equally, time-weighting each path's available intervals in the measurement
window. Down intervals contribute no RTT; path delays are averaged, not added.
The reference appears once per valid trial/seed in `base_rtt_reference.csv`.
It models propagation delay, not queuing or receiver head-of-line blocking.

The normal `summary` / `all` plotting stage generates both goodput and RTT CDFs
after each responsiveness experiment. The standalone `plotAggregates.py`
defaults to both; `--metrics rtt` or `--metrics goodput` selects just one type.
The named goodput/RTT CDF launchers default to their respective type. No extra
vectors are recorded and existing exports need no simulation or re-extraction.

Every plotting script in this project uses the OrbCC paper style defined in
`pythonScripts/plotStyle.py`. Single plots and traces are **4.5 × 1.2 inches**,
like OrbTCP Experiments 4 and 5, and figures with several panels repeat that
panel. CDFs keep the paper's **5 × 2 inches**. Heatmaps and tables keep their own
sizes. Plots have no grid, thin lines, faded capped error bars and a legend above
the axes. Figures have no titles, because the folder and file names identify
them. Panel titles remain. Each controller has one colour and marker in every
experiment, set by `COLOURS` and `MARKERS`. The style is self-contained, following the
[SciencePlots base settings](https://github.com/garrettj403/SciencePlots/blob/master/src/scienceplots/styles/science.mplstyle).
It uses LaTeX when available and falls back to Matplotlib's native serif text,
so plotting requires no new package or mandatory TeX installation. Exports use
tight bounds, so a legend with several rows makes the page taller, not the axes
smaller.

Experiments 3/4 plot **min(A goodput, B goodput) / max(A goodput, B goodput)**
against swept RTT, using each connection's application goodput across both
subflows. As in OrbTCP, ratios are calculated from aligned samples before
averaging, rather than dividing the overall mean goodputs. Samples where both
connections are idle are excluded; a sample with only one idle connection has
ratio zero. Each run contributes its mean ratio over the measurement window;
points/error bars show the mean/sample SD across seeds. A ratio of one denotes
equal goodput. These figures use continuous competition with no phase split.
Outputs are `simulations/plots/experiment3/inter_rtt.*` and
`simulations/plots/experiment4/intra_rtt_aligned.*` / `intra_rtt_mirrored.*`.
The equal-RTT control appears in both intra-RTT layouts without extra simulations.
Each RTT directory includes aggregate `plot_data.csv` with actual run counts
and `ratio_runs.csv` with individual run means/sample counts. Undefined results
are omitted from statistics, rather than treated as zero or perfect fairness.

Each experiment directory under `pythonScripts/` has standalone `plotCwnd.py`,
`plotRtt.py`, `plotSrtt.py`, `plotQueueLength.py`, `plotGoodput.py`,
`plotThroughput.py`, `plotBytesInFlight.py`, `plotBandwidth.py`,
`plotHolBlocking.py`, and `plotReinjectedBytes.py`. Experiments 1–3 also have
`plotRetransmissions.py`. They support the same controller/run/config/RTT
selection and never launch simulations. `plotExperimentN.py` runs the summary
plotting stage. The main runner's `--plots all` includes summary and all retained
individual metrics; default plotting remains the summary comparison.
The standalone CDF/ratio commands also support those selections and infer the
duration from extracted summaries. Use `--sim-time` to select one duration when
both smoke and full-duration results exist; different windows are never pooled.

Individual PNG/PDF figures are written to
`simulations/plots/experimentN/individual/<config>/<metric>.*`, retaining each
connection/thread as a separate curve. Bounded time-bin reduction preserves
first/last values and extrema when plotting long vectors. Missing/no-event
vectors are labelled as having no recorded samples, rather than invented zeros.
Individual traces use the shared 4.5 × 1.2 inch style. CWND and bytes in flight
are displayed in **MSS units using this suite's 1200-byte MSS**; extracted vectors remain in
their original units. Responsiveness goodput traces also show the summed
available bandwidth of both paths, with zero contribution during outages.
PNG exports use 300 dpi and PDFs retain vector curves. Styling does not change
the trial averages, CDF construction, capacity reference, or RTT statistics.

Twenty-one tests cover matrix membership, experiment-specific trial counts and
CLI/plot selections, generation/pairing of all 50 responsiveness scenarios,
independent/matched path conditions,
outage/loss XML, RTT arithmetic/queue scope, the exact recording set,
application-only goodput accounting, bounded individual plotting, trial-level
CDF counts, capacity integration, aligned goodput ratios, selected result
freshness, separate loss/no-loss goodput and RTT CDFs, RTT time-bin/subflow
weighting, base-RTT outage handling, incomplete RTT trials, per-experiment stage ordering, resumed
processing, and stopping after failure while retaining earlier plots.
Two additional 18 s checks with the final recording set completed simulation,
export, extraction, summary plots, and all 22 individual metric figures. Their
raw vectors contain only the requested metrics; queue vectors come only from
bottleneck queues. These bounded runs are not full-duration controller comparisons.
The complete 1,250-run matrix has not been executed.

## ExperimentWorkload

The 640 Mb/s workload defaults to the `eastbound` layout. Eight US East Coast
servers send downloads to 24 UK and Western European clients over the same 72
slot pairs used by the `legacy` layout. For a given workload seed, both
layouts use the same arrivals, download sizes, and pair slots.

As in the evaluation workload, arrivals are Poisson and each download goes
to one of the layout's endpoint pairs, chosen uniformly. Download sizes come
from SpaceGEN Web, the evaluation workload's table (mean 304 kB). That gives about 126,000 downloads per 600 s run. Each download takes
a block of ports, so endpoints reuse a block once both ends have closed and
60 s have passed. These runs set the TCP MSL to 5 s, so TIME_WAIT ends well
within that delay. Add `--profile web-search` to any of the three scripts for
the earlier UCMP web-search sizes (mean 1.88 MB). Those runs keep one port
block per download and their earlier result folders, and the diagnostics
below use them.

From `simulations/pythonScripts/experimentWorkload`:

```bash
python3 saveWorkloadRoutes.py
python3 runExperimentWorkload.py --cores 25
python3 plotExperimentWorkload.py
```

The default matrix runs MPOrb (`OmegaPlus`), CUBIC uncoupled, OrbCC uncoupled,
OLIA, BALIA and single-path OrbCC. MPOrb uses the tuned Delta queues from the
evaluation. The matched diagnostics below keep the earlier Omega, which they
were built to study.

The route saver generates one 600 s EdgeDisjoint catalog with up to five
core path ranks per pair per snapshot. Each K uses the first K ranks, and
single-path OrbCC uses rank 1. Eastbound routes and aggregate JSONs live under
`simulations/experiments/experimentWorkload/eastbound/results/`, with SpaceGEN
results in `spacegen-web/` and web-search results in `web-search/`. Plots go
under `simulations/plots/experimentWorkload/eastbound/spacegen-web/`, and
web-search plots directly under `eastbound/`. Pass `--layout legacy` to
any of the three scripts to use the original layout and its existing paths.

`plotExperimentWorkload.py` uses the saved goodput percentiles for
`long_flow_goodput.pdf`. It shows median and P10 versus requested K in two
panels, for completed downloads over 1 MB through 10 MB and over 10 MB.
The averaged figure reports the mean and min–max of each per-seed percentile.

Generate the SCDP-style plots from all saved offered loads for one layout.

```bash
python3 plotWorkloadByLoad.py --layout eastbound --ks 5
```

`avg_fct_by_load.pdf` shows mean FCT for completed downloads up to 100 kB and
over 100 kB through 1 MB. It averages per-seed means over seeds common to the
plotted cases. One saved load gives one point per controller. The rank PDFs
sort completed downloads over 1 MB through 10 MB by increasing goodput for
one workload seed per load. New runs store their exact sorted rates. Older
aggregates show only the ranks available from their saved percentiles, and
diagnostic outcome CSVs can provide exact ranks.

The `eastbound24` layout replaces each `eastbound` server with three nearby
towns, each serving three of its nine clients. The 72 pairs keep their order, so
a seed replays the same download times, sizes and destinations as `eastbound` at
the same load. At its default 670 Mb/s, each server offers 27.9 Mb/s on average
instead of 83.75 Mb/s. Generate its routes from the `eastbound` primary routes,
compare the two layouts, then run both at the same load.

```bash
python3 saveWorkloadRoutes.py --layout eastbound24 --primary-store ../../experiments/experimentWorkload/eastbound/results/routes && \
python3 compareWorkloadRoutes.py && \
python3 runExperimentWorkload.py --layout eastbound --offered-mbps 670 --cores 25 && \
python3 runExperimentWorkload.py --layout eastbound24 --cores 25
```

`compareWorkloadRoutes.py` runs no traffic. It reports sender uplink load from
the seeds' downloads, and route overlap from one saved snapshot per second. The
link loads assume each pair splits an equal load over its first K paths.
`--uplinks-only` needs no saved routes.

For the 180 s pilot, use
`python3 plotWorkloadByLoad.py --layout eastbound76 --profile web-search --diagnostic --ks 5`.
Add `--protocols Omega OrbUncoupled` for a head-to-head figure.
Figures go under `simulations/plots/experimentWorkload/<layout>/workload_by_load/`.

For a matched TCP diagnostic, run this from the same script folder:

```bash
python3 runExperimentWorkload.py --profile web-search --diagnostic --cores 4
```

This uses the saved Eastbound routes and the original 640 Mb/s seed-1 arrivals
for Omega and OrbCC uncoupled at K=3 and K=5. Traffic starts at 10 s, the
measurement window is 20–120 s, and each run stops at 120 s. Under the scenario's
`diagnostics/` directory, `arrivals.csv` records the full original schedule,
`diagnostic_arrivals.csv` records the prefix used for these runs, and
`selected_flows.csv` identifies the common TCP sample. Each case writes
compressed outcomes for all downloads in that prefix. The TCP vectors use
100 ms bins for up to 64 matched short and large downloads across the eight
servers. A blank completion time marks a download that did not finish during
the run. Core queue recording is disabled in this mode.

The `eastbound76` layout serves the same 24 European clients from 15 US East
Coast servers over 76 pairs at 520 Mb/s. It has its own endpoint catalog, results
and plot directory. From the same script folder, generate its endpoint catalog
using the existing Eastbound primary core saves, then run the four matched cases.

```bash
python3 saveWorkloadRoutes.py --layout eastbound76 --primary-store ../../experiments/experimentWorkload/eastbound/results/routes && \
python3 runExperimentWorkload.py --layout eastbound --offered-mbps 520 --profile web-search --diagnostic --cores 2 && \
python3 runExperimentWorkload.py --layout eastbound76 --offered-mbps 520 --profile web-search --diagnostic --cores 2
```

Both layouts run Omega and OrbCC uncoupled at K=5 using seed 1. The runner draws
matching arrival times and sizes from the 600 s schedule and assigns the new
layout's endpoints with a separate seeded draw. The cases use the 600 s route
saves, start at 0 s, and stop at 180 s. TCP sampling covers downloads starting
from 80 to 180 s. Compare `arrivals_sizes_sha256` in the aggregate JSONs to
confirm the schedules match on those fields.

Each case also writes `hotspot_bytes.csv` with 100 ms bins from 151.5 s up to
165 s for Ashburn → Birmingham and Boston → London. The counters include
downloads already active at 151.5 s. Each row reports received TCP payload
bytes per rank, including retransmissions and duplicates, and bytes delivered
to the receiving application across all ranks. The logs and results go under
`web-search/600s/520Mbps/diagnostics/` within each layout.

To add Alpha and Delta to the 76-pair diagnostic, run the following from the
same script folder after rebuilding the release library.

```bash
python3 runExperimentWorkload.py --layout eastbound76 --offered-mbps 520 --profile web-search --diagnostic --ks 5 --workload-seed 1 --protocols Alpha Delta --cores 2
```

The runner checks the arrival schedule and sampled downloads against any existing
diagnostic inputs before running. `flow_outcomes.csv.gz` includes an `fct_s`
column for completed downloads. For the sampled downloads, sum
`tcpSentPayloadBytes` within each 100 ms bin in `tcp_vectors.csv.gz` to obtain
bytes passed from TCP to IPv4 per rank, including retransmissions. Cwnd,
pacing rate, and receiver bytes are in the same file.
`window_adjustments.csv.gz` records timestamps for nonzero Delta shuffle
commits (bits/s) and Omega's proposed extra additive increase (bytes).
Pass `--protocols Omega` to collect these extra sender measurements for Omega.

For a committed-window comparison, rebuild `orbtcp`, `mporb`, and
`mporbExperiments` in release mode and run from the same script folder.

```bash
python3 runExperimentWorkload.py --layout eastbound76 --offered-mbps 520 --profile web-search --diagnostic --trace-window-updates --ks 5 --workload-seed 1 --protocols Alpha Delta Omega --cores 3
```

This selects the two largest downloads over 10 MB from the existing TCP
sample in each arrival interval of 80–115 s, 115–151.5 s, and 151.5–165 s.
Each case uses the original schedule and routes and writes under
`diagnostics/window_updates/`. The existing diagnostic results remain in
their original directories.

`window_updates.csv.gz` records each RTT-paced PINT commit on the sampled
sender subflows. It includes the PINT and Alpha additive increases, Omega's
extra proposed increase, the current and previous committed cwnd, the final
cwnd, the reported U, the cwnd-limit check, and the resulting pacing rate.
The effective Alpha and Omega contributions compare the windows on the same
ACK with the same multiplicative decrease, growth gate, and MSS floor. The
signed Delta contribution is the difference between the final and pre-shuffle
windows. `window_update_summary.json` sums these values by flow and rank and
for the entire sample, with separate positive and negative Delta totals and
commit counts.
