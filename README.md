# Tokemy

**Extreme token-efficiency & prefix-cache plugin for ZCode** — MCP server + hook guards + subagents. Cross-platform: Linux / macOS / Windows (pure Python stdlib core).

## What it saves
- **tokemy_read** — AST/JSON outlines, symbol jumps, chunks (auto-outline for files >120 lines), 1-page PDF/PPTX, HTML/CSV
- **tokemy_search / tokemy_exec / tokemy_diff** — capped search, ANSI-clean compressed shell logs, safe git diffs
- **tokemy_patch / tokemy_create** — surgical & batch edits, zero-echo editing, batch file creation
- **tokemy_look** — vision guard: images compressed to ~1 vision tile (~250 tokens), optional `quality="high"`
- **tokemy_state** — checkpoints + savings audit
- Hook guards block native Read/cat/grep flooding, repeat reads, binaries & lockfiles
- Subagents: `tokemy-scout` (exploration), `tokemy-builder` (cheap file creation)

## Install (any OS)
1. `git clone https://github.com/tyunestefan/tokemy.git`
2. ZCode → **Plugin Marketplace → Add → Add Plugin Marketplace** → select the cloned `tokemy/plugins` directory
3. Install **Tokemy** from the `dev-tokemy-local` market

## Requirements
- Python 3.8+ (`python3` in PATH; on Windows use `python3` alias or adjust `.mcp.json`)
- Optional extras: `pip install -r tokemy/requirements.txt` (Pillow for tokemy_look, pypdf/python-pptx for documents; fastmcp only if Python >= 3.10)
- Restart ZCode sessions after install/updates so hooks & MCP reload

## Emergency off
`touch ~/.zcode/tokemy/disabled` (guards off), delete the file to re-enable.

MIT License.
