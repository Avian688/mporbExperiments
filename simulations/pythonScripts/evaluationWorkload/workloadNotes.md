# SpaceGEN workload distributions

## Web (default)

The finite-download evaluation uses the 84 sizes in `spacegen_web_sizes.csv`,
derived from `data/web/correlation.txt` at the SpaceGEN revision below.
Web objects range from 1 kB to 1.5 GB and average 303.72 kB.

| Object size | Request share | Byte share |
| --- | ---: | ---: |
| ≤100 kB | 76.70% | 5.11% |
| >100 kB to 1 MB | 19.97% | 28.76% |
| >1 MB to 10 MB | 3.20% | 31.95% |
| >10 MB | 0.1361% | 34.18% |

## Downloads (`--workload downloads`)

The workload samples download sizes from 66 discrete values ranging from
**1 kB to 20 MB**, using decimal units.

The mean size is 713.4 kB. The median and 95th percentile are 1 MB, and the 99th percentile is 2 MB.

About 61.8% of downloads are exactly 1 MB

| Download size.  | Share of downloads |
| ---             | ---:               |
| ≤100 kB         | 33.55%             |
| >100 kB to 1 MB | 62.19%             |
| >1 MB to 10 MB  | 4.26%              |
| >10 MB          | 0.0048%            |

The byte shares weight each download by its size. The >10 MB band contains
only 20 MB downloads, which occur on average once per 20,700 requests.

The profile comes from SpaceGEN's `data/downloads/correlation.txt` at commit
`158cd35785ab1e2236d830f4eeef8a7f944c1790`.

## Arrivals

The generator draws exponential gaps for a single Poisson stream and assigns
each download uniformly to one endpoint pair. The default 85 Mbps total
offered load gives about 34.98 Web or 14.895 Downloads requests per second
regardless of K. Use `--arrival-model lognormal` for the earlier
capacity-weighted Downloads workload.
