### Fixed

- **The kill of a chat's agent CLI and what it started, the gateway's clean-up of leftover agents at its start and while it runs, and `personalclaw stop` signal a process id only while it still names the process PersonalClaw started: once an agent CLI or the gateway had exited and the system gave its id to another program of yours, that program could be killed in its place.**

### Notes

- **After this update, `personalclaw stop` and `personalclaw restart` refuse, once, a gateway that was started outside a service before it, since its record does not say when it started. Stop it with Ctrl-C in its terminal, or with `kill` when it runs in the background, and start it again. Getting started › Updating says more.**
