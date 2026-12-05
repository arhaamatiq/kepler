# Scenarios

`manifest.json` freezes the instances used for development and for held-out
reporting. `data/` holds their source scenarios in compact form (see
`solver/kepler/problem.py`): window bounds, orbit numbers, task priorities and
durations, and per-orbit budgets, without the per-second attitude samples of
the original files.

| File | Origin |
| --- | --- |
| `Sats20_M1000_T7d_dist0.npz`, `Sats20_M1000_T7d_dist1.npz` | Converted from the 7-day, 20-satellite scenarios of the [EOS-Bench dataset](https://huggingface.co/datasets/Ethan19YQ/EOS-Bench) (Yin et al., 2026), licensed CC BY 4.0. Rebuild with `python -m kepler.data.fetch output_s20.7z`. |
| `gen_*_satellites_*.npz` | Generated for this project with EOS-Bench's Orekit visibility code and constellation definitions (MIT). Rebuild with `python -m kepler.data.generate`. |

The conversion changes representation only: no window, task or satellite is
added, removed or altered.

The two contended instances in the manifest (tiers LS and XLS) have no file
of their own. They are derived when loaded from the 500- and 1,000-satellite
files: several requests per site and a smaller power budget per orbit, as
their `scarce` entry says (`kepler.scenarios.scarce`).
