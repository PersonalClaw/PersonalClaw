### For maintainers

- **Four quick tests that skipped on every Linux pull request now run there. The macOS driver resolves on any host. The Mach-O link check runs end to end through a stand-in `otool`, including the case where `otool` fails and the bundle is refused. The process table's `ps` fallback runs with `/proc` faked away. The settled-decisions comparison is now a rail (`tests/rails/test_product_decisions_are_superseded_not_rewritten_tree.py`), where the rails job has the change's base, and it also refuses any file in `docs/decisions/` other than a decision or the README.**
