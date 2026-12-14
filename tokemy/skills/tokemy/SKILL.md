---
name: tokemy
description: Full-cycle token-economy and 96-99% prompt-cache protocol for ZCode covering reading, creating files, editing, shell commands, and concise output. Экономия входных и выходных токенов (чтение + создание + правки) и кэш 96-99%.
---

# Tokemy v2.0 Full-Cycle Economy Protocol

Output tokens cost ~14x more than cached input on GLM-5.3 — optimize BOTH reads and writes:

1. **Explore off-thread:** For >2 files, dispatch `@tokemy-scout` (returns `file:line` only).
2. **Build off-thread:** For heavy boilerplate, multi-file creation, tests, HTML/CSS, or mechanical refactors, write a 5-15 line spec and dispatch `@tokemy-builder` (runs on cheap Flash model, returns a short receipt).
3. **Read smart:** `tokemy_read(path)` auto-outlines files >120L with `[Lstart-Lend]`. Jump straight by `symbol="..."` or narrow `chunk`. Never re-read after editing.
4. **Search in 1 call:** `tokemy_search(pattern, dir, glob, context=1)` replaces Glob + Grep + Read.
5. **Create cheaply:** Use `tokemy_create(files=[...])` to write N files in 1 call with syntax check. When a new file mirrors an existing one, use `from_file` + `replace: [[old, new]]` (saves ~95% output tokens) or `template` + `vars`.
6. **Zero-echo edits:** Use `tokemy_patch(edits=[...])` across multiple files in 1 call. Prefer `symbol`, `start_line`+`end_line`, `after_line`+`insert`, or `replace_all` so you never waste output tokens echoing old code. Never overwrite existing >40L files with `Write`.
7. **Run & diff:** `tokemy_exec(cmd)` (inspect `.tokemy/last_exec.log` on cap instead of re-running); `tokemy_diff()` for git.
8. **Output discipline:** Reply in 1-4 concise lines; never paste file contents/diffs back to chat or add unrequested comments. Reset long tasks cleanly via `/handoff` -> New Task -> `/resume`.
9. **Vision economy (adaptive HQ):** tokemy_look is tile-first (~250 tok). Need detail? `region='x,y,w,h'` (px or 0-1 fractions) crops+retiles — real magnification at the same ~250 tok. `quality='high'` (~1000 tok) ONLY with `reason` AND source >800px (1/window); auto-refused otherwise.
