### For maintainers

- **A test that reads the gateway's status no longer starts a real update check in the background. Every test starts with no automatic check due, and a test that wants one sets the last check's time itself. The first status read in a run used to reach GitHub, so a status test passed or failed by which test ran before it.**
