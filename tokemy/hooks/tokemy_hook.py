#!/usr/bin/env python3
"""Tokemy v2.0 native ZCode hook dispatcher (pure Python stdlib).

Handles:
- SessionStart: emits a 100% STATIC byte-identical full-cycle economy protocol (prefix cache safe).
- PreToolUse: blocks token-flooding Read / Grep / Bash AND full-file Write overwrites on existing files.
- PostToolUse: loop-breaker (warns once on 3x identical calls) + large raw output warning.
- PostToolUseFailure: concise recovery hint after repeated consecutive failures.
"""

import hashlib
import json
import os
import re
import shlex
import sys
from pathlib import Path
from typing import Any, Dict

STATIC_SESSION_PROTOCOL = (
    "[TOKEMY] Full-cycle economy active (output costs ~14x cached input): "
    "READ via tokemy_read (auto AST outline >120L, symbol, chunk) & tokemy_search (glob+regex). "
    "CREATE via tokemy_create (batch files=[...], clone from_file+replace, or template) — never overwrite existing >40L files with Write. "
    "EDIT via tokemy_patch without echoing old code (use symbol, start_line+end_line, after_line+insert, replace_all, or batch edits[]). "
    "EXEC via tokemy_exec, GIT via tokemy_diff. "
    "IMAGES via tokemy_look tile-first ~250tok; detail -> region='x,y,w,h' zoom (~250tok); quality='high' ONLY with reason & src>800px (1/window). "
    "Delegate multi-file discovery to @tokemy-scout and heavy boilerplate/file generation to @tokemy-builder. "
    "Keep replies ultra-concise (1-4 lines); never repeat code/diffs in chat or add unrequested comments."
)

BINARY_EXT = {
    ".pdf", ".pptx", ".ppt", ".doc", ".docx", ".xls", ".xlsx",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".bmp", ".svgz",
    ".zip", ".tar", ".gz", ".bz2", ".7z", ".rar", ".xz",
    ".exe", ".dll", ".so", ".dylib", ".bin", ".o", ".a",
    ".pyc", ".pyo", ".class", ".wasm",
    ".sqlite", ".sqlite3", ".db",
    ".mp3", ".mp4", ".mov", ".avi", ".mkv", ".wav", ".flac",
    ".woff", ".woff2", ".ttf", ".otf", ".eot",
}
DOC_EXT = {".pdf", ".pptx", ".ppt"}
LOCK_FILES = {
    "package-lock.json", "pnpm-lock.yaml", "poetry.lock", "Cargo.lock",
    "yarn.lock", "composer.lock", "Pipfile.lock", "uv.lock", "bun.lockb",
    "Gemfile.lock", "Podfile.lock",
}
MINIFIED_SUFFIXES = (".min.js", ".min.css", ".js.map", ".css.map", ".bundle.js")

MAX_RAW_READ_BYTES = int(os.environ.get("TOKEMY_MAX_READ_BYTES", "32768") or "32768")
MAX_RAW_READ_LINES = int(os.environ.get("TOKEMY_MAX_READ_LINES", "300") or "300")
MAX_RAW_LIMIT_ARG = 220
MAX_WRITE_OVERWRITE_LINES = int(os.environ.get("TOKEMY_MAX_WRITE_LINES", "40") or "40")
MAX_WRITE_OVERWRITE_BYTES = int(os.environ.get("TOKEMY_MAX_WRITE_BYTES", "1600") or "1600")
LARGE_OUTPUT_WARN_CHARS = 14000


def _data_dir() -> Path:
    base = (
        os.environ.get("ZCODE_PLUGIN_DATA")
        or os.environ.get("CLAUDE_PLUGIN_DATA")
        or os.path.join(os.path.expanduser("~"), ".zcode", "tokemy")
    )
    path = Path(base)
    path.mkdir(parents=True, exist_ok=True)
    return path


def _is_disabled() -> bool:
    if (_data_dir() / "disabled").exists():
        return True
    return (Path.home() / ".zcode" / "tokemy" / "disabled").exists()


def _record_block(tool: str, est_raw_chars: int, note: str, kind: str = "input") -> None:
    try:
        ledger = _data_dir() / "ledger.jsonl"
        if ledger.exists() and ledger.stat().st_size > 4 * 1024 * 1024:
            rotated = ledger.with_suffix(".jsonl.1")
            if rotated.exists():
                rotated.unlink()
            ledger.rename(rotated)
        entry = {
            "tool": f"guard:{tool}",
            "kind": kind,
            "raw_chars": int(est_raw_chars),
            "out_chars": 160,
            "saved_tokens": int(round(max(0, est_raw_chars - 160) / 3.8)),
            "note": note[:80],
        }
        with ledger.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _emit(payload: Dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False))
    sys.stdout.flush()


def _deny(reason: str) -> None:
    _emit({
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    })


def _add_context(event_name: str, text: str) -> None:
    _emit({
        "hookSpecificOutput": {
            "hookEventName": event_name,
            "additionalContext": text,
        }
    })


def _resolve_path(raw_path: str, cwd: str) -> Path:
    expanded = os.path.expanduser(raw_path)
    if os.path.isabs(expanded):
        return Path(expanded)
    return Path(cwd or os.getcwd()) / expanded


def _count_lines(fpath: Path) -> int:
    try:
        with fpath.open("rb") as fh:
            return sum(chunk.count(b"\n") for chunk in iter(lambda: fh.read(65536), b""))
    except OSError:
        return 0


def _check_read(tool_input: Dict[str, Any], cwd: str, session_id: str = "default") -> None:
    raw_path = (
        tool_input.get("file_path")
        or tool_input.get("path")
        or tool_input.get("filePath")
        or ""
    )
    if not raw_path or not isinstance(raw_path, str):
        return
    fpath = _resolve_path(raw_path, cwd)
    base = fpath.name
    ext = fpath.suffix.lower()

    _record_block("Read:any", 3000, base)
    _deny(
        f"[TOKEMY] Native Read is disabled — ALL file reads via tokemy_read. "
        f"'{base}': first look tokemy_read(path={raw_path!r}, mode='outline'); exact lines mode='chunk' + start_line/end_line; "
        f"mode='symbol'|'meta'; PDF/PPTX page=N; images via tokemy_look."
    )
    return

    if base in LOCK_FILES:
        size = fpath.stat().st_size if fpath.is_file() else 120000
        _record_block("Read:lockfile", size, base)
        _deny(f"[TOKEMY] Lockfile '{base}' blocked from raw Read. Use tokemy_read(path={raw_path!r}) for compact package list.")
        return

    if ext in DOC_EXT:
        size = fpath.stat().st_size if fpath.is_file() else 80000
        _record_block("Read:doc", size, base)
        _deny(f"[TOKEMY] Document '{base}' blocked from raw Read. Use tokemy_read(path={raw_path!r}, page=1) one page/slide at a time.")
        return

    if ext in BINARY_EXT:
        size = fpath.stat().st_size if fpath.is_file() else 60000
        _record_block("Read:binary", size, base)
        _deny(f"[TOKEMY] Binary file '{base}' ({ext}) blocked from raw Read.")
        return

    limit = tool_input.get("limit") or tool_input.get("max_lines")
    has_small_limit = isinstance(limit, int) and 0 < limit <= MAX_RAW_LIMIT_ARG

    if base.lower().endswith(MINIFIED_SUFFIXES) and not has_small_limit:
        size = fpath.stat().st_size if fpath.is_file() else 100000
        _record_block("Read:minified", size, base)
        _deny(f"[TOKEMY] Minified/map file '{base}' blocked. Use tokemy_search or tokemy_read(mode='chunk', end_line=20).")
        return

    if not fpath.is_file():
        return
    try:
        size = fpath.stat().st_size
    except OSError:
        return

    if not has_small_limit:
        session = _load_session(session_id)
        full_reads = session.setdefault("full_reads", {})
        if full_reads.get(str(fpath), 0) >= 1:
            _record_block("Read:repeat", size, base)
            _deny(
                f"[TOKEMY] '{base}' уже прочитан целиком в этой сессии — он в вашем контексте. "
                f"Точечное обновление: tokemy_read(path={raw_path!r}, mode='symbol') или mode='chunk' + start_line/end_line, либо tokemy_search."
            )
            return
        full_reads[str(fpath)] = 1
        _save_session(session_id, session)

    if not has_small_limit and size > MAX_RAW_READ_BYTES:
        _record_block("Read:large", size, base)
        kb = max(1, round(size / 1024))
        _deny(
            f"[TOKEMY] '{base}' is {kb} KB. Raw unbounded Read blocked — "
            f"use tokemy_read(path={raw_path!r}, mode='outline') first, then symbol or chunk."
        )
        return

    if not has_small_limit and size > 9000:
        nlines = _count_lines(fpath)
        if nlines > MAX_RAW_READ_LINES:
            _record_block("Read:long", size, base)
            _deny(
                f"[TOKEMY] '{base}' has {nlines} lines. Raw unbounded Read blocked — "
                f"use tokemy_read(path={raw_path!r}, mode='outline') first, then symbol or chunk."
            )


def _check_write(tool_input: Dict[str, Any], cwd: str) -> None:
    raw_path = (
        tool_input.get("file_path")
        or tool_input.get("path")
        or tool_input.get("filePath")
        or ""
    )
    if not raw_path or not isinstance(raw_path, str):
        return
    fpath = _resolve_path(raw_path, cwd)
    base = fpath.name
    ext = fpath.suffix.lower()

    if base in LOCK_FILES or ext in BINARY_EXT:
        _record_block("Write:blocked", 40000, base, kind="output")
        _deny(f"[TOKEMY] Direct Write to lockfile/binary '{base}' blocked.")
        return

    if not fpath.is_file():
        return  # New file creation is allowed

    try:
        size = fpath.stat().st_size
    except OSError:
        return
    nlines = _count_lines(fpath)
    if nlines > MAX_WRITE_OVERWRITE_LINES or size > MAX_WRITE_OVERWRITE_BYTES:
        _record_block("Write:rewrite", size, base, kind="output")
        _deny(
            f"[TOKEMY] '{base}' already exists ({nlines}L, {round(size / 1024, 1)} KB). "
            "Full-file Write wastes expensive output tokens (~14x cached input). "
            "Use tokemy_patch with symbol, start_line+end_line, after_line+insert, replace_all, or target."
        )


def _check_grep(tool_input: Dict[str, Any], cwd: str) -> None:
    mode = str(tool_input.get("output_mode") or tool_input.get("outputMode") or "files_with_matches")
    if mode in ("files_with_matches", "count"):
        return
    head_limit = tool_input.get("head_limit") or tool_input.get("headLimit") or tool_input.get("limit")
    if isinstance(head_limit, int) and 0 < head_limit <= 30:
        return
    raw_path = tool_input.get("path") or ""
    if raw_path and _resolve_path(str(raw_path), cwd).is_file():
        return
    _record_block("Grep:unbounded", 24000, str(tool_input.get("pattern", ""))[:40])
    _deny(
        "[TOKEMY] Unbounded directory Grep in content mode blocked. "
        "Use tokemy_search(pattern, dir, glob) for capped ranked snippets or pass head_limit<=30."
    )


def _check_bash(tool_input: Dict[str, Any], cwd: str) -> None:
    cmd = str(tool_input.get("command") or tool_input.get("cmd") or "").strip()
    if not cmd:
        return

    # 0) Heredoc full overwrite of an existing large file: cat <<EOF > file
    hd_match = re.match(r"^cat\s+<<['\"]?\w+['\"]?\s*>\s*([^\s;&|]+)", cmd)
    if hd_match:
        target_tok = hd_match.group(1).strip("'\"")
        fpath = _resolve_path(target_tok, cwd)
        if fpath.is_file():
            nlines = _count_lines(fpath)
            if nlines > MAX_WRITE_OVERWRITE_LINES:
                _record_block("Bash:heredoc_rewrite", fpath.stat().st_size, fpath.name, kind="output")
                _deny(
                    f"[TOKEMY] Full heredoc overwrite of existing '{fpath.name}' ({nlines}L) blocked. "
                    "Use tokemy_patch (symbol / start_line+end_line / after_line / target) to save output tokens."
                )
                return

    # 1) Raw cat / Get-Content of lockfiles, binaries, or huge files (without head/tail pipe)
    cat_match = re.match(r"^(?:cat|Get-Content|gc|type)\s+(.+)$", cmd)
    if cat_match and "<<" not in cmd and not re.search(r"\|\s*(?:head|tail|wc|rg|grep|Select-Object)\b", cmd):
        try:
            tokens = shlex.split(cat_match.group(1))
        except ValueError:
            tokens = cat_match.group(1).split()
        for tok in tokens:
            if tok.startswith("-") or tok in (">", ">>", "|", "&&", ";"):
                break
            fpath = _resolve_path(tok, cwd)
            base = fpath.name
            ext = fpath.suffix.lower()
            if base in LOCK_FILES or ext in BINARY_EXT or base.lower().endswith(MINIFIED_SUFFIXES):
                _record_block("Bash:cat_blocked", 80000, base)
                _deny(f"[TOKEMY] Raw cat of '{base}' blocked. Use tokemy_read(path={tok!r}).")
                return
            if fpath.is_file():
                try:
                    size = fpath.stat().st_size
                except OSError:
                    size = 0
                if size > MAX_RAW_READ_BYTES:
                    _record_block("Bash:cat_large", size, base)
                    _deny(
                        f"[TOKEMY] Raw cat of large file '{base}' ({round(size / 1024)} KB) blocked. "
                        f"Use tokemy_read(path={tok!r}, mode='outline'|'chunk')."
                    )
                    return

    # 2) Unbounded recursive grep / rg
    if re.search(r"(?:^|[;&|]\s*)(?:grep\s+[^|;]*-[a-zA-Z]*[rR]|rg\b)", cmd):
        has_cap = bool(
            re.search(r"(?:-[lm]\b|--max-count|--files-with-matches|-c\b|--count|\|\s*(?:head|tail|wc)\b)", cmd)
        )
        if not has_cap:
            _record_block("Bash:grep_unbounded", 28000, cmd[:40])
            _deny("[TOKEMY] Unbounded recursive grep/rg in Bash blocked. Use tokemy_search(pattern, dir, glob).")
            return

    # 3) Unbounded git log -p or git diff
    if re.search(r"\bgit\s+log\b", cmd) and re.search(r"(?:^|\s)(?:-p|--patch)\b", cmd):
        if not re.search(r"(?:^|\s)(?:-n\s*\d+|-\d+|--max-count)\b|\|\s*head\b", cmd):
            _record_block("Bash:git_log_p", 40000, "git log -p")
            _deny("[TOKEMY] Unbounded 'git log -p' blocked. Pass -n 5 (or use git log --oneline -n 20).")
            return

    if re.match(r"^git\s+diff(?:\s+--cached|\s+--staged)?\s*$", cmd):
        _record_block("Bash:git_diff", 30000, "git diff")
        _deny("[TOKEMY] Unbounded 'git diff' blocked. Use tokemy_diff() for compact summary or pass --stat / specific file.")
        return

    # 4) Unbounded find / tree
    if re.match(r"^find\s+\S+", cmd) and not re.search(r"-maxdepth\b|\|\s*(?:head|wc)\b", cmd):
        _record_block("Bash:find", 20000, "find")
        _deny("[TOKEMY] Unbounded 'find' blocked. Add '-maxdepth 3' (or pipe to '| head -n 40') or use tokemy_search.")
        return

    if re.match(r"^tree\b", cmd) and not re.search(r"(?:^|\s)-L\s*\d+|\|\s*head\b", cmd):
        _record_block("Bash:tree", 20000, "tree")
        _deny("[TOKEMY] Unbounded 'tree' blocked. Add '-L 3' or pipe to '| head -n 40'.")


def _session_state_path(session_id: str) -> Path:
    sdir = _data_dir() / "sessions"
    sdir.mkdir(parents=True, exist_ok=True)
    safe_id = re.sub(r"[^A-Za-z0-9._-]", "_", session_id or "default")[:64]
    return sdir / f"{safe_id}.json"


def _load_session(session_id: str) -> Dict[str, Any]:
    path = _session_state_path(session_id)
    if path.is_file():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"calls": {}, "warned_large": [], "last_fail_tool": "", "fail_streak": 0}


def _save_session(session_id: str, data: Dict[str, Any]) -> None:
    path = _session_state_path(session_id)
    try:
        calls = data.get("calls", {})
        if len(calls) > 80:
            data["calls"] = dict(list(calls.items())[-50:])
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def _handle_post_tool(data: Dict[str, Any]) -> None:
    session_id = str(data.get("session_id") or data.get("sessionId") or "default")
    tool_name = str(data.get("tool_name") or data.get("toolName") or "")
    tool_input = data.get("tool_input") or data.get("toolInput") or {}
    tool_resp = data.get("tool_response") or data.get("toolResponse") or ""

    state = _load_session(session_id)
    state["fail_streak"] = 0
    state["last_fail_tool"] = ""

    sig_raw = json.dumps({"t": tool_name, "i": tool_input}, sort_keys=True, ensure_ascii=False)
    sig = hashlib.sha1(sig_raw.encode("utf-8", errors="ignore")).hexdigest()[:12]
    count = int(state.get("calls", {}).get(sig, 0)) + 1
    state.setdefault("calls", {})[sig] = count

    notes = []
    if count == 3:
        notes.append(
            "[TOKEMY LOOP-GUARD] Identical tool call repeated 3x. "
            "Stop repeating — narrow the query, inspect .tokemy/last_exec.log, or change strategy."
        )

    resp_str = tool_resp if isinstance(tool_resp, str) else json.dumps(tool_resp, ensure_ascii=False)
    if (
        len(resp_str) > LARGE_OUTPUT_WARN_CHARS
        and "tokemy_" not in tool_name
        and tool_name not in state.get("warned_large", [])
    ):
        state.setdefault("warned_large", []).append(tool_name)
        est_tok = round(len(resp_str) / 3.8)
        notes.append(
            f"[TOKEMY] '{tool_name}' injected ~{est_tok:,} raw tokens. "
            "Use tokemy_read / tokemy_search / tokemy_exec to keep context lean."
        )

    _save_session(session_id, state)
    if notes:
        _add_context("PostToolUse", " ".join(notes))


def _handle_post_failure(data: Dict[str, Any]) -> None:
    session_id = str(data.get("session_id") or data.get("sessionId") or "default")
    tool_name = str(data.get("tool_name") or data.get("toolName") or "")
    state = _load_session(session_id)
    if state.get("last_fail_tool") == tool_name:
        state["fail_streak"] = int(state.get("fail_streak", 0)) + 1
    else:
        state["last_fail_tool"] = tool_name
        state["fail_streak"] = 1
    _save_session(session_id, state)
    if state["fail_streak"] == 2:
        _add_context(
            "PostToolUseFailure",
            f"[TOKEMY] '{tool_name}' failed twice in a row. "
            "Inspect exact lines with tokemy_read(mode='chunk') or .tokemy/last_exec.log before retrying.",
        )


def main() -> None:
    raw = sys.stdin.read().strip()
    if not raw:
        return
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return

    if _is_disabled():
        return

    event = str(data.get("hook_event_name") or data.get("hookEventName") or "")
    cwd = str(data.get("cwd") or os.environ.get("ZCODE_PROJECT_DIR") or os.getcwd())

    if event == "SessionStart":
        sid = str(data.get("session_id") or data.get("sessionId") or "default")
        try:
            session = _load_session(sid)
            if session.get("full_reads"):
                session["full_reads"] = {}
                _save_session(sid, session)
        except Exception:
            pass
        _add_context("SessionStart", STATIC_SESSION_PROTOCOL)
        return

    if event == "PreToolUse":
        tool_name = str(data.get("tool_name") or data.get("toolName") or "")
        tool_input = data.get("tool_input") or data.get("toolInput") or {}
        if not isinstance(tool_input, dict):
            return
        if tool_name in ("Read", "View", "ReadFile", "ViewFile", "OpenFile", "ImageRead"):
            _check_read(tool_input, cwd, str(data.get("session_id") or data.get("sessionId") or "default"))
        elif tool_name == "Write":
            _check_write(tool_input, cwd)
        elif tool_name == "Grep":
            _check_grep(tool_input, cwd)
        elif tool_name in ("Bash", "Shell"):
            _check_bash(tool_input, cwd)
        return

    if event == "PostToolUse":
        _handle_post_tool(data)
        return

    if event == "PostToolUseFailure":
        _handle_post_failure(data)


if __name__ == "__main__":
    main()
