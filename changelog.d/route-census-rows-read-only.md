### For maintainers

- **The route census hands every test read-only copies of its rows, so a test that changes one fails at that line instead of changing what the next test reads.**
