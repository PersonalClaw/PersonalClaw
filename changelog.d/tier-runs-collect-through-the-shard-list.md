### For maintainers

- **`python -m tools.ci quick` and `python -m tools.ci deep` hand pytest their files in a `--shard-list` list and collect from `tests`, as CI's suites do. As arguments, pytest walked the test folders again for each of the quick tier's 2,177 files in every worker. Each worker's collection seconds and peak memory are printed again.**
