"""CLI entry point.

    python main.py "your requirement here" [--repo /path/or/url]
                   [--model coder=ollama/codestral] [--agents security,docs]
                   [--no-cache]
"""
import argparse
from pathlib import Path

from model_registry import ModelRegistryError, parse_spec
from pipeline import run_pipeline, normalize_model_overrides, OPUS_ID, SONNET_ID


def on_event(event: dict) -> None:
    status = event.get("status")

    if status == "started":
        return                                    # banner printed on completion
    if status == "usage":
        cost = event.get("cost_usd")
        line = (f"  [{event['node']}: "
                f"{event.get('input_tokens', 0)} in / "
                f"{event.get('output_tokens', 0)} out tokens")
        if cost is not None:
            line += f", total ${cost:.4f}"
        print(line + "]")
        if event.get("warning"):
            print(f"  [!] {event['warning']}")
        return
    if status == "retrying":
        print(f"  [retry: {event.get('detail', 'transient error')}]")
        return
    if status == "warning":
        print(f"  [!] {event.get('warning', 'warning')}")
        return
    if status == "retrieval":
        print(f"  [{event['node']}: {event.get('chunks', 0)} knowledge chunk(s) retrieved]")
        return
    if status == "hit":
        print(f"  [spec cache hit — skipping spec_writer/spec_auditor]")
        return
    if status == "completed":
        return                                    # summary block printed below

    node = event["node"].upper()
    bar  = "─" * 60
    print(f"\n{bar}\n  {node}\n{bar}")
    files = event.get("files", [])
    if files:
        print(f"  [saved: {', '.join(files)}]")
    if event.get("pr_url"):
        print(f"  [PR: {event['pr_url']}]")
    if event.get("skipped"):
        print(f"  [skipped: {event['skipped']}]")
    if event.get("error"):
        print(f"  [error: {event['error']}]")


def _parse_model_overrides(pairs: list[str], parser: argparse.ArgumentParser) -> dict:
    overrides: dict[str, str] = {}
    for pair in pairs:
        agent, sep, spec = pair.partition("=")
        if not sep or not agent or not spec:
            parser.error(f"--model expects agent=provider/name, got {pair!r}")
        try:
            parse_spec(spec)
        except ModelRegistryError as exc:
            parser.error(f"--model {pair!r}: {exc}")
        overrides[agent.strip()] = spec.strip()
    try:
        return normalize_model_overrides(overrides)   # 'devops' → 'devops_agent'
    except ValueError as exc:
        parser.error(str(exc))


def main() -> None:
    parser = argparse.ArgumentParser(description="AI Software Factory")
    parser.add_argument("requirement", nargs="*", help="What to build")
    parser.add_argument(
        "--repo", metavar="PATH_OR_URL",
        help="Existing repo to modify (local path or GitHub URL)",
    )
    parser.add_argument(
        "--model", metavar="AGENT=PROVIDER/NAME", action="append", default=[],
        help="Override the model for one agent, e.g. coder=ollama/codestral. "
             "Repeatable.",
    )
    parser.add_argument(
        "--agents", metavar="LIST",
        help="Comma-separated specialist agents to run after code approval "
             "(security, devops, docs) or 'none'. Default: config value.",
    )
    parser.add_argument(
        "--no-cache", action="store_true",
        help="Skip the spec cache even when an identical requirement was built before",
    )
    args = parser.parse_args()

    requirement = " ".join(args.requirement) or "Build a secure user authentication system."
    repo_path   = args.repo

    model_overrides = _parse_model_overrides(args.model, parser) or None
    agents = None
    if args.agents is not None:
        agents = [] if args.agents.strip().lower() == "none" else [
            a.strip() for a in args.agents.split(",") if a.strip()
        ]

    print("=== TDD Software Factory Pipeline ===")
    print(f"  Architect:   {OPUS_ID}   (spec_writer, spec_auditor)")
    print(f"  Engineering: {SONNET_ID}  (qa_engineer, coder, code_auditor)")
    print(f"  Requirement: {requirement}")
    if repo_path:
        print(f"  Repo:        {repo_path}")
    if model_overrides:
        for agent, spec in model_overrides.items():
            print(f"  Override:    {agent} → {spec}")
    if agents is not None:
        print(f"  Specialists: {', '.join(agents) if agents else 'disabled'}")
    print()

    project_dir = run_pipeline(
        requirement,
        repo_path=repo_path,
        on_event=on_event,
        agents=agents,
        model_overrides=model_overrides,
        use_spec_cache=False if args.no_cache else None,
    )

    pr_url_file = project_dir / "pr_url.txt"
    pr_url      = pr_url_file.read_text().strip() if pr_url_file.exists() else None

    print(f"\n{'=' * 60}")
    print(f"  Pipeline complete!")
    print(f"  Project saved to: {project_dir.resolve()}")
    if pr_url:
        print(f"  GitHub PR:        {pr_url}")
    print(f"{'=' * 60}\n")

    print("Generated files:")
    for f in sorted(project_dir.rglob("*")):
        if f.is_file():
            print(f"  {f.relative_to(project_dir)}")


if __name__ == "__main__":
    main()
