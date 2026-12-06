### For maintainers

- **A test run whose `TMPDIR` names a folder that is gone, or one it can't write in, stops before its first test and names it, instead of writing every temporary file to the machine's shared `/tmp`. A nested run's temporary folder is checked to be the one its parent gave it.**
