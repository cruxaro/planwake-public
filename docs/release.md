# Planwake v0.1.0

The release demo ran on an Apple M2 Mac with macOS 27.2.1 and the
Linux ARM64 PostgreSQL 18.7 image in Docker Desktop. It used fixture seed
314, five warmups per side, and 20 complete alternating pairs per case.
The values below are the baseline and candidate medians for that run.

| Case | Baseline | Candidate | Rows (baseline / candidate) | Result | Compare exit |
| --- | ---: | ---: | ---: | --- | ---: |
| Target loans | 0.488 ms | 0.498 ms | 96 / 96 | Match, same plan shape | 0 |
| Index removal | 0.643 ms | 15.454 ms | 96 / 96 | Match, changed plan | 0 |
| Duplicate return | 0.486 ms | 0.509 ms | 14 / 19 | Five row values gained a copy | 1 |

Index removal changed a bitmap heap scan with a bitmap index scan child into
a sequential scan. The candidate was slower in 20 of 20
pairs. The median paired increase was 14.865 ms and the median paired ratio
was 24.32×.
Timing gates were off. Measurements describe this machine and run.

The release demo archive contains the three standalone reports and their JSON
records, with every measured sample in execution order. Extract the archive
and open `index.html`.
