"""
Knowledge-base ingestion CLI (ROADMAP Phase 7).

    python ingest.py --url https://docs.myapi.com --pdf ./openapi-spec.pdf \
                     --file notes.md --dir ./existing-codebase --namespace global
    python ingest.py --stats

Every source flag is repeatable; everything lands in the namespace given by
--namespace (default "global"). Exits 1 with the reason when the knowledge
base is unavailable (missing deps, unreachable embedder, or RAG disabled).
"""
import argparse
import sys
from typing import Callable

from config import get_settings

import rag


def _unavailable_reason() -> str:
    settings = get_settings()
    if not settings.get("rag", "enabled", default=False):
        return "RAG is disabled (rag.enabled=false; set AI_SWARM_RAG=1 to enable)"
    return (rag.KnowledgeBase(settings=settings).unavailable_reason
            or "unknown reason")


def _ingest_one(label: str, action: Callable[[], int]) -> int:
    """Run one ingestion, print its per-source chunk count, never raise."""
    try:
        count = action()
    except Exception as exc:   # noqa: BLE001 — report and continue with the rest
        print(f"  FAILED   {label}: {exc}")
        return 0
    print(f"  {count:>5} chunks  {label}")
    return count


def _print_stats(kb: rag.KnowledgeBase) -> None:
    stats = kb.stats()
    if not stats:
        print("Knowledge base is empty.")
        return
    print("Knowledge base contents:")
    for namespace, count in sorted(stats.items()):
        print(f"  {namespace:<24} {count} chunks")
    print(f"  {'TOTAL':<24} {sum(stats.values())} chunks")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Ingest documents into the AI Software Factory knowledge base"
    )
    parser.add_argument("--url", action="append", default=[], metavar="URL",
                        help="Web page to fetch, chunk, and index (repeatable)")
    parser.add_argument("--pdf", action="append", default=[], metavar="PATH",
                        help="PDF document to index (repeatable, needs pypdf)")
    parser.add_argument("--file", action="append", default=[], metavar="PATH",
                        help="Text/markdown/code file to index (repeatable)")
    parser.add_argument("--dir", action="append", default=[], metavar="PATH",
                        help="Directory to walk and index (repeatable)")
    parser.add_argument("--namespace", default=rag.DEFAULT_NAMESPACE,
                        help=f"Target namespace (default: {rag.DEFAULT_NAMESPACE})")
    parser.add_argument("--stats", action="store_true",
                        help="Print per-namespace chunk counts and exit")
    args = parser.parse_args()

    if not (args.url or args.pdf or args.file or args.dir or args.stats):
        parser.error("nothing to do — pass --url/--pdf/--file/--dir or --stats")

    kb = rag.get_knowledge_base()
    if kb is None:
        print(f"Knowledge base unavailable: {_unavailable_reason()}")
        sys.exit(1)

    if args.stats:
        _print_stats(kb)
        return

    print(f"Ingesting into namespace {args.namespace!r}:")
    total = 0
    for url in args.url:
        total += _ingest_one(url, lambda u=url: kb.ingest_url(u, namespace=args.namespace))
    for path in args.pdf + args.file:
        total += _ingest_one(path, lambda p=path: kb.ingest_file(p, namespace=args.namespace))
    for path in args.dir:
        total += _ingest_one(path, lambda p=path: kb.ingest_directory(p, namespace=args.namespace))

    print(f"\nDone — {total} chunks indexed into {args.namespace!r}.")


if __name__ == "__main__":
    main()
