"""Review Bid Forms given on the command line and write a report for each (no folder watching).

Usage: python main_simple.py path\\to\\bid.docx [more.docx ...] [--output-dir DIR]
"""
import argparse
import sys
from pathlib import Path

import anthropic

# Reuses main.py's agent, tools and prompts so both scripts share one agent and state file.
import main as core


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Review UK flood defence Bid Forms and write a report for each.")
    parser.add_argument("paths", nargs="+", type=Path, help="Bid Form(s) to review (.docx)")
    parser.add_argument(
        "-o", "--output-dir", type=Path, default=core.REPORTS_DIR,
        help=f"folder to save reports in (default: {core.REPORTS_DIR})",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    paths = [p.resolve() for p in args.paths]

    not_found = [str(p) for p in paths if not p.is_file()]
    if not_found:
        print(f"! File not found: {', '.join(not_found)}")
        return 2
    not_docx = [p.name for p in paths if p.suffix.lower() not in core.WATCHED_EXTENSIONS]
    if not_docx:
        print(f"! Only .docx Bid Forms are supported: {', '.join(not_docx)}")
        return 2
    args.output_dir.mkdir(parents=True, exist_ok=True)

    client = anthropic.Anthropic(api_key=core.KEYS_DICT["ANTHROPIC_API_KEY"])
    state = core.load_state()
    environment_id = core.get_or_create_environment(client, state)
    agent_id = core.get_or_create_agent(client, state, core.AGENT_NAME, core.SYSTEM_PROMPT, core.AGENT_TOOLS)
    print("Connected to the review agent.")

    # If the map-tag notes are missing, learn them from the given bids and any others alongside them.
    siblings = {
        p for folder in {p.parent for p in paths} for p in folder.glob("*.docx") if not p.name.startswith("~$")
    }
    core.ensure_context_files(client, environment_id, state, bids=sorted(siblings | set(paths)))

    failures = 0
    try:
        for path in paths:
            try:
                if not core.process_file(client, agent_id, environment_id, path, args.output_dir):
                    failures += 1
            except Exception as e:  # carry on with the remaining files
                print(f"! Something went wrong reviewing {path.name}: {core.redact(str(e))}")
                failures += 1
    except KeyboardInterrupt:
        print("\nStopped.")
        return 130

    print(f"\nDone: {len(paths) - failures} of {len(paths)} bid(s) reviewed.")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
