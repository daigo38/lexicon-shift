# GitHub Japanese Lexicon

Local Bun + Hono + Vite application that collects public Markdown changed since 2025, analyzes Japanese prose with SudachiPy, and exposes repository-frequency rankings with source contexts.

## Working rules

- Bind only to `127.0.0.1`; the assigned API port is `10010`.
- Use `~/.bun/bin/bun` and the mise-managed Python/uv environment.
- Keep SQLite, cloned repository caches, generated UI, and logs out of git.
- Preserve the distinction between a limited GitHub Search corpus and a high-coverage repository list. Never label the result mathematically exhaustive.
- Do not count historical revisions as separate documents unless the product specification is explicitly changed.
- Keep the analyzer deterministic. Changes to POS filters, normalization, Markdown extraction, or stop terms require analyzer tests.
- Follow the project-local JSONL logging implementation in `src/logger.ts` and `worker/collector.py`.

## Commands

```bash
bun run typecheck
bun run build
UV_CACHE_DIR="$PWD/.cache/uv" uv run python -m unittest discover -s tests -v
bun run collect --repo owner/repository --since 2025-01-01
```

See `README.md` for the data model, collection modes, and completeness limits.
