import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

from .analyzer import analyze
from .indexing import source_index
from .isolation import PROJECT, TOOL_DIR, check_isolation
from .learning import Experience
from .pipeline import run, toolchain


if (PROJECT / "pyproject.toml").is_file() and (PROJECT / "bin" / "setup").is_file():
    DEFAULT_OUTPUT = PROJECT / "output"
    DEFAULT_DB = PROJECT / "learning" / "experience.db"
else:
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share").expanduser()
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state").expanduser()
    DEFAULT_OUTPUT = data / "gametoblend" / "output"
    DEFAULT_DB = state / "gametoblend" / "experience.db"


def parser():
    cli = argparse.ArgumentParser(prog="gametoblend", description="Convert authorized Unity assets into a local Blender library")
    cmd = cli.add_subparsers(dest="command", required=True)

    probe = cmd.add_parser("analyze", help="Identify the engine and candidate files")
    probe.add_argument("source", type=Path)

    index = cmd.add_parser("index", help="Index source dependencies and select diagnostic tools")
    index.add_argument("source", type=Path)
    index.add_argument("--source-files", type=Path, help="Companion SourceFiles for a .unitypackage")
    index.add_argument("--material-preview", action="store_true", help="Include approximate material evidence")
    index.add_argument("--only", help="Filter by asset name or Unity container path")
    index.add_argument("--timeout", type=int, default=120)
    convert = cmd.add_parser("run", help="Build and verify a Blender asset library")
    convert.add_argument("source", type=Path)
    convert.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    convert.add_argument("--db", type=Path, default=DEFAULT_DB)
    convert.add_argument("--permission-note", required=True, help="Short note documenting permission to use the input")
    convert.add_argument("--name", help="Library name")
    convert.add_argument("--only", help="Filter by asset name or Unity container path")
    convert.add_argument("--source-files", type=Path, help="Companion SourceFiles for a .unitypackage")
    convert.add_argument("--recovery", action="store_true", help="Also export AssetStudio FBX candidates into HOLD")
    convert.add_argument("--material-preview", action="store_true", help="Build editable previews for approximate materials")
    convert.add_argument("--timeout", type=int, default=900, help="Maximum seconds per background worker")

    history = cmd.add_parser("history", help="Inspect stored passes, failures and qualified recipes")
    history.add_argument("--db", type=Path, default=DEFAULT_DB)

    cmd.add_parser("tools", help="Show the installed Unity and Blender tools")
    cmd.add_parser("gui", help="Open the desktop folder picker")
    return cli


def print_json(data):
    print(json.dumps(data, ensure_ascii=False, indent=2))


def show_tools():
    binaries = {
        "AssetStudioMod": TOOL_DIR / "assetstudio",
        "AssetRipper": TOOL_DIR / "assetripper",
        "bubblewrap": shutil.which("bwrap"),
    }
    print(toolchain(), flush=True)
    for name, path in binaries.items():
        print(f"{name}  {path if path and Path(path).exists() else 'unavailable'}")
    with tempfile.TemporaryDirectory(prefix="gametoblend-tools-") as directory:
        check_isolation(Path(directory))
    print("Asset worker isolation ready")


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        if args.command == "analyze":
            print_json(analyze(args.source)[2])
        elif args.command == "index":
            report = source_index(args.source, args.only, args.timeout, source_files=args.source_files,
                                  material_preview=args.material_preview)
            print_json(report)
            if report.get("errors") and not any(report["summary"].get(status) for status in ("SOURCE_PASS", "INDEXED")):
                return 2
        elif args.command == "run":
            if args.timeout < 1:
                raise ValueError("--timeout must be at least one second")
            path, index = run(
                args.source, args.output, args.db, args.permission_note, name=args.name,
                only=args.only, recovery=args.recovery, timeout=args.timeout, material_preview=args.material_preview,
                source_files=args.source_files, progress=lambda msg: print(msg, flush=True),
            )
            print(path)
            return 2 if sum(index["summary"].get(status, 0) for status in ("READY", "FILE", "PREVIEW")) == 0 else 0
        elif args.command == "history":
            try:
                report = Experience(args.db).inspect()
            except (OSError, sqlite3.Error) as exc:
                raise RuntimeError(f"Cannot read experience database {args.db}. Use --db to select a readable SQLite file. {exc}") from exc
            print_json(report)
        elif args.command == "tools":
            show_tools()
        elif args.command == "gui":
            from .gui import launch
            launch(DEFAULT_OUTPUT, DEFAULT_DB)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"gametoblend: {exc}", file=sys.stderr)
        return 1
    return 0
