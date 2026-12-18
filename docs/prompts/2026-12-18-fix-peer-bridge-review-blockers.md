# Fix the Peer-Bridge review blockers

Fix the three blockers on PR #34 in an isolated checkout of its existing head branch. Preserve the uncommitted changes on the active feature branch.

- Replace Windows PID-based process cleanup with a Job Object. Attach a waiting launcher before releasing it to start the peer. Keep POSIX process-group cleanup available after the direct child exits and test that a descendant holding inherited pipes is terminated on timeout.
- Cancel and join in-flight bridge workers when the MCP CLI closes, so their terminal outcomes are committed to SQLite. Exercise EOF through the CLI using an offline peer stub.
- Resolve the Git worktree root and hash individual untracked file contents. Use NUL-delimited paths, preserve spaces and non-ASCII names, and cover a call from a subdirectory that changes an existing untracked file.
- Run the offline suite on Windows, update the existing PR branch with conventional commits, and merge only after the updated head passes GitHub CI.
