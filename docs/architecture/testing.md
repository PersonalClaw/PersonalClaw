# Testing

The reasons behind how the repository's tests are built and run. Code that holds one of these
points here with a `why:` line.

## Notes: rails

### Deep runs keep every reader of the tree

`tests/rails/test_tier_deep_runs_follow_every_change_tree.py` checks that a test moved to the deep
tier still runs for every change it guards.

Why:

- A web test that reads the source tree (the design detector, the adoption ratchets, the 12 px and
  44 px floors, the contrast census) guards every file it walks, added ones included, and the files
  outside `web/` it reads, which no list names in full.
- Out of quick, such a test runs only in a deep run, so a deep run for any web module or over any
  change must take every one of them. A rail left out of the run for a change it guards would let
  that change through.
- The desktop's source pins are the same over any change, and its other deep files over a change to
  the desktop or `desktop-unit`'s inputs. The browser journeys drive the bundle every web file goes
  into.
- The rail is quick because it guards the map every change's deep run is planned from. The rule it
  holds the tier runner to is in [the tooling notes](tooling.md#javascript-deep-runs).

What it rules out:

- A tree reader tagged quick that is not held there as a security rail.
- A deep run over a change that leaves out a tree reader, a desktop source pin or the journeys.
- A planned JavaScript step that installs or fetches a package
  ([why](tooling.md#only-what-the-clone-has-installed)).
