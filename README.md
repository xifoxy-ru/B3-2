# Mini Git

A standard-library Python program for an in-memory commit graph. Run from this directory:

```sh
python3 main.py
```

Python 3.10+ is the target; current checks used Python 3.14.6. State lasts only for the running session. This program stores commit metadata, branches and search indexes; it does not track working files or persist repositories.

Start with `INIT <user_name>`, then `COMMIT <message>`. Use quotes for arguments containing spaces. Commands are case-insensitive; option spelling is case-sensitive.

- `BRANCH <name>` and `SWITCH <name>` manage branch tips.
- `LOG`, `LOG --sort-by=date`, and `LOG --sort-by=author` list all commits.
- `ANCESTORS <hash>` and `PATH <hash1> <hash2>` query the graph.
- `SEARCH <keywords>` matches all space-separated lowercase tokens; `SEARCH --author=<name>` matches the exact author.
- `MERGE <branch>` makes a two-parent metadata commit for distinct tips, including ancestor relationships. Merging the current branch or identical tips succeeds without changes; unborn tips are rejected. It does not merge file contents.
- `DIFF <file1> <file2>` compares external UTF-8 text files line by line using LCS. Large inputs require O(mn) table space and time, plus text and output costs.
- `EXIT` or `QUIT` ends the session. EOF also exits.

Run the five existing test suites from this directory:

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_*.py'
```

The benchmark compares the implemented stable merge and insertion sorts using one warmup and five measured runs for each of four distributions at sizes 100, 1000 and 5000. It records correctness, raw timings, medians and environment information. Generate an output explicitly (the larger insertion-sort cases take time):

```sh
python3 tooling/benchmark_sort.py --output benchmark_results.json
```

Merge sort has average/worst O(n log n) comparison cost; insertion sort has average/worst O(n²) comparison/move cost. Timing is environment-dependent and demonstrates no guaranteed speed ratio.
