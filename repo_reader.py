"""
Walk an existing repo and produce an LLM-ready summary of its structure and conventions.
Supports local paths and GitHub/git URLs (cloned to a temp dir).
"""
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Optional

from langchain_core.messages import HumanMessage, SystemMessage

IGNORE_DIRS = {".git", "__pycache__", ".venv", "venv", "node_modules",
               ".pytest_cache", ".mypy_cache", "dist", "build", ".tox"}

KEY_FILES = [
    "README.md", "README.rst", "requirements.txt", "pyproject.toml",
    "setup.py", "setup.cfg", "package.json", "conftest.py", "Makefile",
]

MAX_FILE_CHARS  = 3_000
MAX_TOTAL_CHARS = 20_000


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def clone_if_url(repo_input: str) -> tuple[str, Optional[str]]:
    """
    Returns (local_path, temp_dir_or_None).
    If repo_input is a URL, shallow-clones into a temp dir and returns it as both values.
    Caller is responsible for cleaning up temp_dir with shutil.rmtree.
    """
    if repo_input.startswith(("https://", "http://", "git@")):
        tmp = tempfile.mkdtemp(prefix="ai-swarm-repo-")
        result = subprocess.run(
            ["git", "clone", "--depth", "1", repo_input, tmp],
            capture_output=True, text=True,
        )
        if result.returncode != 0:
            shutil.rmtree(tmp, ignore_errors=True)
            raise RuntimeError(
                f"git clone failed:\n{result.stdout}\n{result.stderr}"
            )
        return tmp, tmp
    return repo_input, None


def summarize_repo(repo_path: str, llm) -> str:
    """
    Walk the repo, read key files, and call the LLM to produce a structured
    summary covering tech stack, structure, code style, test conventions, and
    key entry points.
    """
    root = Path(repo_path)
    tree = _file_tree(root)
    key_content = _read_key_files(root)
    raw_context = f"## File tree\n{tree}\n\n## Key files\n{key_content}"
    raw_context = raw_context[:MAX_TOTAL_CHARS]

    response = llm.invoke([
        SystemMessage(content=(
            "You are analysing an existing codebase to help a developer add a feature to it. "
            "Based on the file tree and key file contents below, produce a concise structured "
            "summary with these sections:\n"
            "1. **Tech stack & frameworks** (language, major dependencies, versions)\n"
            "2. **Project structure** (key directories and what lives in each)\n"
            "3. **Code style patterns** (naming conventions, import style, error handling idioms)\n"
            "4. **Test conventions** (test framework, fixture patterns, file naming, mocking approach)\n"
            "5. **Key entry points** (main module, API routes, CLI entrypoints)\n"
            "Be specific — this summary is injected directly into other agents' prompts."
        )),
        HumanMessage(content=raw_context),
    ])
    return response.content


# ---------------------------------------------------------------------------
# Internals
# ---------------------------------------------------------------------------

def _should_ignore(parts: tuple) -> bool:
    return any(p in IGNORE_DIRS or p.startswith(".") for p in parts)


def _file_tree(root: Path, max_files: int = 200) -> str:
    lines = []
    count = 0
    for p in sorted(root.rglob("*")):
        if _should_ignore(p.relative_to(root).parts):
            continue
        if p.is_file():
            if count >= max_files:
                lines.append("  ... (truncated)")
                break
            lines.append("  " + str(p.relative_to(root)))
            count += 1
    return "\n".join(lines)


def _safe_read(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8", errors="replace")[:MAX_FILE_CHARS]
    except OSError:
        return ""


def _read_key_files(root: Path) -> str:
    sections = []

    # Known config / doc files
    for name in KEY_FILES:
        p = root / name
        if p.exists():
            text = _safe_read(p)
            sections.append(f"### {name}\n```\n{text}\n```")

    # Main source files (non-test .py files near root or in src/app/)
    seen = set()
    for pattern in ("*.py", "src/*.py", "src/**/*.py", "app/*.py", "app/**/*.py"):
        for p in sorted(root.glob(pattern))[:3]:
            if p.name.startswith("test_") or p in seen:
                continue
            seen.add(p)
            text = _safe_read(p)
            sections.append(f"### {p.relative_to(root)}\n```python\n{text}\n```")

    # Test files (for convention detection)
    seen_tests = set()
    for pattern in ("test_*.py", "tests/*.py", "tests/**/*.py"):
        for p in sorted(root.glob(pattern))[:2]:
            if p in seen_tests:
                continue
            seen_tests.add(p)
            text = _safe_read(p)
            sections.append(f"### {p.relative_to(root)} (test)\n```python\n{text}\n```")

    return "\n\n".join(sections)
