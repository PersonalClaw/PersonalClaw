### For maintainers

- **A test that sends a hostile value, or checks that a file is absent, names a file under its own temporary folder, and a rail refuses a test that checks a shared `/tmp` path or names one as the attacker's file. A stray `/tmp/pwned` on the machine no longer fails the suite, and a payload that ran can no longer pass the check meant to catch it.**
