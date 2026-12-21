# ExperimentLeo

Five continuously backlogged US-to-UK connections run **simultaneously** for
300 seconds on the shared LeoSatellites constellation. The measurement window
is 10–299 seconds. The fixed pairs are:

| Source terminal | Destination terminal | Shared terminal IDs |
| --- | --- | --- |
| Newark | Bristol | 5 → 10 |
| Jersey City | Cardiff | 6 → 11 |
| Yonkers | Manchester | 7 → 12 |
| Stamford | Edinburgh | 8 → 13 |
| White Plains | Belfast | 9 → 14 |

The layout, coordinates, gateway order and all ten saved endpoint-pair groups
come directly from `leosatellites`' shared routing generator. The other five
terminals remain in the network to preserve the saved layout but run no apps.
Generating this experiment changes no LeoSatellites source or saved routes.

## Matrix

| Controller | Transport | Requested subflows |
| --- | --- | --- |
| MPORB Alpha | `MpOrbSemiCoupledAlpha` | 1–5 |
| MPORB Delta | `MpOrbDelta` | 1–5 |
| MPOrb | `MpOrbOmegaPlus` | 1–5 |
| CUBIC uncoupled | `MpTcpMetaCubic` | 1–5 |
| OrbCC uncoupled | `MpOrbUncoupled` | 1–5 |
| OrbCC single path | Native `OrbtcpPintFlavour`, without MPTCP | 1 |

There are **five start-time runs**, with each connection starting between 1 and
2 seconds. These patterns are identical across controllers and subflow counts.
The simulation seed is fixed at 1; it is not varied across runs. The Python RNG
only prepares reproducible start-time patterns.

There are **130 traffic simulations** (125 multipath + five single-path) and
**one unloaded ping simulation**. The single-path result is calculated once per
start-time run and reused as the comparison column in every K heatmap.

Multipath uses only the saved **EdgeDisjoint** catalog. The first K ranks of its
ten-path catalog are selected with source/server ports `4000+rank`/`1000+rank`.
All subflows are created at the start; the scheduler is `defaultCwnd`. When fewer
than K paths exist, K remains requested; unavailable ranks drop traffic under
the existing LEO routing behaviour. No path duplication or automatic fallback
is added. Core links are edge-disjoint within each connection; the source and
destination access links are shared by that connection's subflows. Different
connections may compete on common links. Each access link is 100 Mbps, so the
number of subflows does not multiply an individual terminal's access capacity.

The native single-path comparator uses primary shortest-path forwarding. A K=1
multipath run uses the first rank of the saved edge-disjoint catalog; the paths
can differ because the catalog was optimised as a disjoint set. No independent
K-path recomputation is performed for smaller K.

Queues are PINT with 300-packet capacity and the shared 100 Mbps links. Delta
uses `MpOrbDeltaQueue` with shuffle fraction 0.05. MPOrb uses it with the
evaluation's tuned settings: fraction 0.10, threshold 0.90 and starter counting.
The earlier Omega (`MpOrbOmega`, fraction 0.05) runs only in the load-balance
replay when `--protocols Omega` selects it. This configures
telemetry but **does not record network-internal data**. Other settings match
the existing MPORB suite: MSS 1200, PINT 8-bit encoding, normal OrbCC pacing,
AI 0.05, eta 0.95, persistent traffic, timestamps and SACK.

## Minimal recording and separate baseline

The main simulations contain **only TCP apps**. They record exactly:

- Receiving application goodput at terminals 10–14, every second.
- Sender TCP RTT at terminals 5–9.
- Sender congestion window (`cwnd`, in bytes) at terminals 5–9, including the
  individual subflows. `vector(removeRepeats)` preserves changes while removing
  consecutive duplicate values.
- Sender congestion metric `U` at terminals 5–9, where supplied by the OrbCC/
  MPORB controller; CUBIC does not emit this metric.
- Receiver meta-connection `holBlockedBytes` at terminals 10–14, in bytes,
  for the multipath transports. Native single-path OrbCC has no MPTCP HoL metric.
- Per-subflow receiver `throughput` at terminals 10–14, every second. This
  retains received transport traffic, including duplicates, separately from
  application goodput.
- Sender `retransmissionRate` at terminals 5–9, in bits/s, every second.
- Sender `mbytesInFlight` at terminals 5–9: outstanding transport data, in bytes.
- Sender meta-connection `metaReinjectedBytes` at terminals 5–9: cumulative
  MPTCP reinjected bytes. Native single-path OrbCC does not emit this metric.
- Sender `numRtos` at terminals 5–9: cumulative retransmission-timeout count.

CWND, U, HoL, bytes-in-flight and cumulative-counter vectors remove consecutive
repeats. Periodic throughput
and retransmission-rate vectors retain repeats so flat and zero-rate intervals
remain explicit.

No satellite, ground-station, queue, link, or other diagnostic
vectors are enabled. Receiver CWND and sender throughput are disabled. Unused connection-template recording and all scalar/bin
recording are disabled. No ping or monitoring apps run during traffic tests.
The diagnostics are retained in the original result vectors and plotted as
individual run figures; the aggregate heatmaps still use goodput and RTT. Results recorded
before a metric was enabled must be rerun to obtain that metric.

`experimentLeoPing` runs first, once, using the same saved geometry and fixed
seed. It sends small, staggered 64-byte probes every 100 ms for each of the five
pairs: ordinary shortest-path ping plus ranks 1–10 of the EdgeDisjoint catalog.
Only RTT and catalog availability are recorded, at those source terminals.
This prepass supplies both unloaded delay baselines and path availability for
all traffic runs. Availability depends on the replayed topology, not traffic;
its 100 ms samples describe catalog coverage rather than guaranteeing packet
delivery or capturing every shorter handover outage.
The legacy parameter `kPathPingRouting=true` also enables the TCP path selector;
that parameter alone creates no ping app or packet.

## Heatmaps

Each requested K produces **two compact heatmaps**, with the six controllers
as columns and the five terminal pairs as rows, matching OrbTCP's orientation.
Figures are 6.6 × 3.1 inches, with no title or descriptive footer.

- `goodput_K1` … `goodput_K5`: numbers and colours are mean receiver goodput in Mbps.
- `delay_K1` … `delay_K5`: numbers and colours are **raw mean RTT in ms**.
  Green starts at the average unloaded ping RTT, and red ends at the highest
  mean RTT displayed across the selected K heatmaps. The colour bar shows RTT
  in milliseconds rather than distance from the baseline.

Plots are written as PNG and PDF under `simulations/plots/experimentLeo/`.
All K figures use the same colour scale for a given metric. Each cell averages
the selected start-time runs. `heatmap_data.csv` includes sample SD, actual run
counts, RTT coverage and path availability; missing cells are never replaced
with zero. `heatmap_scales.csv` records the colour limits. The baseline is the
average of the unloaded per-pair/per-path means during the measurement window,
counting each selected pair/rank/window once, including primary routing for
the single-path comparator. If no ping baseline is available, raw RTT values
remain labelled with grey cells and no RTT colour bar.

Incomplete goodput intervals do not stop extraction. Goodput integrates only
recorded intervals and divides by the full 10–299 s measurement duration, as in
the other experiments; rates are not extrapolated before the first sample or
after the last. Thus unrecorded boundary time contributes no recorded traffic,
rather than increasing the mean by shortening the denominator. Coverage is
reported as `goodput_observed_pct` and `goodput_complete`; partial cells have an
asterisk. A wholly absent goodput recording remains missing, distinct from a
recorded zero rate. Per-thread bounds and contributions are written to
`*_goodput_coverage.csv` and the summary JSON for diagnosis.

RTT samples are averaged within one-second bins per sender subflow, then across
observed subflows in each second, then across observed seconds. Baseline matching
uses the same pair, path rank and time bin. The single-path comparator uses ordinary
shortest-path ping. Signed excess values and the 95% baseline-coverage check
remain in CSV diagnostics; they do not control the raw RTT colours. Excess includes
packet-size/serialization and time-binning effects as well as queueing; it is
not a pure queue-delay measurement. No RTT is extrapolated through outages.

Sender rank identity uses the active-side construction order: one meta
connection followed by K synchronously created slots in ascending order. Empty
registered RTT vectors remain in the identity check. The extractor requires
exactly K+1 sender RTT vectors and fails if this contract changes. It never
assigns ranks using receiver arrival order or observed RTT magnitude. Per-run
`*_subflows.csv` files expose the mapping and coverage.

## Running

For an animated view of the saved routes without transport traffic or rerunning
experiments, see [the local route viewer](../experimentLeoView/README.md).

From `mporbExperiments/simulations/pythonScripts`:

```sh
# Inspect the 130 traffic cases and single prepass; never simulate.
python3 experimentLeo/runExperimentLeo.py --dry-run

# Check saved snapshot headers and complete time coverage; never simulate.
python3 experimentLeo/runExperimentLeo.py --check-routes

# Ping first, then traffic, extraction/link-sharing reports, heatmaps and terminal plots.
python3 experimentLeo/runExperimentLeo.py --cores 30

# Only the unloaded ping prepass.
python3 experimentLeoPing/runExperimentLeoPing.py

# Smaller selected traffic matrix; still five simultaneous connections per run.
python3 experimentLeo/runExperimentLeo.py --protocols Alpha Delta --ks 2 4 --runs 2 --cores 4

# Re-extract/replot existing outputs, or only replot.
python3 experimentLeo/runExperimentLeo.py --start-step 3 --skip-generate
python3 experimentLeo/runExperimentLeo.py --start-step 4 --skip-generate --cores 30 --plots all

# Only individual/comparison traces from the already extracted CSVs.
python3 experimentLeo/plotExperimentLeo.py --cores 30

# One run and selected metrics; reads the extracted plot CSVs.
python3 experimentLeo/plotExperimentLeo.py --configs Delta_EdgeDisjoint_K3_Run1 --plots cwnd U holBlockedBytes

# Aggregate heatmaps only.
python3 experimentLeo/runExperimentLeo.py --start-step 4 --skip-generate --plots summary

# Explicitly replace the selected simulations and dependent plots.
python3 experimentLeo/runExperimentLeo.py --rerun --cores 30
```

Stages are 1: simulate/extract the ping prepass, 2: simulate traffic,
3: extract traffic and export link sharing, 4: plot. Add `--skip-link-sharing`
to omit the sharing reports during step 3. The default `--plots all` creates the aggregate
heatmaps and individual figures; named metrics create only those individual
figures. `--protocols`, `--ks`, `--runs`, and `--configs` restrict the selected
cases. Traffic extraction uses up to `--cores` separate worker processes, one
run per process, so Python sample parsing can use multiple CPU cores. The
single unloaded-ping baseline is checked/extracted first, before those workers
start. Each simulation attempt, including the ping prepass,
has a **12-hour wall-clock timeout** by default. Override it with
`--sim-timeout-seconds`; the timeout applies per attempt, not to the whole suite.
An already-running runner retains the timeout with which it was launched.
The runner normally reuses successful simulations
whose input, library and saved-route fingerprints match. Output names are fixed;
reruns and retries replace their selected files rather than adding timestamped
copies. Step 2 refuses a baseline from different routes or inputs. Step 3/4
refuses missing/stale extraction. Step 3 reads selected vector blocks directly
through their `.vci` index and writes endpoint-only CSVs, without a bulk CSV-R
intermediate export. Files use fixed names and are replaced on re-extraction.

## Extracted terminal CSVs

For each configuration, step 3 writes
`experiments/experimentLeo/csvs/vectors/<configuration>/userTerminal<ID>_<city>/<connection>/<metric>.csv`.
Each file has `time,<metric>` columns in the original recording units and
retains all samples, including repeated rates and original connection IDs.
Only the ten enabled metrics at the five sender and five receiver terminals
are exported; no satellite, ground-station or other network-internal data is
copied. Registered empty vectors have a header-only CSV, distinct from an
absent metric. Meta/control records remain available in the full CSVs.

Alongside each full CSV is `<metric>.plot.csv`, containing the bounded plotting
series prepared during extraction. It preserves the existing first/last/min/max
selection and state/counter rules, so plotting does not repeat native vector
parsing or downsampling. Aggregate calculations use the **full** CSV samples.
`vectors.json` records source fingerprints, exact modules, sample counts,
missing/empty distinctions and the CSV file index. The manifest is published
only after a successful export; interrupted exports must be re-extracted.
Re-extraction overwrites the same full/plot CSVs and removes obsolete CSVs
within that configuration's vector directory. It never creates numbered or
timestamped copies.

Existing simulations only need step 3 rerun once to produce these files:

```sh
python3 experimentLeo/runExperimentLeo.py --start-step 3 --skip-generate --cores 30
```

## Link-sharing reports

Step 3 also reports which connections and subflows use the same saved physical
link during each routing interval. To produce just these reports from existing
route saves, run from `mporbExperiments/simulations/pythonScripts`:

```sh
python3 experimentLeo/exportLinkSharing.py --cores 30
```

This starts no simulations and generates no routes or experiment inputs. It
reads the saved binary catalogs through the local standalone
`tools/exportLeoRouteFrames` helper, which is built automatically with
`make -C tools`. Building it requires a C++17 compiler and `igraph` development
files discoverable through `pkg-config`; it does not link OMNeT++ or start the simulator.
Decoded frames are cached in compressed form and reused on later exports,
including when selecting a multipath-only subset after a complete export.
Primary shortest routes are replayed for native single-path OrbCC; multipath
uses the first requested K ranks of the saved edge-disjoint catalog.

Each configuration gets two files under
`simulations/experiments/experimentLeo/csvs/`:

- `<configuration>_link_sharing.csv` contains **shared physical links only**.
  `start_s` and `end_s` bound each interval; adjacent intervals are merged while
  the link's directional membership remains identical. `connection_count`
  counts distinct connections and `subflow_count` counts their selected
  subflows. Identities such as `C1:SF1` identify connection 1's first data
  subflow. Shared access links can have several subflows from one connection,
  so `connection_count` can be 1.
- `<configuration>_link_sharing.json` supplies the connection-to-terminal pair
  map, scheduled starts, unavailable requested ranks, and intervals with no
  shared links. It also includes sender TCP module IDs when extracted result
  identities are available. This keeps an empty sharing CSV distinct from a
  missing report or unavailable paths.

The reports describe **configured forward data routes**, with each connection
included from its scheduled application start. They do not measure simultaneous
packets, utilisation or congestion. Opposing traversal directions are identified
separately: a shared physical link does not imply competition for the same
direction on a full-duplex link. Availability follows the saved snapshot
intervals and cannot describe shorter changes between snapshots.

The default selection covers all 130 configurations. Route membership is the
same across controllers with the same K and start pattern, giving 30 distinct
profiles: 25 multipath K/run combinations and five native single-path runs.
Shared profile CSVs live under `csvs/link_sharing/` and configuration filenames
hardlink to the matching profile, avoiding repeated CSV storage. Fixed output
paths are overwritten on re-export; numbered or timestamped reports do not
accumulate.

The standalone script accepts the same selection options: `--runs N`,
`--ks ...`, `--protocols ...`, and `--configs ...`. Use `--route-store PATH`
for another saved corpus, or `--dry-run` to inspect the selection without
exporting. `--cores 30` uses up to 30 worker processes to write the selected
profiles after their shared saved frames have been decoded.

## Individual user-terminal figures

Each recorded metric has an independent figure for its user terminal under
`simulations/plots/experimentLeo/individual/<controller>/K<subflows>/run<run>/userTerminal<ID>_<city>/<metric>.png`
and `.pdf`. Each terminal directory also has **one `combined.pdf`**, a single-page
grid containing all selected, recorded metrics for that terminal and run.
Sender terminals 5–9 have sender diagnostics; receiving terminals 10–14 have
goodput, throughput and HoL plots. Metrics from different terminals are never
combined in one figure. The ten supported metrics are goodput, RTT, CWND, U, HoL blocked bytes,
receiver throughput, sender retransmission rate, bytes in flight, cumulative
MPTCP reinjected bytes, and RTO count. Figures use the shared
4.5-by-1.2-inch paper style for each independent plot. Sender
subflow curves identify their path rank and connection ID. Receiver throughput
curves retain their connection IDs; passive-side IDs are not assumed to be
path-rank order. CWND and bytes in flight are displayed in MSS units (1200 B),
RTT in ms, rates in Mbps, and the MPTCP buffer/reinjection measurements in bytes.

Individual plots read only the extracted `.plot.csv` files, including diagnostics
absent from the summary CSVs; heatmaps read the extracted summaries. Step 4
performs no native vector parsing or indexing. Missing or stale terminal CSVs
produce an instruction to rerun step 3. No new simulation is needed when those
metrics were already recorded. Plotting uses up to `--cores`
worker processes, one run per job, because Matplotlib rendering is not thread
safe. Output names are fixed and are overwritten on replotting.

Dense traces retain the first, last, minimum and maximum sample in each of
3000 time bins, preserving spikes with bounded plotting memory. Aggregate
statistics continue to use the original samples. State traces hold their last
recorded state; rates stop at the last recorded interval. RTT is plotted as
observations rather than extended through unobserved periods. Registered empty
cumulative RTO/reinjection counters represent zero events; absent recordings
remain missing. U is inapplicable to CUBIC, and native single-path OrbCC has no
MPTCP HoL/reinjection metrics; these figures are skipped.

Each run also has an `aggregate/` directory containing a PNG/PDF comparison
for **every recorded metric**, plus `combined.pdf` containing all those
comparisons. These overlay all applicable user terminals in that run: all
sender subflow CWND/RTT/U/etc. curves, or all receiving-terminal goodput,
throughput and HoL curves. They keep the individual curves rather than summing
or averaging different terminals. Colours identify the terminal pair; line
styles distinguish sender path ranks or receiver connection IDs. Receiver
connection IDs are never labelled as path ranks. These are per-run comparisons;
the separate goodput/RTT heatmaps still average the selected runs.

For example:

```text
plots/experimentLeo/individual/Delta/K3/run1/
  userTerminal5_Newark/cwnd.png, cwnd.pdf, ..., combined.pdf
  userTerminal10_Bristol/goodput.png, goodput.pdf, ..., combined.pdf
  ... other terminals ...
  aggregate/cwnd.png, cwnd.pdf, goodput.png, goodput.pdf, ..., combined.pdf
  vectors.csv
  plots.json
```

Replotting overwrites this structure. The superseded flat configuration plot
directory is removed only after its replacement run plots finish successfully,
so the old and new layouts do not accumulate duplicate plots.

The per-run `vectors.csv` index lists source modules, ranks, raw/retained point
counts, displayed curves, and missing/not-applicable recordings. `plots.json`
records the CSV source directory, source result fingerprint and output list. A combined index is
written to `individual/vectors.csv`. Other missing diagnostics are skipped or
labelled in their figure rather than substituted with zero. RTO and
retransmission curves also show meta/control-connection events when nonzero.

This is an explicit separate suite; `runExperiments.py` still defaults to the
existing experiments 1–4. Build INET, OS3, LeoSatellites and the transport
dependencies before simulating. The runner does not build these simulator
projects; its link-sharing stage only builds the standalone reader described
above when needed.

## Route preparation

The default shared store is `leosatellites/simulations/leoSaves`. A relocated
corpus can be selected with `--route-store /path/to/leoSaves`. Required stores:

```text
1584_550_72_22_53_100_ISL/
1584_550_72_22_53_100_ISL/kpaths/SharedLeoTenPairs/
  v3-edge-disjoint-mincost-k10-rtt1000ms-pairs-c7a3ba1aa7e3e1c7/
```

If the saves are missing, generate them using the shared saver (also from the
Python scripts directory):

```sh
python3 ../../../leosatellites/simulations/pythonScripts/routingExamples/saveRoutes.py --mode multiple --policies EdgeDisjoint --sim-time 300 --cores 1
```

If matching primary saves already cover the duration, add `--start-step 2` to
generate only the missing EdgeDisjoint catalog. Saving can overwrite that
generator's existing route set; do not run concurrent writers for the same
corpus. The ExperimentLeo runner never generates or overwrites route saves.

The preflight checks each expected timestamp/header and the K-policy/profile.
Full payload/hash, core geometry and endpoint compatibility are validated by
the existing simulator loader. A profile JSON alone is not evidence that saves
were generated. The present checkout has no shared route corpus; full LEO
simulation validation therefore remains outstanding.

Static/synthetic regression checks, from the project root:

```sh
python3 tests/test_experiment_leo.py
python3 tests/test_export_leo_route_frames.py
python3 tests/test_experiment_leo_link_sharing.py
```

These checks do not launch simulations. The route-frame tests build only the
standalone reader in a temporary directory and use small synthetic snapshots.
