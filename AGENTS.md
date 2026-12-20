Тут можно писать разные инструкции агенту.



################################################################################
# Manual guidelines (this section should be kept at the bottom!)
################################################################################

- Follow PEP 8 conventions
- Keep functions focused and modular
- Always use type hints for function signatures
- Minimize using defaults/fallbacks for params, env vars, etc., instead use "fail fast" approaches and assertions as much as possible!
- Try to reduce usage of None for int/float params in favor of -1 or NaN for "switched off"
- Tests use `__test.py` suffix (e.g., `module__test.py`)
- Try to use pydantic module instead of dataclasses module
- Try to use logger var (loguru) instead of print or logging
- Use time.monotonic() instead of time.time() for elapsed seconds measuring
- When refactoring/moving/copying existing code try to preserve post-comments if any
- NEVER TOUCH `.env`. It is the operator's file, it holds live secrets, and it is
gitignored, so nothing can restore it. You must not **read** it (no `cat`/`grep`/Read/open),
and must not write, edit, overwrite, append, redirect into (`> .env`), rename, move or delete it, not even "temporarily", not even to verify that loading works. Instead, use .env.sample to keep
all required var names with dummy secret values and clear comments
-NO COMMIT / NO PUSH / NO STAGING WITHOUT AN EXPLICIT USER REQUEST. You must not run
`git commit` or `git push` or `git add` / `git stage` on your own initiative, 
the operator reviews and commits. Editing files and resolving conflicts are allowed.
