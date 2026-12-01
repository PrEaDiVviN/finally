# Bugs and High-Confidence Issues

## High

- `.claude/hooks/review-on-exit.sh:11-28` can leak secrets and review incomplete source. The untracked-file allow-through is too broad (`git ls-files --others --exclude-standard` plus only a few path exclusions), so local files matching `.claude/settings.local.json`, credential/secret/private-key names, or local config may be sent to `claude -p`. It also silently truncates the combined diff to 150 KB and each untracked file to 20 KB without a marker, so the review can omit relevant files or receive partial source.
- `independent-reviewer/hooks/hooks.json:8` makes the plugin depend on a `copilot` executable and flags (`-p`, `--allow-all`, `--silent`) instead of invoking the Claude plugin host or a documented executable. A Claude Code installation without Copilot CLI on `PATH`, or with an incompatible Copilot CLI, will fail every review hook.
- `README.md:32-34` documents Docker commands for files that do not exist in the repository. There is no `Dockerfile` or `.env.example`, so the shown `docker build` and `cp` commands fail on a fresh clone.

## Medium

- `planning/testing-e2e.md:47` requires a flash fade within approximately 700 ms, while `planning/PLAN.md:...` specifies approximately 500 ms. The test can reject behavior that satisfies the project specification.
- `planning/testing-e2e.md:211-216` (TC-12) has no deterministic way to create a gain and loss. Waiting for a stochastic GBM to diverge can produce either state or neither state; the test also instructs "manipulate simulator seed" without any seed or test hook. It is not reproducible.
- `planning/testing-e2e.md:292-297` (TC-17) accepts two incompatible behaviors: remove MSFT while retaining the position or prevent removal. The test cannot establish the required watchlist-position contract and cannot catch a regression in either behavior.
- `planning/testing-e2e.md:320-323` (TC-19) and `planning/testing-e2e.md:338-341` (TC-20) do not define which chat message or mock configuration triggers the specified trade or watchlist response. The precondition names a mock return but provides no deterministic mock trigger or request contract.
- `planning/testing-e2e.md:417-419` (TC-25) repeats the same root location as steps 1 and 2 (`http://localhost:8000` and `http://localhost:8000/`), then adds a hard refresh. The test never covers a distinct static route or asset-serving scenario and has no separate navigation behavior to verify.
