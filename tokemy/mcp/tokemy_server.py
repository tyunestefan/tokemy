#!/usr/bin/env python3
"""Tokemy v2.0 — full-cycle (Read + Create + Edit + Output) token-economy MCP server for ZCode.

Pure Python stdlib MCP stdio server (Python >= 3.9, optional pypdf/python-pptx).
Key levers:
- Deterministic tools/list schema & outputs (zero timestamps/PIDs -> 96-99% GLM prefix cache).
- Unified @hard_cap decorator with head+tail preservation and data-URI / single-line guards.
- Read economy: auto AST outline with exact Lstart-Lend, direct symbol jump, combined search.
- Create/Write economy (GLM output = 14x cached input!):
  * tokemy_create: batch multi-file creation, zero-output clone-and-adapt (from_file + replace),
    and built-in scaffolds (template + vars) with automatic syntax validation.
  * tokemy_patch: zero-echo edits via symbol, start_line..end_line, after_line/before_line,
    multi-file replace_all, plus fuzzy target fallback and automatic syntax validation.
- Shell economy: rtk-style test/install compression + deterministic tee to .tokemy/last_exec.log.
- Handoff checkpoints (.tokemy/state.json) + input/output savings ledger & prefix audit.
"""

import ast
import csv
import difflib
import fnmatch
import functools
import json
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

SERVER_NAME = "tokemy"
SERVER_VERSION = "2.0.0"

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
DOC_EXT = {".pdf", ".pptx", ".ppt", ".docx", ".xlsx"}
LOCK_FILES = {
    "package-lock.json", "pnpm-lock.yaml", "poetry.lock", "Cargo.lock",
    "yarn.lock", "composer.lock", "Pipfile.lock", "uv.lock", "bun.lockb",
    "Gemfile.lock", "Podfile.lock",
}
SKIP_DIRS = {
    "node_modules", ".git", "__pycache__", ".venv", "venv", "dist", "build",
    ".tokemy_venv", ".next", ".nuxt", "target", ".cache", ".pytest_cache",
    ".mypy_cache", ".ruff_cache", "coverage", "vendor",
}

MAX_CHUNK_LINES = 220
AUTO_OUTLINE_LINE_THRESHOLD = 120
MAX_OVERWRITE_LINES = 40
MAX_LINE_CHARS = 260
DEFAULT_MAX_OUTPUT_CHARS = 3600
EXEC_TIMEOUT_SEC = int(os.environ.get("TOKEMY_EXEC_TIMEOUT", "45") or "45")

ANSI_RE = re.compile(
    r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[()][0-9A-B]"
)
DATA_URI_RE = re.compile(r"data:[a-zA-Z0-9/+.-]+;base64,[A-Za-z0-9+/=]{80,}")
SMART_CHAR_MAP = str.maketrans({
    "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"',
    "\u2013": "-", "\u2014": "-", "\u00a0": " ",
})

SCAFFOLD_TEMPLATES: Dict[str, str] = {
    "py-module": (
        '"""{doc}"""\n\n'
        "from typing import Any\n\n\n"
        "def {name}() -> Any:\n"
        "    raise NotImplementedError\n"
    ),
    "py-test": (
        "import pytest\n"
        "from {module} import {target}\n\n\n"
        "def test_{target}_basic() -> None:\n"
        "    assert {target} is not None\n"
    ),
    "fastapi-router": (
        "from fastapi import APIRouter\n\n"
        'router = APIRouter(prefix="{prefix}", tags=["{name}"])\n\n\n'
        '@router.get("/")\n'
        "async def list_{name}() -> dict:\n"
        '    return {{"items": []}}\n'
    ),
    "ts-react": (
        "import React from 'react';\n\n"
        "export interface {name}Props {{\n"
        "  {props}\n"
        "}}\n\n"
        "export const {name}: React.FC<{name}Props> = (props) => {{\n"
        "  return <div>{name}</div>;\n"
        "}};\n"
    ),
    "ts-module": (
        "export interface {name}Options {{\n"
        "  enabled?: boolean;\n"
        "}}\n\n"
        "export function create{name}(options: {name}Options = {{}}) {{\n"
        "  return {{ ...options }};\n"
        "}}\n"
    ),
    "html-page": (
        "<!doctype html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '  <meta charset="utf-8" />\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1" />\n'
        "  <title>{title}</title>\n"
        "</head>\n"
        "<body>\n"
        "  <main id=\"app\"></main>\n"
        "</body>\n"
        "</html>\n"
    ),
    "dockerfile-py": (
        "FROM python:3.12-slim\n"
        "WORKDIR /app\n"
        "COPY requirements.txt .\n"
        "RUN pip install --no-cache-dir -r requirements.txt\n"
        "COPY . .\n"
        "EXPOSE {port}\n"
        'CMD ["python3", "{entry}"]\n'
    ),
    "dockerfile-node": (
        "FROM node:22-alpine\n"
        "WORKDIR /app\n"
        "COPY package*.json ./\n"
        "RUN npm ci --omit=dev\n"
        "COPY . .\n"
        "EXPOSE {port}\n"
        'CMD ["npm", "start"]\n'
    ),
    "gitignore": (
        "node_modules/\n.venv/\nvenv/\n__pycache__/\n*.pyc\n"
        "dist/\nbuild/\n.next/\n.DS_Store\n.env\n.tokemy/\n"
    ),
}


def _max_output_chars() -> int:
    raw = os.environ.get("TOKEMY_MAX_CHARS", "")
    try:
        val = int(raw)
        return max(1200, min(val, 12000))
    except ValueError:
        return DEFAULT_MAX_OUTPUT_CHARS


def _plugin_data_dir() -> Path:
    base = (
        os.environ.get("ZCODE_PLUGIN_DATA")
        or os.environ.get("CLAUDE_PLUGIN_DATA")
        or os.path.join(os.path.expanduser("~"), ".zcode", "tokemy")
    )
    path = Path(base)
    path.mkdir(parents=True, exist_ok=True)
    return path


def _record_savings(
    tool: str, raw_chars: int, out_chars: int, note: str = "", kind: str = "input"
) -> None:
    saved_chars = max(0, raw_chars - out_chars)
    if saved_chars <= 0 and raw_chars <= 0:
        return
    try:
        ledger = _plugin_data_dir() / "ledger.jsonl"
        if ledger.exists() and ledger.stat().st_size > 4 * 1024 * 1024:
            rotated = ledger.with_suffix(".jsonl.1")
            if rotated.exists():
                rotated.unlink()
            ledger.rename(rotated)
        entry = {
            "tool": tool,
            "kind": kind,
            "raw_chars": int(raw_chars),
            "out_chars": int(out_chars),
            "saved_tokens": int(round(saved_chars / 3.8)),
            "note": note[:80],
        }
        with ledger.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _abs(path: str) -> str:
    return os.path.abspath(os.path.expanduser(path))


def _rel_display(path: str) -> str:
    try:
        rel = os.path.relpath(path, os.getcwd())
        if not rel.startswith("..") and len(rel) < len(path):
            return rel.replace("\\", "/")
    except ValueError:
        pass
    return os.path.basename(path) or path


def _sanitize_data_uris(text: str) -> str:
    return DATA_URI_RE.sub(lambda match: f"[data-uri:{len(match.group(0))}c]", text)


def _clip(text: str, width: int = MAX_LINE_CHARS) -> str:
    text = _sanitize_data_uris(text)
    return text if len(text) <= width else text[:width] + " …[cut]"


def _clip_lines(text: str, width: int = MAX_LINE_CHARS) -> str:
    return "\n".join(_clip(line, width) for line in text.splitlines())


def _head_tail_cap(text: str, limit: Optional[int] = None, tee_hint: str = "") -> str:
    cap = limit or _max_output_chars()
    text = _sanitize_data_uris(text)
    if len(text) <= cap:
        return text
    head_budget = int(cap * 0.30)
    tail_budget = int(cap * 0.62)
    skipped = len(text) - head_budget - tail_budget
    marker = f"\n…[TOKEMY-CAP: skipped {skipped} chars"
    if tee_hint:
        marker += f" | full -> {tee_hint}"
    marker += "]…\n"
    head = text[:head_budget].rstrip("\n")
    tail = text[-tail_budget:].lstrip("\n")
    return head + marker + tail


def hard_cap(fn: Callable[..., str]) -> Callable[..., str]:
    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> str:
        result = str(fn(*args, **kwargs))
        return _head_tail_cap(result)
    return wrapper


def strip_ansi(text: str) -> str:
    cleaned = ANSI_RE.sub("", text)
    cleaned = re.sub(r"[^\n]*\r(?!\n)", "", cleaned)
    cleaned = cleaned.replace("\r\n", "\n").replace("\r", "\n")
    return re.sub(r"\n{3,}", "\n\n", cleaned)


def _collapse_duplicates(lines: List[str]) -> List[str]:
    out: List[str] = []
    idx = 0
    total = len(lines)
    while idx < total:
        line = lines[idx]
        run = 1
        while idx + run < total and lines[idx + run] == line and line.strip():
            run += 1
        out.append(line if run == 1 else f"{line} [x{run}]")
        idx += run
    return out


def _write_last_log(filename: str, content: str) -> str:
    log_dir = Path(os.getcwd()) / ".tokemy"
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        target = log_dir / filename
        target.write_text(content, encoding="utf-8", errors="replace")
        return f".tokemy/{filename}"
    except OSError:
        fallback = _plugin_data_dir() / filename
        try:
            fallback.write_text(content, encoding="utf-8", errors="replace")
            return str(fallback)
        except OSError:
            return ""


# ---------- Lockfiles & Guards ----------

def lockfile_summary(path: str) -> str:
    try:
        size = os.path.getsize(path)
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            head = fh.read(2_500_000)
    except OSError as exc:
        return f"[TOKEMY] cannot read lockfile: {exc}"
    name = os.path.basename(path)
    pkgs: List[str] = []
    if name == "package-lock.json":
        try:
            data = json.loads(head)
            keys = data.get("packages", {})
            pkgs = [k.replace("node_modules/", "") for k in keys if k not in ("", "packages")]
            if not pkgs:
                pkgs = list(data.get("dependencies", {}).keys())
        except Exception:
            pkgs = []
    elif name in ("Cargo.lock", "poetry.lock", "uv.lock"):
        pkgs = re.findall(r'^name = "([^"]+)"', head, re.M)
    elif name == "pnpm-lock.yaml":
        body = head.split("\npackages:\n", 1)[-1]
        pkgs = re.findall(r"^  '?/?([^:'@\s]+)@", body, re.M)
    elif name == "yarn.lock":
        pkgs = [k.split("@")[0].strip('"') for k in re.findall(r"^([^:\s#]+)@[^\s]*:", head, re.M)]
    elif name == "Pipfile.lock":
        try:
            data = json.loads(head)
            pkgs = sorted(set(data.get("default", {})) | set(data.get("develop", {})))
        except Exception:
            pkgs = []
    elif name == "composer.lock":
        try:
            data = json.loads(head)
            pkgs = [p.get("name", "") for p in data.get("packages", []) if isinstance(p, dict)]
        except Exception:
            pkgs = []
    seen = sorted(dict.fromkeys(p for p in pkgs if p))
    out = f"[TOKEMY-LOCK] {name}: {len(seen)} packages (body suppressed)\n" + ", ".join(seen[:160])
    if len(seen) > 160:
        out += f" …(+{len(seen) - 160})"
    _record_savings("tokemy_read:lockfile", size, len(out), name, kind="input")
    return out


def _is_minified(path: str) -> bool:
    low = os.path.basename(path).lower()
    return low.endswith((".min.js", ".min.css", ".js.map", ".css.map", ".bundle.js"))


# ---------- AST / Structural Outlines with Exact Line Ranges ----------

def _ast_unparse_sig(node: ast.AST) -> str:
    try:
        args = ast.unparse(node.args)  # type: ignore[attr-defined]
    except Exception:
        args = "…"
    returns = ""
    if getattr(node, "returns", None):
        try:
            returns = " -> " + ast.unparse(node.returns)  # type: ignore[attr-defined]
        except Exception:
            pass
    return f"({args}){returns}"


def _py_symbols(src: str) -> Tuple[List[str], List[Dict[str, Any]]]:
    try:
        tree = ast.parse(src)
    except SyntaxError as exc:
        return [f"[TOKEMY] Python AST error L{exc.lineno}: {exc.msg}"], []
    imports: List[str] = []
    lines: List[str] = []
    symbols: List[Dict[str, Any]] = []

    def doc1(node: ast.AST) -> str:
        doc = ast.get_docstring(node)  # type: ignore[arg-type]
        return " — " + _clip(doc.splitlines()[0], 90) if doc else ""

    def visit_body(body: List[ast.stmt], indent: int = 0, parent: str = "") -> None:
        pad = "  " * indent
        for node in body:
            if indent == 0 and isinstance(node, ast.Import):
                for alias in node.names:
                    imports.append(alias.name)
            elif indent == 0 and isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                imports.append(mod if mod else ".")
            elif isinstance(node, ast.ClassDef):
                end_ln = getattr(node, "end_lineno", node.lineno) or node.lineno
                bases = ""
                if node.bases:
                    try:
                        bases = "(" + ", ".join(ast.unparse(b) for b in node.bases) + ")"
                    except Exception:
                        pass
                qname = f"{parent}.{node.name}" if parent else node.name
                lines.append(f"{pad}class {node.name}{bases} [L{node.lineno}-L{end_ln}]{doc1(node)}")
                symbols.append({"name": node.name, "qname": qname, "start": node.lineno, "end": end_ln})
                visit_body(node.body, indent + 1, qname)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                end_ln = getattr(node, "end_lineno", node.lineno) or node.lineno
                prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
                qname = f"{parent}.{node.name}" if parent else node.name
                lines.append(
                    f"{pad}{prefix} {node.name}{_ast_unparse_sig(node)} [L{node.lineno}-L{end_ln}]{doc1(node)}"
                )
                symbols.append({"name": node.name, "qname": qname, "start": node.lineno, "end": end_ln})

    visit_body(tree.body)
    header: List[str] = []
    if imports:
        uniq = list(dict.fromkeys(imports))
        header.append(f"imports({len(uniq)}): " + ", ".join(uniq[:20]) + (" …" if len(uniq) > 20 else ""))
    return header + (lines or ["[TOKEMY] no definitions found"]), symbols


def _find_brace_end(lines: List[str], start_idx: int) -> int:
    depth = 0
    seen_open = False
    max_scan = min(len(lines), start_idx + 600)
    for idx in range(start_idx, max_scan):
        line = lines[idx]
        in_str: Optional[str] = None
        escaped = False
        for ch_idx, ch in enumerate(line):
            if escaped:
                escaped = False
                continue
            if ch == "\\" and in_str:
                escaped = True
                continue
            if in_str:
                if ch == in_str:
                    in_str = None
                continue
            if ch == "/" and ch_idx + 1 < len(line) and line[ch_idx + 1] == "/":
                break
            if ch in ("'", '"', "`"):
                in_str = ch
            elif ch == "{":
                depth += 1
                seen_open = True
            elif ch == "}":
                depth -= 1
                if seen_open and depth <= 0:
                    return idx + 1
        if not seen_open and idx > start_idx + 2 and (";" in line or "=>" not in line):
            return idx + 1
    return start_idx + 1


JS_TOP_RE = re.compile(
    r"^(?P<indent>[ \t]*)"
    r"(?:export\s+(?:default\s+)?)?"
    r"(?:declare\s+|abstract\s+|async\s+|public\s+|private\s+|protected\s+|static\s+|readonly\s+)*"
    r"(?:"
    r"(?P<kw>class|interface|type|enum|function\*?)\s+(?P<name>[A-Za-z_$][\w$]*)(?P<sig>[^\n{;]*)"
    r"|"
    r"(?P<vkw>const|let|var)\s+(?P<vname>[A-Za-z_$][\w$]*)\s*(?::[^=]+)?=\s*(?:async\s+)?(?:function\b|\([^)]*\)\s*(?::[^=]+)?=>|[A-Za-z_$][\w$]*\s*=>)"
    r")"
)
JS_METHOD_RE = re.compile(
    r"^(?P<indent>[ \t]{2,})"
    r"(?:(?:public|private|protected|static|async|readonly|override|get|set)\s+)*"
    r"(?P<name>[A-Za-z_$][\w$]*)\s*\((?P<args>[^)]*)\)\s*(?::\s*(?P<ret>[^{\n;]+))?\s*\{"
)
JS_KEYWORDS_IGNORE = {"if", "for", "while", "switch", "catch", "return"}


def _js_ts_symbols(src: str) -> Tuple[List[str], List[Dict[str, Any]]]:
    raw_lines = src.splitlines()
    imports = [ln for ln in raw_lines if re.match(r"^\s*import\s+", ln)]
    out: List[str] = []
    symbols: List[Dict[str, Any]] = []
    if imports:
        out.append(f"imports({len(imports)} lines)")
    class_end = -1
    class_name = ""
    for idx, line in enumerate(raw_lines):
        ln_no = idx + 1
        if ln_no > class_end:
            class_name = ""
            class_end = -1
        m_top = JS_TOP_RE.match(line)
        if m_top:
            indent_len = len(m_top.group("indent").expandtabs(2))
            if indent_len <= 2:
                kw = m_top.group("kw") or m_top.group("vkw")
                name = m_top.group("name") or m_top.group("vname")
                sig = (m_top.group("sig") or "").strip()[:80]
                end_ln = _find_brace_end(raw_lines, idx)
                if kw == "class":
                    class_name = name
                    class_end = end_ln
                desc = f"{kw} {name}" + (f" {sig}" if sig and kw != "const" else "")
                out.append(f"{desc} [L{ln_no}-L{end_ln}]")
                symbols.append({"name": name, "qname": name, "start": ln_no, "end": end_ln})
                continue
        if class_name and ln_no <= class_end:
            m_meth = JS_METHOD_RE.match(line)
            if m_meth:
                mname = m_meth.group("name")
                if mname not in JS_KEYWORDS_IGNORE:
                    args = _clip(m_meth.group("args").strip(), 60)
                    ret = (m_meth.group("ret") or "").strip()[:40]
                    end_ln = _find_brace_end(raw_lines, idx)
                    ret_s = f": {ret}" if ret else ""
                    out.append(f"  {mname}({args}){ret_s} [L{ln_no}-L{end_ln}]")
                    symbols.append({
                        "name": mname,
                        "qname": f"{class_name}.{mname}",
                        "start": ln_no,
                        "end": end_ln,
                    })
    return (out or ["[TOKEMY] no definitions found"]), symbols


GENERIC_BRACED_RE = re.compile(
    r"^(?P<indent>[ \t]*)"
    r"(?:pub(?:\([^)]*\))?\s+|public\s+|private\s+|protected\s+|internal\s+|static\s+|async\s+|export\s+|override\s+|virtual\s+|sealed\s+|abstract\s+)*"
    r"(?P<kw>func|fn|struct|enum|trait|impl|class|interface|record|namespace|module|def)\s+"
    r"(?:\([^)]*\)\s*)?(?P<name>[A-Za-z_][\w:<>,.*&]*)"
)


def _generic_code_symbols(src: str) -> Tuple[List[str], List[Dict[str, Any]]]:
    raw_lines = src.splitlines()
    out: List[str] = []
    symbols: List[Dict[str, Any]] = []
    for idx, line in enumerate(raw_lines):
        match = GENERIC_BRACED_RE.match(line)
        if not match:
            continue
        indent = match.group("indent")
        if len(indent.expandtabs(2)) > 4:
            continue
        ln_no = idx + 1
        end_ln = _find_brace_end(raw_lines, idx) if "{" in line or (idx + 1 < len(raw_lines) and "{" in raw_lines[idx + 1]) else ln_no
        name = match.group("name")
        out.append(f"{indent}{_clip(line.strip(), 110)} [L{ln_no}-L{end_ln}]")
        symbols.append({"name": name, "qname": name, "start": ln_no, "end": end_ln})
        if len(out) >= 90:
            out.append("…(truncated at 90 symbols)")
            break
    return out, symbols


def _json_outline(src: str, is_ipynb: bool = False) -> str:
    try:
        data = json.loads(src)
    except Exception as exc:
        return f"[TOKEMY] JSON parse failed: {exc}"
    if is_ipynb and isinstance(data, dict) and isinstance(data.get("cells"), list):
        cells = data["cells"]
        rows = [f"notebook: {len(cells)} cells"]
        for idx, cell in enumerate(cells[:80]):
            ctype = cell.get("cell_type", "?")
            source = cell.get("source", [])
            text = "".join(source) if isinstance(source, list) else str(source)
            nlines = len(text.splitlines())
            first = _clip((text.splitlines()[0] if text.splitlines() else "").strip(), 80)
            rows.append(f"  [{idx}] {ctype} ({nlines}L): {first}")
        if len(cells) > 80:
            rows.append(f"  …(+{len(cells) - 80} cells)")
        return "\n".join(rows)

    def shape(val: Any, depth: int = 0) -> str:
        if isinstance(val, dict):
            if depth >= 2 or len(val) > 40:
                return f"dict({len(val)} keys)"
            inner = "\n".join(
                f"{'  ' * (depth + 1)}{k}: {shape(v, depth + 1)}"
                for k, v in list(val.items())[:25]
            )
            more = f"\n{'  ' * (depth + 1)}…(+{len(val) - 25} keys)" if len(val) > 25 else ""
            return "{\n" + inner + more + "\n" + "  " * depth + "}"
        if isinstance(val, list):
            sample = shape(val[0], depth + 1) if val else "empty"
            return f"list[{len(val)}] of {sample}"
        rep = repr(val)
        return rep if len(rep) <= 50 else f"{type(val).__name__}({len(str(val))}c)"

    return shape(data)


def _extract_outline_and_symbols(path: str, src: str) -> Tuple[str, List[Dict[str, Any]]]:
    ext = os.path.splitext(path)[1].lower()
    if ext == ".py":
        lines, syms = _py_symbols(src)
        return "\n".join(lines), syms
    if ext in (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"):
        lines, syms = _js_ts_symbols(src)
        return "\n".join(lines), syms
    if ext in (".json", ".geojson", ".ipynb", ".jsonc", ".har"):
        return _json_outline(src, is_ipynb=(ext == ".ipynb")), []
    if ext in (".md", ".markdown", ".rst"):
        heads = [
            f"L{idx + 1}: {_clip(line.strip(), 110)}"
            for idx, line in enumerate(src.splitlines())
            if re.match(r"^\s*#{1,4}\s+\S", line)
        ]
        return ("\n".join(heads[:80]) or "[TOKEMY] no headings found"), []
    if ext in (".yml", ".yaml", ".toml", ".ini"):
        keys = [
            f"L{idx + 1}: {_clip(line.rstrip(), 100)}"
            for idx, line in enumerate(src.splitlines())
            if re.match(r"^(?:[A-Za-z0-9_.-]+\s*:|\[[^\]]+\])", line)
        ]
        return ("\n".join(keys[:80]) or "[TOKEMY] no top-level keys found"), []
    if ext in (".css", ".scss", ".less"):
        sels = [
            f"L{idx + 1}: {_clip(line.strip(), 100)}"
            for idx, line in enumerate(src.splitlines())
            if re.match(r"^\s*(?:@media|@keyframes|[.#a-zA-Z][\w\s,.:>*+~#-]{0,80})\{\s*$", line)
        ]
        return ("\n".join(sels[:80]) or "[TOKEMY] no selectors found"), []
    lines, syms = _generic_code_symbols(src)
    if lines:
        return "\n".join(lines), syms
    raw_lines = src.splitlines()
    preview = [f"L{i + 1}: {_clip(l, 120)}" for i, l in enumerate(raw_lines[:20])]
    return "\n".join(preview) + (f"\n…(+{len(raw_lines) - 20} lines)" if len(raw_lines) > 20 else ""), []


# ---------- HTML / CSV / PDF / PPTX ----------

class _HTMLTextExtractor(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "template"}
    BLOCK = {"p", "div", "br", "li", "tr", "section", "article", "h1", "h2", "h3", "h4", "ul", "table"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: List[str] = []
        self.links: List[str] = []
        self.heads: List[str] = []
        self.skip = 0
        self.in_h: Optional[str] = None
        self.buf: List[str] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        if tag in self.SKIP:
            self.skip += 1
        if tag in self.BLOCK:
            self.parts.append("\n")
        if tag in ("h1", "h2", "h3", "h4"):
            self.in_h = tag
            self.buf = []
        if tag == "a":
            for key, val in attrs:
                if key == "href" and val:
                    self.links.append(val[:80])

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        if tag == self.in_h:
            title = " ".join("".join(self.buf).split())
            if title:
                self.heads.append(f"{tag.upper()}: {title[:110]}")
            self.in_h = None

    def handle_data(self, data: str) -> None:
        if not self.skip:
            self.parts.append(data)
            if self.in_h:
                self.buf.append(data)


def _read_html(path: str, mode: str) -> str:
    raw = open(path, "r", encoding="utf-8", errors="replace").read(1_500_000)
    parser = _HTMLTextExtractor()
    parser.feed(raw)
    name = _rel_display(path)
    if mode == "outline":
        uniq_links = list(dict.fromkeys(parser.links))[:25]
        body = "\n".join(parser.heads[:35]) + f"\n\nLINKS ({len(parser.links)}):\n" + "\n".join(uniq_links)
        out = f"[TOKEMY-HTML-OUTLINE] {name}\n{body}"
    else:
        text = "\n".join(" ".join(ln.split()) for ln in "".join(parser.parts).splitlines() if ln.strip())
        out = f"[TOKEMY-HTML] {name} ({len(raw)} raw chars)\n{text}"
    _record_savings("tokemy_read:html", len(raw), min(len(out), _max_output_chars()), name, kind="input")
    return out


def _read_csv(path: str, max_rows: int) -> str:
    ext = os.path.splitext(path)[1].lower()
    delim = "\t" if ext == ".tsv" else ","
    size = os.path.getsize(path)
    max_rows = max(1, min(max_rows, 40))
    with open(path, "r", newline="", encoding="utf-8", errors="replace") as fh:
        rdr = csv.reader(fh, delimiter=delim)
        header = next(rdr, [])
        sample: List[List[str]] = []
        rest = 0
        for row in rdr:
            if len(sample) < max_rows:
                sample.append(row)
            rest += 1
    ncols = len(header)
    shown = [", ".join(_clip(c.strip(), 32) for c in row[:min(ncols or 8, 10)]) for row in sample]
    body = "\n".join(f"{i + 1}. {s}" for i, s in enumerate(shown))
    tail = f"\n…(+{rest - len(sample)} rows)" if rest > len(sample) else ""
    out = (
        f"[TOKEMY-CSV] {_rel_display(path)}: {ncols} cols x {rest + 1} rows (showing {len(sample)})\n"
        f"HEAD: {_clip(', '.join(header[:10]), 160)}\n{body}{tail}"
    )
    _record_savings("tokemy_read:csv", size, len(out), _rel_display(path), kind="input")
    return out


def _read_doc(path: str, page: int) -> str:
    ext = os.path.splitext(path)[1].lower()
    name = _rel_display(path)
    try:
        if ext == ".pdf":
            from pypdf import PdfReader  # type: ignore
            reader = PdfReader(path)
            total = len(reader.pages)
            if not (1 <= page <= total):
                return f"[TOKEMY-DOC] out of range: page {page} / {total}"
            text = reader.pages[page - 1].extract_text() or "(no text layer)"
            out = f"[TOKEMY-DOC] {name} page {page}/{total}\n" + _clip_lines(text[:2800])
            _record_savings("tokemy_read:pdf", os.path.getsize(path), len(out), name, kind="input")
            return out
        if ext in (".pptx", ".ppt"):
            from pptx import Presentation  # type: ignore
            prs = Presentation(path)
            total = len(prs.slides)
            if not (1 <= page <= total):
                return f"[TOKEMY-DOC] out of range: slide {page} / {total}"
            parts: List[str] = []
            for shape in prs.slides[page - 1].shapes:
                if shape.has_text_frame:
                    txt = shape.text_frame.text.strip()
                    if txt:
                        parts.append(txt)
            body = "\n---\n".join(parts)[:2800] or "(no text)"
            out = f"[TOKEMY-DOC] {name} slide {page}/{total}\n" + _clip_lines(body)
            _record_savings("tokemy_read:pptx", os.path.getsize(path), len(out), name, kind="input")
            return out
        if ext == ".docx":  # stdlib extraction — no python-pptx needed
            import zipfile as _zf
            xml = _zf.ZipFile(path).read("word/document.xml").decode("utf-8", "replace")
            paras = ["".join(_DOCX_T_RE.findall(p)) for p in xml.split("</w:p>")]
            text = "\n".join(x for x in (s.strip() for s in paras) if x)
            page_text = text[(page - 1) * 2500: page * 2500] or "(end of document)"
            out = f"[TOKEMY-DOC] {name} chunk {page} (~2500 chars/page)\n" + _clip_lines(page_text)
            _record_savings("tokemy_read:docx", os.path.getsize(path), len(out), name, kind="input")
            return out
        if ext == ".xlsx":  # stdlib summary — no openpyxl needed
            import zipfile as _zf
            with _zf.ZipFile(path) as z:
                names = z.namelist()
                sheets = [n for n in names if _XLSX_SHEET_RE.match(n)]
                strings = []
                if "xl/sharedStrings.xml" in names:
                    strings = _SHARED_T_RE.findall(z.read("xl/sharedStrings.xml").decode("utf-8", "replace"))
            out = f"[TOKEMY-DOC] {name}: {len(sheets)} sheet(s), {len(strings)} unique strings\n" + _clip_lines(" | ".join(strings[:60]))
            _record_savings("tokemy_read:xlsx", os.path.getsize(path), len(out), name, kind="input")
            return out
    except ImportError as exc:
        return f"[TOKEMY-DOC] missing optional package: {exc}. Install: pip install pypdf python-pptx"
    except Exception as exc:
        return f"[TOKEMY-DOC] failed: {exc}"
    return f"[TOKEMY-DOC] unsupported doc type {ext}"


# ---------- Shared Syntax Validator ----------

def _validate_syntax(path: str, src: str) -> str:
    ext = os.path.splitext(path)[1].lower()
    if ext == ".py":
        try:
            ast.parse(src, filename=path)
            return "syntax:OK"
        except SyntaxError as exc:
            return f"SYNTAX-ERR L{exc.lineno}: {exc.msg}"
    if ext == ".json":
        try:
            json.loads(src)
            return "syntax:OK"
        except json.JSONDecodeError as exc:
            return f"SYNTAX-ERR L{exc.lineno}: {exc.msg}"
    if ext == ".toml":
        try:
            import tomllib  # type: ignore
            tomllib.loads(src)
            return "syntax:OK"
        except ImportError:
            return ""
        except Exception as exc:
            return f"SYNTAX-ERR: {exc}"
    if ext in (".xml", ".svg"):
        try:
            ET.fromstring(src)
            return "syntax:OK"
        except ET.ParseError as exc:
            return f"SYNTAX-ERR: {exc}"
    if ext in (".js", ".mjs", ".cjs"):
        node_bin = shutil.which("node")
        if node_bin:
            try:
                proc = subprocess.run(
                    [node_bin, "--check", path], capture_output=True, text=True, timeout=3
                )
                if proc.returncode == 0:
                    return "syntax:OK"
                err_line = (proc.stderr.strip().splitlines() or ["syntax error"])[-1]
                return f"SYNTAX-ERR: {_clip(err_line, 120)}"
            except Exception:
                return ""
    return ""


# ---------- TOOL 1: tokemy_read ----------

@hard_cap
def tokemy_read(
    path: str,
    mode: str = "auto",
    start_line: int = 1,
    end_line: int = 120,
    symbol: str = "",
    page: int = 1,
    max_rows: int = 12,
) -> str:
    abs_path = _abs(path)
    base = os.path.basename(abs_path)
    ext = os.path.splitext(abs_path)[1].lower()
    if not os.path.isfile(abs_path):
        return f"[TOKEMY] file not found: {path}"
    if base in LOCK_FILES:
        return lockfile_summary(abs_path)
    if ext in DOC_EXT:
        return _read_doc(abs_path, page)
    if ext in BINARY_EXT:
        return f"[TOKEMY-BLOCK] '{base}' is binary ({ext}). Direct read blocked."
    if _is_minified(abs_path) and mode in ("auto", "outline"):
        size = os.path.getsize(abs_path)
        return (
            f"[TOKEMY-BLOCK] '{base}' looks minified/sourcemap ({size} bytes). "
            f"Use tokemy_search or tokemy_read(mode='chunk', start_line=1, end_line=20)."
        )
    if mode == "meta":
        size = os.path.getsize(abs_path)
        with open(abs_path, "rb") as fh:
            nlines = sum(chunk.count(b"\n") for chunk in iter(lambda: fh.read(1 << 16), b""))
        return f"[TOKEMY-META] {_rel_display(abs_path)} | {size} bytes | {nlines} lines | ext={ext or 'none'}"
    if ext in (".html", ".htm") and mode in ("auto", "outline", "text"):
        return _read_html(abs_path, "outline" if mode == "outline" else "text")
    if ext in (".csv", ".tsv") and mode in ("auto", "outline", "text"):
        return _read_csv(abs_path, max_rows)

    try:
        with open(abs_path, "r", encoding="utf-8", errors="replace") as fh:
            all_lines = fh.readlines()
    except OSError as exc:
        return f"[TOKEMY] read failed: {exc}"

    total = len(all_lines)
    raw_chars = sum(len(l) for l in all_lines)
    name = _rel_display(abs_path)

    if symbol or mode == "symbol":
        if not symbol:
            return "[TOKEMY] mode='symbol' requires non-empty `symbol` name."
        src = "".join(all_lines[:25000])
        _, syms = _extract_outline_and_symbols(abs_path, src)
        matches = [s for s in syms if s["qname"] == symbol or s["name"] == symbol]
        if not matches:
            matches = [s for s in syms if symbol.lower() in s["qname"].lower()]
        if not matches:
            return f"[TOKEMY-SYM] symbol '{symbol}' not found in {name}. Run mode='outline' to inspect symbols."
        chosen = matches[0]
        s_start = max(1, chosen["start"])
        s_end = min(total, chosen["end"], s_start + MAX_CHUNK_LINES - 1)
        body = "\n".join(f"{i}: {_clip(all_lines[i - 1].rstrip(chr(10)))}" for i in range(s_start, s_end + 1))
        extra = f" (+{len(matches) - 1} other matches)" if len(matches) > 1 else ""
        out = f"[TOKEMY-SYM] {name}::{chosen['qname']} L{s_start}-L{s_end}/{total}{extra}\n{body}"
        _record_savings("tokemy_read:symbol", raw_chars, len(out), f"{name}:{symbol}", kind="input")
        return out

    explicit_range = (start_line != 1 or end_line != 120)
    use_outline = (
        mode == "outline"
        or (mode == "auto" and not explicit_range and total > AUTO_OUTLINE_LINE_THRESHOLD)
    )
    if use_outline:
        src = "".join(all_lines[:25000])
        skeleton, _ = _extract_outline_and_symbols(abs_path, src)
        out = (
            f"[TOKEMY-OUTLINE] {name} ({total} lines; use mode='chunk' or symbol='...' for body)\n"
            f"{skeleton}"
        )
        _record_savings("tokemy_read:outline", raw_chars, min(len(out), _max_output_chars()), name, kind="input")
        return out

    s_start = max(1, start_line)
    s_end = min(end_line, s_start + MAX_CHUNK_LINES - 1, total)
    numbered = [f"{i}: {_clip(all_lines[i - 1].rstrip(chr(10)))}" for i in range(s_start, s_end + 1)]
    body = re.sub(r"\n{3,}", "\n\n", "\n".join(numbered))
    out = f"[TOKEMY-CHUNK] {name} L{s_start}-L{s_end}/{total}\n{body}"
    if raw_chars > len(out):
        _record_savings("tokemy_read:chunk", raw_chars, len(out), name, kind="input")
    return out


# ---------- TOOL 2: tokemy_search ----------

def _py_search_fallback(
    pattern: str, root: str, glob_pat: str, max_results: int, context: int
) -> Tuple[List[Tuple[str, int, List[str]]], int]:
    try:
        regex = re.compile(pattern)
    except re.error:
        regex = re.compile(re.escape(pattern))
    grouped: List[Tuple[str, int, List[str]]] = []
    total_hits = 0
    for cur_dir, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".tokemy")]
        for fname in sorted(files):
            if fname in LOCK_FILES or _is_minified(fname):
                continue
            ext = os.path.splitext(fname)[1].lower()
            if ext in BINARY_EXT:
                continue
            fpath = os.path.join(cur_dir, fname)
            rel = os.path.relpath(fpath, root).replace("\\", "/")
            if glob_pat and not (fnmatch.fnmatch(fname, glob_pat) or fnmatch.fnmatch(rel, glob_pat)):
                continue
            try:
                if os.path.getsize(fpath) > 1_500_000:
                    continue
                with open(fpath, "r", encoding="utf-8", errors="replace") as fh:
                    lines = fh.readlines()
            except OSError:
                continue
            for idx, line in enumerate(lines):
                if regex.search(line):
                    total_hits += 1
                    if len(grouped) < max_results:
                        lo = max(0, idx - context)
                        hi = min(len(lines), idx + context + 1)
                        snip = [
                            f"  {'>' if j == idx else ' '}L{j + 1}: {_clip(lines[j].rstrip(), 180)}"
                            for j in range(lo, hi)
                        ]
                        grouped.append((rel, idx + 1, snip))
    return grouped, total_hits


@hard_cap
def tokemy_search(
    pattern: str,
    dir: str = ".",
    glob: str = "",
    max_results: int = 12,
    context: int = 1,
) -> str:
    root = _abs(dir)
    max_results = max(1, min(max_results, 30))
    context = max(0, min(context, 3))
    rg_bin = shutil.which("rg")
    hits_by_file: Dict[str, List[str]] = {}
    total_hits = 0
    raw_len = 0

    if rg_bin:
        cmd = [
            rg_bin, "-n", "--no-heading", "--max-columns", "220", "--max-count", "8",
            "-g", "!node_modules", "-g", "!.git", "-g", "!*.venv*", "-g", "!venv",
            "-g", "!*lock*", "-g", "!*.min.*", "-g", "!*.map", "-g", "!dist",
            "-g", "!build", "-g", "!.next", "-g", "!target", "-g", "!.tokemy",
        ]
        if glob:
            cmd.extend(["-g", glob])
        if context > 0:
            cmd.extend(["-C", str(context)])
        cmd.extend(["--", pattern, root])
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
            raw_len = len(proc.stdout)
            if proc.returncode in (0, 1):
                blocks = proc.stdout.split("\n--\n") if context > 0 else proc.stdout.splitlines()
                shown = 0
                for block in blocks:
                    if not block.strip():
                        continue
                    total_hits += 1
                    if shown >= max_results:
                        continue
                    block_lines = block.splitlines()
                    if not block_lines:
                        continue
                    first = block_lines[0]
                    sep = ":" if ":" in first else "-"
                    parts = first.split(sep, 2)
                    if len(parts) < 3:
                        continue
                    fpath = _rel_display(parts[0])
                    formatted: List[str] = []
                    for bline in block_lines:
                        m = re.match(r"^(.*?)([:-])(\d+)\2(.*)$", bline)
                        if m:
                            mark = ">" if m.group(2) == ":" else " "
                            formatted.append(f"  {mark}L{m.group(3)}: {_clip(m.group(4), 180)}")
                    if formatted:
                        hits_by_file.setdefault(fpath, []).append("\n".join(formatted))
                        shown += 1
            else:
                rg_bin = None
        except Exception:
            rg_bin = None

    if not rg_bin:
        items, total_hits = _py_search_fallback(pattern, root, glob, max_results, context)
        raw_len = total_hits * 120
        for rel, _, snip in items:
            hits_by_file.setdefault(rel, []).append("\n".join(snip))

    if not hits_by_file:
        return f"[TOKEMY-SEARCH] 0 hits for {pattern!r}" + (f" (glob={glob})" if glob else "")

    rendered: List[str] = []
    for fpath, snippets in hits_by_file.items():
        rendered.append(f"{fpath} ({len(snippets)}):")
        rendered.extend(snippets)
    shown_count = sum(len(v) for v in hits_by_file.values())
    extra = f" | +{total_hits - shown_count} more (narrow pattern/glob)" if total_hits > shown_count else ""
    out = f"[TOKEMY-SEARCH] {pattern!r}: showing {shown_count}/{total_hits}{extra}\n" + "\n".join(rendered)
    if raw_len > len(out):
        _record_savings("tokemy_search", raw_len, len(out), pattern, kind="input")
    return out


# ---------- TOOL 3: tokemy_create (Output-Token Saver for File Creation) ----------

class _SafeDict(dict):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def _create_one_file(spec: Dict[str, Any], default_overwrite: bool) -> str:
    raw_path = str(spec.get("path") or "").strip()
    if not raw_path:
        return "ERR: missing path"
    abs_path = _abs(raw_path)
    base = os.path.basename(abs_path)
    ext = os.path.splitext(abs_path)[1].lower()
    if base in LOCK_FILES or ext in BINARY_EXT:
        return f"BLOCKED {base}: lockfile/binary"

    overwrite = bool(spec.get("overwrite", default_overwrite))
    if os.path.isfile(abs_path) and not overwrite:
        try:
            existing_lines = sum(1 for _ in open(abs_path, "rb"))
        except OSError:
            existing_lines = 999
        if existing_lines > MAX_OVERWRITE_LINES:
            return (
                f"BLOCKED {_rel_display(abs_path)}: exists ({existing_lines}L). "
                "Use tokemy_patch instead of full rewrite (or pass overwrite=true)."
            )

    from_file = str(spec.get("from_file") or "").strip()
    template = str(spec.get("template") or "").strip()
    content = spec.get("content")
    origin_note = ""
    emitted_chars = 0

    if from_file:
        src_abs = _abs(from_file)
        if not os.path.isfile(src_abs):
            return f"ERR {_rel_display(abs_path)}: from_file not found ({from_file})"
        try:
            body = Path(src_abs).read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return f"ERR {_rel_display(abs_path)}: {exc}"
        replacements = spec.get("replace") or []
        rep_count = 0
        for pair in replacements:
            if isinstance(pair, (list, tuple)) and len(pair) == 2:
                old_s, new_s = str(pair[0]), str(pair[1])
                if old_s:
                    rep_count += body.count(old_s)
                    body = body.replace(old_s, new_s)
                    emitted_chars += len(old_s) + len(new_s) + 8
        if content:
            body = body.rstrip("\n") + "\n\n" + str(content)
            emitted_chars += len(str(content))
        origin_note = f", cloned from {_rel_display(src_abs)} ({rep_count} repl)"
        _record_savings(
            "tokemy_create:clone", len(body), emitted_chars, _rel_display(abs_path), kind="output"
        )
    elif template:
        tpl = SCAFFOLD_TEMPLATES.get(template)
        if not tpl:
            avail = ", ".join(sorted(SCAFFOLD_TEMPLATES))
            return f"ERR {_rel_display(abs_path)}: unknown template '{template}' (available: {avail})"
        vmap = _SafeDict({
            "name": Path(abs_path).stem,
            "doc": f"{Path(abs_path).stem} module.",
            "module": "app",
            "target": "main",
            "prefix": f"/{Path(abs_path).stem}",
            "props": "className?: string;",
            "title": Path(abs_path).stem,
            "port": "8000",
            "entry": "main.py",
        })
        user_vars = spec.get("vars") or {}
        if isinstance(user_vars, dict):
            vmap.update({str(k): str(v) for k, v in user_vars.items()})
        body = tpl.format_map(vmap)
        if content:
            body = body.rstrip("\n") + "\n\n" + str(content)
        origin_note = f", template={template}"
        _record_savings(
            "tokemy_create:template", len(body), len(str(user_vars)) + 24, template, kind="output"
        )
    elif content is not None:
        body = str(content)
    else:
        return f"ERR {_rel_display(abs_path)}: provide content, from_file, or template"

    try:
        Path(abs_path).parent.mkdir(parents=True, exist_ok=True)
        Path(abs_path).write_text(body, encoding="utf-8", errors="surrogateescape")
    except OSError as exc:
        return f"ERR {_rel_display(abs_path)}: write failed: {exc}"

    nlines = body.count("\n") + (1 if body and not body.endswith("\n") else 0)
    syn = _validate_syntax(abs_path, body)
    syn_part = f" [{syn}]" if syn else ""
    return f"OK {_rel_display(abs_path)} ({nlines}L{origin_note}){syn_part}"


@hard_cap
def tokemy_create(
    files: Optional[List[Dict[str, Any]]] = None,
    path: str = "",
    content: Optional[str] = None,
    from_file: str = "",
    replace: Optional[List[List[str]]] = None,
    template: str = "",
    vars: Optional[Dict[str, str]] = None,
    overwrite: bool = False,
) -> str:
    items: List[Dict[str, Any]] = []
    if files:
        items = list(files)
    elif path:
        items = [{
            "path": path,
            "content": content,
            "from_file": from_file,
            "replace": replace or [],
            "template": template,
            "vars": vars or {},
            "overwrite": overwrite,
        }]
    else:
        avail = ", ".join(sorted(SCAFFOLD_TEMPLATES))
        return f"[TOKEMY-CREATE] provide files=[...] or path. Templates: {avail}"

    results: List[str] = []
    ok_count = 0
    for spec in items[:20]:
        res = _create_one_file(spec, overwrite)
        if res.startswith("OK "):
            ok_count += 1
        results.append(res)
    if len(items) > 1:
        _record_savings(
            "tokemy_create:batch", len(items) * 700, 180, f"{ok_count}/{len(items)} files", kind="output"
        )
    return f"[TOKEMY-CREATE {ok_count}/{len(items)}]\n" + "\n".join(results)


# ---------- TOOL 4: tokemy_patch (Zero-Echo + Batch + Fuzzy + Syntax Validation) ----------

def _normalize_fuzzy_line(line: str) -> str:
    return re.sub(r"\s+", " ", line.translate(SMART_CHAR_MAP).strip())


def _find_fuzzy_span(src_lines: List[str], target_lines: List[str]) -> List[Tuple[int, int]]:
    norm_target = [_normalize_fuzzy_line(l) for l in target_lines]
    if not any(norm_target):
        return []
    win = len(norm_target)
    matches: List[Tuple[int, int]] = []
    for start in range(0, len(src_lines) - win + 1):
        ok = True
        for offset in range(win):
            if _normalize_fuzzy_line(src_lines[start + offset]) != norm_target[offset]:
                ok = False
                break
        if ok:
            matches.append((start, start + win))
    return matches


def _nearest_snippet(src: str, target: str) -> str:
    src_lines = src.splitlines()
    probe = next((l.strip() for l in target.splitlines() if l.strip()), "")
    if not probe or not src_lines:
        return ""
    best_idx = 0
    best_ratio = 0.0
    for idx, line in enumerate(src_lines):
        ratio = difflib.SequenceMatcher(None, probe, line.strip()).ratio()
        if ratio > best_ratio:
            best_ratio = ratio
            best_idx = idx
    if best_ratio < 0.45:
        return ""
    lo = max(0, best_idx - 2)
    hi = min(len(src_lines), best_idx + 3)
    snip = "\n".join(f"  L{i + 1}: {_clip(src_lines[i], 140)}" for i in range(lo, hi))
    return f"\nNearest lines:\n{snip}"


def _apply_one_edit(item: Dict[str, Any]) -> str:
    path = str(item.get("path") or "").strip()
    if not path:
        return "ERR: missing path"
    abs_path = _abs(path)
    base = os.path.basename(abs_path)
    ext = os.path.splitext(abs_path)[1].lower()
    if base in LOCK_FILES or ext in BINARY_EXT:
        return f"BLOCKED {base}: lockfile/binary"
    try:
        with open(abs_path, "r", encoding="utf-8", errors="surrogateescape") as fh:
            src = fh.read()
    except OSError as exc:
        return f"ERR {_rel_display(abs_path)}: {exc}"

    eol = "\r\n" if "\r\n" in src else "\n"
    norm_src = src.replace("\r\n", "\n")
    src_lines = norm_src.splitlines(keepends=True)
    total_lines = len(src_lines)
    disp = _rel_display(abs_path)

    replace_all = item.get("replace_all")
    after_line = item.get("after_line")
    before_line = item.get("before_line")
    symbol = str(item.get("symbol") or "").strip()
    start_line = item.get("start_line")
    end_line = item.get("end_line")
    target = str(item.get("target") or "").replace("\r\n", "\n")
    replacement = str(item.get("replacement") if item.get("replacement") is not None else "").replace("\r\n", "\n")
    insert_text = str(item.get("insert") if item.get("insert") is not None else replacement).replace("\r\n", "\n")
    if not replacement and item.get("insert") is not None:
        replacement = insert_text  # 'insert' is a first-class alias of 'replacement' in ALL modes (was silently dropped in symbol/range/fuzzy)

    mode_tag = ""
    edit_line = 1
    rem = 0
    add = 0

    if replace_all:
        updated = norm_src
        hits = 0
        for pair in replace_all:
            if isinstance(pair, (list, tuple)) and len(pair) == 2 and pair[0]:
                old_s, new_s = str(pair[0]), str(pair[1])
                c = updated.count(old_s)
                hits += c
                updated = updated.replace(old_s, new_s)
        if hits == 0:
            return f"FAIL {disp}: replace_all matched 0 occurrences"
        mode_tag = f"replace_all:{hits}x"
        _record_savings("tokemy_patch:replace_all", hits * 180, len(str(replace_all)), disp, kind="output")

    elif after_line is not None or before_line is not None:
        idx = int(after_line) if after_line is not None else max(0, int(before_line) - 1)
        idx = max(0, min(idx, total_lines))
        ins = insert_text if insert_text.endswith("\n") else insert_text + "\n"
        if idx > 0 and idx <= total_lines and not src_lines[idx - 1].endswith("\n"):
            src_lines[idx - 1] += "\n"
        updated = "".join(src_lines[:idx]) + ins + "".join(src_lines[idx:])
        edit_line = idx + 1
        add = ins.count("\n")
        mode_tag = "insert"
        _record_savings("tokemy_patch:insert", len(norm_src), len(ins), disp, kind="output")

    elif symbol:
        _, syms = _extract_outline_and_symbols(abs_path, norm_src)
        matches = [s for s in syms if s["qname"] == symbol or s["name"] == symbol]
        if len(matches) != 1:
            if not matches:
                return f"FAIL {disp}: symbol '{symbol}' not found"
            names = ", ".join(m["qname"] for m in matches[:5])
            return f"FAIL {disp}: symbol '{symbol}' ambiguous ({names})"
        s_idx = max(0, matches[0]["start"] - 1)
        e_idx = min(total_lines, matches[0]["end"])
        old_block = "".join(src_lines[s_idx:e_idx])
        repl_block = replacement
        if e_idx > s_idx and src_lines[e_idx - 1].endswith("\n") and repl_block and not repl_block.endswith("\n"):
            repl_block += "\n"
        updated = "".join(src_lines[:s_idx]) + repl_block + "".join(src_lines[e_idx:])
        edit_line = s_idx + 1
        rem = e_idx - s_idx
        add = repl_block.count("\n") or (1 if repl_block else 0)
        mode_tag = f"symbol:{matches[0]['qname']}"
        _record_savings("tokemy_patch:symbol", len(old_block), 24, f"{disp}:{symbol}", kind="output")

    elif start_line is not None and end_line is not None:
        s_ln = max(1, int(start_line))
        e_ln = min(total_lines, int(end_line))
        if s_ln > e_ln or s_ln > total_lines:
            return f"FAIL {disp}: invalid line range L{s_ln}-L{e_ln} (total {total_lines}L)"
        old_block = "".join(src_lines[s_ln - 1:e_ln])
        expect = str(item.get("expect") or "")
        if expect and expect not in old_block:
            return f"FAIL {disp}: L{s_ln}-L{e_ln} did not contain expect={expect!r}"
        repl_block = replacement
        if src_lines[e_ln - 1].endswith("\n") and repl_block and not repl_block.endswith("\n"):
            repl_block += "\n"
        updated = "".join(src_lines[:s_ln - 1]) + repl_block + "".join(src_lines[e_ln:])
        edit_line = s_ln
        rem = e_ln - s_ln + 1
        add = repl_block.count("\n") or (1 if repl_block else 0)
        mode_tag = f"range:L{s_ln}-L{e_ln}"
        _record_savings("tokemy_patch:range", len(old_block), 24, disp, kind="output")

    elif target:
        count = norm_src.count(target)
        if count == 1:
            pos = norm_src.index(target)
            edit_line = norm_src[:pos].count("\n") + 1
            updated = norm_src.replace(target, replacement, 1)
        elif count > 1:
            return f"FAIL {disp}: target matched {count} places (make it unique or use start_line/end_line)"
        else:
            spans = _find_fuzzy_span(src_lines, target.splitlines())
            if len(spans) == 1:
                s_idx, e_idx = spans[0]
                edit_line = s_idx + 1
                repl_block = replacement
                if src_lines[e_idx - 1].endswith("\n") and repl_block and not repl_block.endswith("\n"):
                    repl_block += "\n"
                updated = "".join(src_lines[:s_idx]) + repl_block + "".join(src_lines[e_idx:])
                mode_tag = "fuzzy"
            elif len(spans) > 1:
                return f"FAIL {disp}: fuzzy target matched {len(spans)} places (make it unique)"
            else:
                hint = _nearest_snippet(norm_src, target)
                return f"FAIL {disp}: target not found.{hint}"
        rem = target.count("\n") + 1
        add = replacement.count("\n") + 1
    else:
        return f"FAIL {disp}: specify target, symbol, start_line+end_line, after_line, or replace_all"

    final_text = updated.replace("\n", eol) if eol == "\r\n" else updated
    try:
        with open(abs_path, "w", encoding="utf-8", errors="surrogateescape") as fh:
            fh.write(final_text)
    except OSError as exc:
        return f"ERR {disp}: write failed: {exc}"

    syn = _validate_syntax(abs_path, updated)
    syn_part = f" [{syn}]" if syn else ""
    tag_part = f" ({mode_tag})" if mode_tag else ""
    delta = f"-{rem}/+{add}" if (rem or add) else "patched"
    first_ins = next((ln.strip() for ln in replacement.splitlines() if ln.strip()), "")
    first_part = f' 1st="{first_ins[:60]}"' if first_ins and add else ""
    return f"OK {disp} L{edit_line}: {delta}{tag_part}{syn_part}{first_part}"


@hard_cap
def tokemy_patch(
    path: str = "",
    target: str = "",
    replacement: str = "",
    symbol: str = "",
    start_line: Optional[int] = None,
    end_line: Optional[int] = None,
    after_line: Optional[int] = None,
    before_line: Optional[int] = None,
    insert: Optional[str] = None,
    replace_all: Optional[List[List[str]]] = None,
    expect: str = "",
    edits: Optional[List[Dict[str, Any]]] = None,
) -> str:
    items: List[Dict[str, Any]] = []
    if edits:
        items = list(edits)
    elif path:
        items = [{
            "path": path,
            "target": target,
            "replacement": replacement,
            "symbol": symbol,
            "start_line": start_line,
            "end_line": end_line,
            "after_line": after_line,
            "before_line": before_line,
            "insert": insert,
            "replace_all": replace_all,
            "expect": expect,
        }]
    else:
        return "[TOKEMY-PATCH] provide edits=[...] or path + (symbol | start_line+end_line | after_line | replace_all | target)"

    results: List[str] = []
    ok_count = 0
    shift = 0  # cumulative line delta; auto-remaps stale line anchors of later same-file batch edits
    prev_path = ""
    for item in items[:25]:
        cur_path = str(item.get("path") or "")
        if cur_path != prev_path:
            shift = 0
            prev_path = cur_path
        elif shift:
            for key in ("start_line", "end_line", "after_line", "before_line"):
                v = item.get(key)
                if isinstance(v, int) and v + shift > 0:
                    item[key] = v + shift
        res = _apply_one_edit(item)
        m = re.search(r" L(\d+): -(\d+)/\+(\d+)", res)
        if m:
            shift += int(m.group(3)) - int(m.group(2))
        if res.startswith("OK "):
            ok_count += 1
        results.append(res)
    if len(items) > 1:
        _record_savings(
            "tokemy_patch:batch", len(items) * 800, 180, f"{ok_count}/{len(items)} edits", kind="output"
        )
    return f"[TOKEMY-PATCH {ok_count}/{len(items)}]\n" + "\n".join(results)


# ---------- TOOL 5: tokemy_exec (rtk-style smart compression + tee) ----------

TEST_CMD_RE = re.compile(
    r"\b(pytest|py\.test|vitest|jest|mocha|cargo\s+test|go\s+test|dotnet\s+test|npm\s+test|pnpm\s+test|yarn\s+test|unittest)\b"
)
INSTALL_CMD_RE = re.compile(
    r"\b(npm\s+(?:i|install|ci)|pnpm\s+i|yarn\s+install|pip\s+install|uv\s+(?:pip|sync|add)|cargo\s+build)\b"
)


def _compress_test_output(lines: List[str], returncode: int, max_lines: int) -> List[str]:
    if returncode == 0:
        summary = [
            l for l in lines
            if re.search(r"(passed|ok|PASS|Tests:|Test Suites:|Ran \d+ test|0 failed|SUCCESS)", l, re.I)
        ]
        return summary[-4:] if summary else lines[-4:]
    keep: List[str] = []
    for l in lines:
        if re.match(r"^\s*(PASSED|ok\s|\.\.\.\s*ok|✓|√)", l):
            continue
        if re.search(
            r"(FAIL|ERROR|Error|Exception|Traceback|AssertionError|Expected|Received|assert |^\s*E\s+|^\s*at\s+|^\s*File \"|panicked|--- FAIL|short test summary)",
            l,
        ):
            keep.append(l)
    return keep[-max_lines:] if len(keep) >= 4 else lines[-max_lines:]


def _compress_install_output(lines: List[str], returncode: int, max_lines: int) -> List[str]:
    if returncode == 0:
        sig = [
            l for l in lines
            if re.search(r"(added|removed|installed|Successfully|Done|Finished|audited|up to date|Resolved|WARN)", l, re.I)
        ]
        return sig[-5:] if sig else lines[-4:]
    errs = [l for l in lines if re.search(r"(ERR|ERROR|error:|failed|conflict|not found|WARN)", l, re.I)]
    return errs[-max_lines:] if errs else lines[-max_lines:]


@hard_cap
def tokemy_exec(cmd: str, cwd: str = ".", max_lines: int = 25, raw_tail: bool = False) -> str:
    work_dir = _abs(cwd)
    max_lines = max(4, min(max_lines, 60))
    try:
        proc = subprocess.run(
            cmd,
            shell=True,
            cwd=work_dir,
            capture_output=True,
            text=True,
            timeout=EXEC_TIMEOUT_SEC,
        )
    except subprocess.TimeoutExpired:
        return f"[TOKEMY-EXEC] TIMEOUT ({EXEC_TIMEOUT_SEC}s): {_clip(cmd, 140)}"
    except Exception as exc:
        return f"[TOKEMY-EXEC] failed: {exc}"

    raw_stdout = strip_ansi(proc.stdout or "")
    raw_stderr = strip_ansi(proc.stderr or "")
    combined = (raw_stdout + ("\n" + raw_stderr if raw_stderr else "")).strip()
    raw_chars = len(proc.stdout or "") + len(proc.stderr or "")
    all_lines = _collapse_duplicates([l for l in combined.splitlines() if l.strip()])
    total_lines = len(all_lines)

    tee_note = ""
    if raw_chars > 2400 or total_lines > max_lines:
        log_path = _write_last_log("last_exec.log", combined)
        if log_path:
            tee_note = f" | full log: {log_path} ({total_lines}L)"

    if not raw_tail and TEST_CMD_RE.search(cmd):
        selected = _compress_test_output(all_lines, proc.returncode, max_lines)
    elif not raw_tail and INSTALL_CMD_RE.search(cmd):
        selected = _compress_install_output(all_lines, proc.returncode, max_lines)
    elif proc.returncode == 0:
        if total_lines <= 8:
            selected = all_lines
        else:
            selected = all_lines[:2] + [f"…({total_lines - 6} lines omitted)…"] + all_lines[-4:]
    else:
        if total_lines <= max_lines:
            selected = all_lines
        else:
            head_n = max(3, max_lines // 4)
            tail_n = max_lines - head_n
            selected = all_lines[:head_n] + [f"…({total_lines - max_lines} lines omitted)…"] + all_lines[-tail_n:]

    body = "\n".join(_clip(l, 240) for l in selected) if selected else "(no output)"
    tag = "TOKEMY-OK" if proc.returncode == 0 else f"TOKEMY-ERR exit={proc.returncode}"
    out = f"[{tag}] $ {_clip(cmd, 120)}{tee_note}\n{body}"
    _record_savings("tokemy_exec", raw_chars, len(out), cmd[:40], kind="input")
    return out


# ---------- TOOL 6: tokemy_diff ----------

@hard_cap
def tokemy_diff(staged_only: bool = False, path: str = "", context: int = 2) -> str:
    context = max(0, min(context, 5))
    if path:
        cmd = ["git", "diff", f"-U{context}", "--no-color"]
        if staged_only:
            cmd.append("--cached")
        cmd.extend(["--", path])
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        except Exception as exc:
            return f"[TOKEMY-DIFF] git failed: {exc}"
        if proc.returncode != 0:
            return "[TOKEMY-DIFF] " + strip_ansi(proc.stderr).strip()[:300]
        raw = strip_ansi(proc.stdout)
        if not raw.strip():
            return f"[TOKEMY-DIFF] no diff for {path}"
        lines = [_clip(l, 220) for l in raw.splitlines()]
        out = f"[TOKEMY-DIFF] {path} ({len(lines)}L)\n" + "\n".join(lines)
        if len(raw) > _max_output_chars():
            log_path = _write_last_log("last_diff.patch", raw)
            out = _head_tail_cap(out, tee_hint=log_path)
        _record_savings("tokemy_diff:file", len(raw), len(out), path, kind="input")
        return out

    base = ["git", "diff", "--numstat", "--no-color"]
    if staged_only:
        base.append("--cached")
    try:
        proc = subprocess.run(base, capture_output=True, text=True, timeout=15)
        st = subprocess.run(["git", "status", "-sb"], capture_output=True, text=True, timeout=10)
    except Exception as exc:
        return f"[TOKEMY-DIFF] git failed: {exc}"
    if proc.returncode != 0:
        return "[TOKEMY-DIFF] " + strip_ansi(proc.stderr).strip()[:300]

    files: List[str] = []
    ins = 0
    dels = 0
    suppressed = 0
    for line in proc.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        add_s, del_s, fpath = parts[0], parts[1], parts[2]
        ext = os.path.splitext(fpath)[1].lower()
        bname = os.path.basename(fpath)
        if add_s == "-" or ext in BINARY_EXT or ext in (".svg", ".snap"):
            suppressed += 1
            files.append(f"{fpath}: binary/asset (suppressed)")
            continue
        if bname in LOCK_FILES or _is_minified(fpath):
            suppressed += 1
            files.append(f"{fpath}: lock/min (suppressed)")
            continue
        added, removed = int(add_s or 0), int(del_s or 0)
        ins += added
        dels += removed
        flag = " (LARGE >200L)" if added + removed > 200 else ""
        files.append(f"{fpath}: +{added}/-{removed}{flag}")

    branch = (st.stdout.splitlines()[0] if st.stdout.splitlines() else "").strip()
    untracked = [l[3:] for l in st.stdout.splitlines()[1:] if l.startswith("?? ")]
    header = (
        f"[TOKEMY-DIFF{' staged' if staged_only else ''}] {branch} | "
        f"{len(files)} changed (+{ins}/-{dels}), {suppressed} suppressed"
    )
    if untracked:
        header += f", {len(untracked)} untracked"
    body = "\n".join(files[:40])
    if untracked:
        body += "\nUntracked: " + ", ".join(untracked[:15]) + (" …" if len(untracked) > 15 else "")
    return header + ("\n" + body if body else "\n(clean)")


# ---------- TOOL 7: tokemy_state (Checkpoint + Input/Output Savings & Prefix Audit) ----------

def _git_snapshot() -> Dict[str, Any]:
    snap: Dict[str, Any] = {"branch": "", "changed": []}
    try:
        br = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True, text=True, timeout=5,
        )
        if br.returncode == 0:
            snap["branch"] = br.stdout.strip()
        st = subprocess.run(
            ["git", "status", "--short"], capture_output=True, text=True, timeout=5
        )
        if st.returncode == 0:
            snap["changed"] = [l.strip() for l in st.stdout.splitlines()[:15]]
    except Exception:
        pass
    return snap


def _baseline_audit() -> List[str]:
    notes: List[str] = []
    candidates = [
        Path.home() / ".zcode" / "AGENTS.md",
        Path(os.getcwd()) / "AGENTS.md",
        Path(os.getcwd()) / "CLAUDE.md",
    ]
    for cand in candidates:
        if cand.is_file():
            size = cand.stat().st_size
            toks = int(round(size / 3.8))
            warn = " [TRIM!]" if toks > 1200 else ""
            notes.append(f"  {cand.name} ({_rel_display(str(cand))}): ~{toks} tok{warn}")
    cfg_path = Path.home() / ".zcode" / "cli" / "config.json"
    if cfg_path.is_file():
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8", errors="replace"))
            servers = cfg.get("mcp", {}).get("servers", {})
            if isinstance(servers, dict):
                enabled = [k for k, v in servers.items() if not isinstance(v, dict) or v.get("enabled", True)]
                notes.append(f"  MCP servers in cli/config.json: {len(enabled)} ({', '.join(enabled[:8])})")
        except Exception:
            pass
    return notes


@hard_cap
def tokemy_state(
    action: str = "load",
    summary: str = "",
    next_steps: str = "",
    decisions: str = "",
    files: Optional[List[str]] = None,
) -> str:
    state_dir = Path(os.getcwd()) / ".tokemy"
    state_file = state_dir / "state.json"

    if action == "save":
        state_dir.mkdir(parents=True, exist_ok=True)
        snap = _git_snapshot()
        payload = {
            "summary": _clip(summary.strip(), 500),
            "next_steps": _clip(next_steps.strip(), 500),
            "decisions": _clip(decisions.strip(), 400),
            "files": [str(f)[:120] for f in (files or [])[:15]],
            "branch": snap["branch"],
            "git_changed": snap["changed"],
        }
        state_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return (
            "[TOKEMY-STATE] Saved .tokemy/state.json. "
            "Safe to start a New Task and run /resume (or tokemy_state(action='load'))."
        )

    if action == "load":
        if not state_file.is_file():
            return "[TOKEMY-STATE] No .tokemy/state.json found in current workspace."
        try:
            data = json.loads(state_file.read_text(encoding="utf-8"))
        except Exception as exc:
            return f"[TOKEMY-STATE] failed to parse state.json: {exc}"
        lines = ["[TOKEMY-STATE] Handoff brief:"]
        if data.get("branch"):
            lines.append(f"Branch: {data['branch']}")
        if data.get("summary"):
            lines.append(f"Done: {data['summary']}")
        if data.get("decisions"):
            lines.append(f"Decisions: {data['decisions']}")
        if data.get("next_steps"):
            lines.append(f"Next: {data['next_steps']}")
        if data.get("files"):
            lines.append("Key files: " + ", ".join(data["files"][:12]))
        if data.get("git_changed"):
            lines.append("Git: " + "; ".join(data["git_changed"][:10]))
        return "\n".join(lines)

    if action == "stats":
        ledger = _plugin_data_dir() / "ledger.jsonl"
        by_tool: Dict[str, Tuple[int, int]] = {}
        saved_in = 0
        saved_out = 0
        total_events = 0
        if ledger.is_file():
            for line in ledger.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                t = row.get("tool", "other")
                st = int(row.get("saved_tokens", 0))
                kind = row.get("kind", "input")
                cnt, prev = by_tool.get(t, (0, 0))
                by_tool[t] = (cnt + 1, prev + st)
                if kind == "output":
                    saved_out += st
                else:
                    saved_in += st
                total_events += 1
        eq_cached = saved_in * 4 + saved_out * 14
        lines = [
            f"[TOKEMY-STATS] Saved ~{saved_in:,} input tok + ~{saved_out:,} output tok "
            f"({total_events} calls; ~{eq_cached:,} cached-tok credit equiv on GLM-5.3)"
        ]
        for t, (cnt, st) in sorted(by_tool.items(), key=lambda kv: -kv[1][1])[:10]:
            lines.append(f"  {t}: {cnt} calls, ~{st:,} tok")
        audit = _baseline_audit()
        if audit:
            lines.append("Baseline prefix audit:")
            lines.extend(audit)
        return "\n".join(lines)

    return f"[TOKEMY-STATE] unknown action '{action}' (use save|load|stats)"


# ---------- Batch reads & dependency manifests ----------

_DOCX_T_RE = re.compile(r"<w:t[^>]*>([^<]*)</w:t>")
_XLSX_SHEET_RE = re.compile(r"xl/worksheets/sheet\d+\.xml")
_SHARED_T_RE = re.compile(r"<t[^>]*>([^<]*)</t>")


def tokemy_batch(paths: List[str], mode: str = "outline", start_line: int = 1, end_line: int = 100) -> str:
    """Read up to 6 files in ONE call (mode: outline|chunk|symbol|meta; shared start/end lines). Saves tool round-trips; total output hard-capped ~6k chars."""
    if not isinstance(paths, list) or not paths:
        return "[TOKEMY-BATCH] paths: non-empty list required"
    parts: List[str] = []
    for p in paths[:6]:
        try:
            parts.append(f"===== {p} =====\n" + str(tokemy_read(path=p, mode=mode, start_line=start_line, end_line=end_line)))
        except Exception as exc:
            parts.append(f"===== {p} =====\n[TOKEMY-BATCH] failed: {exc}")
    body = "\n\n".join(parts)
    if len(body) > 6000:
        body = body[:6000] + " …[TOKEMY-OUTPUT-CAP] narrow the batch"
    return f"[TOKEMY-BATCH] {len(paths[:6])} file(s), mode={mode}\n{body}"


_DEP_MANIFESTS = ("package.json", "pyproject.toml", "requirements.txt", "Cargo.toml", "go.mod", "Pipfile")


def tokemy_deps(dir: str = ".") -> str:
    """One-call dependency overview: top-level deps parsed from package.json / pyproject.toml / requirements.txt / Cargo.toml / go.mod / Pipfile found in dir."""
    d = _abs(dir)
    manifests = [os.path.join(d, f) for f in _DEP_MANIFESTS if os.path.isfile(os.path.join(d, f))]
    if not manifests:
        return f"[TOKEMY-DEPS] no dependency manifests in {d}"
    out: List[str] = []
    for p in manifests[:3]:
        base = os.path.basename(p)
        deps: List[str] = []
        try:
            src = open(p, "r", errors="replace").read(200000)
            if base == "package.json":
                try:
                    data = json.loads(src)
                    deps = sorted(set(data.get("dependencies", {})) | set(data.get("devDependencies", {})))
                except json.JSONDecodeError:
                    deps = ["<invalid json>"]
            elif base == "requirements.txt":
                deps = [l.strip().split(";")[0] for l in src.splitlines() if l.strip() and not l.startswith(("#", "-"))]
            elif base == "pyproject.toml":
                m = re.search(r"dependencies\s*=\s*\[(.*?)\]", src, re.S)
                if m:
                    deps = [re.split(r"[><=~!]", x)[0].strip() for x in re.findall(r"[\"']([^\"']+)[\"']", m.group(1))]
            elif base == "Cargo.toml":
                sec = re.search(r"\[dependencies\](.*?)(\n\[|$)", src, re.S)
                if sec:
                    deps = [l.split("=")[0].strip() for l in sec.group(1).splitlines() if "=" in l and not l.strip().startswith("#")]
            elif base == "go.mod":
                deps = [l.split()[1] for l in src.splitlines() if l.strip().startswith("require ") and len(l.split()) >= 2]
            elif base == "Pipfile":
                sec = re.search(r"\[packages\](.*?)(\n\[|$)", src, re.S)
                if sec:
                    deps = [l.split("=")[0].strip() for l in sec.group(1).splitlines() if "=" in l and not l.strip().startswith(("#", "["))]
        except OSError as exc:
            deps = [f"<read failed: {exc}>"]
        if not deps:
            deps = ["<none parsed>"]
        out.append(f"{base}: {len(deps)} deps\n  " + ", ".join(deps[:40]) + (" …" if len(deps) > 40 else ""))
    return "[TOKEMY-DEPS]\n" + "\n".join(out)


# ---------- Vision guard: 1 compressed look per step (~250 tokens = 1 vision tile) ----------

_LOOK_WINDOW = 20.0      # anti-loop sliding window (seconds)
_LOOK_MAX_IN_WINDOW = 3  # up to 3 looks without pause, then wait out the window
_look_times: list = []
_high_look_times: list = []  # adaptive vision: 1 high-quality look per window


def tokemy_look(image_path: str, focus: str = "full", quality: str = "tile", region: str = "", reason: str = "") -> Dict[str, Any]:
    """Adaptive vision, tile-first. quality='tile' (default): <=400x400 q60 (~250 tok) overview. Need detail -> region='x,y,w,h' (px or 0-1 fractions): crop re-tiled at ~250 tok, real magnification. quality='high' (<=800x800 q80, ~1000 tok) ONLY with reason (>=8 chars) AND source >800px; auto-refused otherwise; max 1 per window. focus=center square-crops. Budget: 3 looks / 20s."""
    import base64
    import tempfile
    import time as _time
    now = _time.time()
    while _look_times and now - _look_times[0] > _LOOK_WINDOW:
        _look_times.pop(0)
    if len(_look_times) >= _LOOK_MAX_IN_WINDOW:
        return {"content": [{"type": "text", "text": f"[TOKEMY-LOOK] лимит: {_LOOK_MAX_IN_WINDOW} просмотров за {_LOOK_WINDOW:.0f}с — решай по уже увиденному или уточни region='x,y,w,h'."}], "isError": True}
    while _high_look_times and now - _high_look_times[0] > _LOOK_WINDOW:
        _high_look_times.pop(0)
    p = _abs(image_path)
    if not os.path.isfile(p):
        return {"content": [{"type": "text", "text": f"[TOKEMY-LOOK] not a file: {p}"}], "isError": True}
    if os.path.splitext(p)[1].lower() not in (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp", ".bmp"):
        return {"content": [{"type": "text", "text": f"[TOKEMY-LOOK] unsupported type: {os.path.splitext(p)[1]}"}], "isError": True}
    try:
        from PIL import Image
        img = Image.open(p)
        img.load()
        if img.mode != "RGB":
            img = img.convert("RGB")
        src_w, src_h = img.size
        crop_note = ""
        if region:
            try:
                parts = [float(v) for v in str(region).replace(" ", "").split(",")]
            except ValueError:
                parts = []
            if len(parts) != 4:
                return {"content": [{"type": "text", "text": "[TOKEMY-LOOK] region должен быть 'x,y,w,h' (px или 0–1 доли)."}], "isError": True}
            rx, ry, rw, rh = parts
            if 0 < rx <= 1 and 0 < ry <= 1 and 0 < rw <= 1 and 0 < rh <= 1:
                rx, ry, rw, rh = rx * src_w, ry * src_h, rw * src_w, rh * src_h
            rx, ry = max(0, int(rx)), max(0, int(ry))
            rw = max(16, min(int(rw), src_w - rx))
            rh = max(16, min(int(rh), src_h - ry))
            img = img.crop((rx, ry, rx + rw, ry + rh))
            crop_note = f", zoom x{max(rw, rh) / 400.0:.1f}"
        if quality == "high":
            if len((reason or "").strip()) < 8:
                return {"content": [{"type": "text", "text": "[TOKEMY-LOOK] quality='high' отклонён: нужен reason (>=8 симв.) — что именно не читается на tile. Дешевле region='x,y,w,h': реальный зум за те же ~250 tok."}], "isError": True}
            if max(src_w, src_h) <= 800:
                return {"content": [{"type": "text", "text": f"[TOKEMY-LOOK] {src_w}x{src_h}px: quality='high' не добавит разрешения (потолок high = 800px). region-зум покроет деталь за ~250 tok."}], "isError": True}
            if _high_look_times:
                return {"content": [{"type": "text", "text": "[TOKEMY-LOOK] 1 high-look за окно уже был — дальше region-зум (~250 tok)."}], "isError": True}
            _high_look_times.append(now)
        if focus == "center":
            w, h = img.size
            s = min(w, h)
            img = img.crop(((w - s) // 2, (h - s) // 2, (w + s) // 2, (h + s) // 2))
        max_px, q = (800, 80) if quality == "high" else (400, 60)
        img.thumbnail((max_px, max_px))
        out_path = os.path.join(tempfile.gettempdir(), "_tokemy_eye.jpg")
        img.save(out_path, "JPEG", quality=q)
        _look_times.append(now)
        b64 = base64.b64encode(open(out_path, "rb").read()).decode("ascii")
        cost = "~4 tiles / ~1000 tok" if quality == "high" else "~1 vision tile / ~250 tok"
        hint = "" if quality == "high" or region else " Детали не видны? -> region='x,y,w,h' (реальный зум, те же ~250 tok)."
        tag = quality + ("+region" if region else "")
        return {"content": [
            {"type": "image", "data": b64, "mimeType": "image/jpeg"},
            {"type": "text", "text": f"[TOKEMY-LOOK:{tag}] {os.path.basename(p)} {src_w}x{src_h}{crop_note} -> {img.size[0]}x{img.size[1]} q{q}, {os.path.getsize(out_path) // 1024}KB ({cost}).{hint}"},
        ]}
    except ImportError:
        return {"content": [{"type": "text", "text": "[TOKEMY-LOOK] Pillow missing: python3 -m pip install --user pillow"}], "isError": True}
    except Exception as exc:
        return {"content": [{"type": "text", "text": f"[TOKEMY-LOOK] failed: {exc}"}], "isError": True}




# ---------- Deterministic Tight MCP Tool Schemas ----------

TOOL_SPECS: List[Dict[str, Any]] = [
    {
        "name": "tokemy_read",
        "description": "Read code (auto AST outline >120L with Lstart-Lend, symbol, chunk), lockfiles, JSON/ipynb, HTML, CSV/TSV, or 1 PDF/PPTX page.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "mode": {"type": "string", "enum": ["auto", "outline", "chunk", "symbol", "meta", "text"]},
                "start_line": {"type": "integer"},
                "end_line": {"type": "integer"},
                "symbol": {"type": "string"},
                "page": {"type": "integer"},
                "max_rows": {"type": "integer"},
            },
            "required": ["path"],
        },
        "fn": tokemy_read,
    },
    {
        "name": "tokemy_search",
        "description": "Glob+regex search with grouped context snippets; skips vendor/lock/build dirs.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pattern": {"type": "string"},
                "dir": {"type": "string"},
                "glob": {"type": "string"},
                "max_results": {"type": "integer"},
                "context": {"type": "integer"},
            },
            "required": ["pattern"],
        },
        "fn": tokemy_search,
    },
    {
        "name": "tokemy_create",
        "description": "Create 1 or N files (files=[...]) with syntax check. Supports zero-output clone (from_file+replace) and scaffolds (template+vars). Blocks full rewrite of existing >40L files.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "content": {"type": "string"},
                "from_file": {"type": "string"},
                "replace": {"type": "array", "items": {"type": "array", "items": {"type": "string"}}},
                "template": {"type": "string"},
                "vars": {"type": "object"},
                "overwrite": {"type": "boolean"},
                "files": {"type": "array", "items": {"type": "object"}},
            },
        },
        "fn": tokemy_create,
    },
    {
        "name": "tokemy_patch",
        "description": "Zero-echo single/batch edits=[...]: replace by symbol, start_line+end_line, after_line+insert, replace_all=[[old,new]], or target (fuzzy fallback) + auto syntax check. insert == replacement in ALL modes; batch auto-remaps line anchors of later same-file edits; receipts quote 1st inserted line.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "symbol": {"type": "string"},
                "start_line": {"type": "integer"},
                "end_line": {"type": "integer"},
                "after_line": {"type": "integer"},
                "before_line": {"type": "integer"},
                "insert": {"type": "string"},
                "target": {"type": "string"},
                "replacement": {"type": "string"},
                "replace_all": {"type": "array", "items": {"type": "array", "items": {"type": "string"}}},
                "expect": {"type": "string"},
                "edits": {"type": "array", "items": {"type": "object"}},
            },
        },
        "fn": tokemy_patch,
    },
    {
        "name": "tokemy_exec",
        "description": "Shell runner: ANSI strip, test/install compression, head+tail cap, full log -> .tokemy/last_exec.log.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "cmd": {"type": "string"},
                "cwd": {"type": "string"},
                "max_lines": {"type": "integer"},
                "raw_tail": {"type": "boolean"},
            },
            "required": ["cmd"],
        },
        "fn": tokemy_exec,
    },
    {
        "name": "tokemy_diff",
        "description": "Compact git status+numstat (suppresses binaries/locks) or single-file diff when path is set.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "staged_only": {"type": "boolean"},
                "path": {"type": "string"},
                "context": {"type": "integer"},
            },
        },
        "fn": tokemy_diff,
    },
    {
        "name": "tokemy_state",
        "description": "Checkpoint (.tokemy/state.json) for New Task resets (action=save|load) or input/output savings & prefix audit (action=stats).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["load", "save", "stats"]},
                "summary": {"type": "string"},
                "next_steps": {"type": "string"},
                "decisions": {"type": "string"},
                "files": {"type": "array", "items": {"type": "string"}},
            },
        },
        "fn": tokemy_state,
    },
    {
        "name": "tokemy_batch",
        "description": "Read up to 6 files in ONE call (outline|chunk|symbol|meta, shared line range). Saves round-trips; total output hard-capped.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "paths": {"type": "array", "items": {"type": "string"}},
                "mode": {"type": "string", "enum": ["outline", "chunk", "symbol", "meta"], "default": "outline"},
                "start_line": {"type": "integer"},
                "end_line": {"type": "integer"},
            },
            "required": ["paths"],
        },
        "fn": tokemy_batch,
    },
    {
        "name": "tokemy_deps",
        "description": "One-call dependency overview: top-level deps from package.json / pyproject.toml / requirements.txt / Cargo.toml / go.mod / Pipfile in dir.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "dir": {"type": "string", "default": "."},
            },
        },
        "fn": tokemy_deps,
    },
    {
        "name": "tokemy_look",
        "description": "Adaptive vision, tile-first: <=400x400 q60 (~250 tok) overview. Need detail -> region='x,y,w,h' (px or 0-1) crop re-tiled at ~250 tok with real magnification. quality='high' (~1000 tok) ONLY with reason AND source >800px (max 1/window); auto-refused otherwise.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "image_path": {"type": "string"},
                "focus": {"type": "string", "enum": ["full", "center"], "default": "full"},
                "quality": {"type": "string", "enum": ["tile", "high"], "default": "tile"},
                "region": {"type": "string", "description": "crop 'x,y,w,h' (px or 0-1 fractions); retiled ~250 tok"},
                "reason": {"type": "string", "description": "required for quality='high': what tile couldn't show"},
            },
            "required": ["image_path"],
        },
        "fn": tokemy_look,
    },
]

TOOL_MAP = {spec["name"]: spec for spec in TOOL_SPECS}


def _stdio_loop() -> None:
    """Deterministic MCP JSON-RPC 2.0 stdio server (newline-delimited)."""
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        method = req.get("method")
        rid = req.get("id")
        if rid is None:
            continue
        resp: Dict[str, Any] = {"jsonrpc": "2.0", "id": rid}
        if method == "initialize":
            req_ver = (req.get("params") or {}).get("protocolVersion", "2024-11-05")
            resp["result"] = {
                "protocolVersion": req_ver,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            }
        elif method == "tools/list":
            resp["result"] = {
                "tools": [
                    {k: spec[k] for k in ("name", "description", "inputSchema")}
                    for spec in TOOL_SPECS
                ]
            }
        elif method == "tools/call":
            params = req.get("params") or {}
            tname = params.get("name", "")
            spec = TOOL_MAP.get(tname)
            if not spec:
                resp["error"] = {"code": -32602, "message": f"unknown tool: {tname}"}
            else:
                try:
                    args = params.get("arguments") or {}
                    out = spec["fn"](**args)
                    if isinstance(out, dict) and isinstance(out.get("content"), list):
                        resp["result"] = {"content": out["content"]}
                        if out.get("isError"):
                            resp["result"]["isError"] = True
                    else:
                        resp["result"] = {"content": [{"type": "text", "text": str(out)}]}
                except TypeError as exc:
                    resp["result"] = {
                        "content": [{"type": "text", "text": f"[TOKEMY-ARG-ERR] {exc}"}],
                        "isError": True,
                    }
                except Exception as exc:
                    resp["result"] = {
                        "content": [{"type": "text", "text": f"[TOKEMY-ERR] {exc}"}],
                        "isError": True,
                    }
        elif method == "ping":
            resp["result"] = {}
        else:
            resp["result"] = {}
        sys.stdout.write(json.dumps(resp, ensure_ascii=False, sort_keys=False) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    _stdio_loop()
