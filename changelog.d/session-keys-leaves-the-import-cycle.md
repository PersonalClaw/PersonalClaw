### For maintainers

- **The table of session-key kinds (`session_keys`) imports nothing else of the package: whether anybody watches a session's work is now answered in `guardrails.policy`, which reads the table and the loop's Mode. `session_keys`, `constants` and `chat_threads` leave the biggest import cycle, which drops from 277 units to 274.**
