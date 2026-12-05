import itertools
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import uuid
from collections import Counter
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from . import __version__
from .analyzer import analyze
from .common import CATEGORIES, Hold, artifact, contained_path, data_hash, dump, encode, error_text, file_hash, read, safe_name
from .isolation import PROJECT, TOOL_DIR, blender_executable, check_isolation, worker
from .learning import Experience, METHODS, fingerprint, now


ADAPTERS = {"unity": "UnityPy", "unity-package": "Unity package GUID index", "unity-mixed": "UnityPy and Unity package GUID index"}
HOLD_MESSAGES = {
    "unity-project": "This is Unity source. Provide a compiled asset bundle or Unity data folder.",
    "unity-unreadable": "Unity layout detected, but no supported unencrypted bundle or serialized file was found.",
    "archive": "Provide the unpacked, authorized Unity asset bundle or data directory.",
    "godot": "Godot detected. No verified Godot adapter is installed.",
    "unreal": "Unreal detected. No verified Unreal adapter is installed.",
    "source": "Source engine detected. No verified Source adapter is installed.",
    "unknown": "No supported engine signature was found.",
}
CATALOG_NAMESPACE = uuid.UUID("afeb2301-a8fe-450e-ace1-738a5266d9d3")
RECOVERY_MODEL = TOOL_DIR / "AssetStudioMod" / "AssetStudioModCLI"
DECODER_PACKAGES = ("UnityPy", "Pillow", "PyYAML", "texture2ddecoder", "etcpak", "astc-encoder-py",
                    "lz4", "fmod_toolkit")


def toolchain():
    blender = blender_executable()
    if blender:
        result = subprocess.run([blender, "--version"], capture_output=True, text=True, timeout=15, check=True)
        lines = result.stdout.splitlines()
        blender_version = lines[0].strip()
        build = next((line.strip().partition(":")[2].strip() for line in lines[1:]
                      if line.strip().startswith("build hash:")), None)
        if build:
            blender_version += f" ({build})"
    else:
        blender_version = "Blender unavailable"
    components = [blender_version, f"Python {'.'.join(map(str, sys.version_info[:3]))}"]
    for package in DECODER_PACKAGES:
        try:
            installed = version(package)
        except PackageNotFoundError:
            installed = "unavailable"
        components.append(f"{package} {installed}")
    return " / ".join(components)


def revision():
    sources = sorted(Path(__file__).resolve().parent.glob("*.py")) + [Path(__file__).with_name("skills.json")]
    return data_hash([(path.name, file_hash(path)) for path in sources])[:20]


def catalogs(path):
    ids = {name: str(uuid.uuid5(CATALOG_NAMESPACE, name)) for name in CATEGORIES}
    definitions = ["# Blender Asset Library Catalog Definition File", "VERSION 1", ""]
    definitions.extend(f"{uid}:{name}:{name}" for name, uid in ids.items())
    (path / "blender_assets.cats.txt").write_text("\n".join(definitions) + "\n", encoding="utf-8")
    return ids


def hold_entry(entry, *reasons):
    return {**entry, "status": "HOLD", "reasons": [*entry.get("reasons", []), *reasons]}


def issue_entry(kind, source, reason):
    return {"id": data_hash([kind, source, reason])[:24], "name": source, "category": "Objects",
            "source": {"file": source, "class": kind}, "status": "HOLD", "reasons": [reason]}


def publish_verified_pair(products):
    # The library itself is only made visible after publication. Verify both
    # private copies before renaming either, and never replace an earlier asset.
    pending, installed = [], []
    try:
        for source, destination, sha in products:
            if destination.exists() or destination.is_symlink():
                raise Hold(f"Asset output already exists: {destination.name}")
            if not isinstance(sha, str) or len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha):
                raise Hold(f"Missing Blender worker SHA-256 for {destination.suffix}")
            with tempfile.NamedTemporaryFile(dir=destination.parent, prefix=".publish-",
                                             suffix=".tmp", delete=False) as handle:
                copy = Path(handle.name)
            pending.append((copy, destination, sha))
            shutil.copyfile(source, copy)
            if file_hash(copy) != sha:
                raise Hold(f"Asset {destination.suffix} SHA-256 changed after Blender validation")
        for copy, destination, sha in pending:
            copy.replace(destination)
            installed.append(destination)
            if file_hash(destination) != sha:
                raise Hold(f"Published {destination.suffix} SHA-256 does not match Blender validation")
    except BaseException:
        for destination in installed:
            destination.unlink(missing_ok=True)
        raise
    finally:
        for copy, _, _ in pending:
            copy.unlink(missing_ok=True)


def install_outputs(entries, final, staging):
    by_hash = {}
    for entry in entries:
        name = f"{safe_name(entry['name'])} [{entry['id'][:12]}]"
        if entry["status"] == "FILE":
            try:
                filename = artifact(staging, entry.pop("staged_file"))
                sha = file_hash(filename)
                if sha != entry["file_meta"]["sha256"]:
                    raise Hold("Extracted media SHA-256 changed before publication")
                key = (entry["category"], filename.suffix, sha)
                if key in by_hash:
                    existing = by_hash[key]
                    entry["file"] = existing["file"]
                    entry["duplicate_of"] = existing["id"]
                else:
                    destination = final / entry["category"] / (name + filename.suffix)
                    # Do not expose partial bytes or replace a completed file until
                    # the copy on the destination filesystem has the recorded hash.
                    with tempfile.NamedTemporaryFile(dir=destination.parent, prefix=".media-",
                                                     suffix=".tmp", delete=False) as pending:
                        temporary = Path(pending.name)
                    try:
                        shutil.copyfile(filename, temporary)
                        if file_hash(temporary) != sha:
                            raise Hold("Copied media SHA-256 changed before publication")
                        temporary.replace(destination)
                    finally:
                        temporary.unlink(missing_ok=True)
                    entry["file"] = destination.relative_to(final).as_posix()
                    by_hash[key] = entry
                entry["sha256"] = sha
            except Exception as exc:
                entry.update(hold_entry(entry, error_text(exc)))
        if entry["status"] in {"READY", "PREVIEW"}:
            folder = final / entry["category"] if entry["status"] == "READY" else final / "PREVIEW"
            folder.mkdir(exist_ok=True)
            destination = folder / f"{name}.blend"
            preview = final / "previews" / f"{name}.png"
            try:
                source = artifact(staging, entry.pop("candidate"))
                thumbnail = artifact(staging, entry.pop("candidate_preview"))
                hashes = entry.pop("candidate_hashes", {})
                publish_verified_pair(((source, destination, hashes.get("blend")),
                                       (thumbnail, preview, hashes.get("preview"))))
                entry["file"] = destination.relative_to(final).as_posix()
                entry["sha256"] = hashes["blend"]
                entry["preview"] = preview.relative_to(final).as_posix()
                entry["preview_sha256"] = hashes["preview"]
                entry["preview_kind"] = "workbench_geometry_texture"
            except Exception as exc:
                entry.update(hold_entry(entry, error_text(exc)))
        if entry["status"] == "HOLD":
            filename = final / "HOLD" / f"{name}.json"
            entry["report"] = filename.relative_to(final).as_posix()
            dump(filename, entry)
    return entries


def compile_assets(entries, stage, library, category_ids, experience, run_id, tools, rev, recipe, timeout, progress,
                   warn_history):
    queued = [entry for entry in entries if entry["status"] == "BUILD"]
    blender = blender_executable()
    if not blender:
        for entry in queued:
            entry.update(hold_entry(entry, "Blender executable is unavailable"))
            entry.pop("spec", None)
        return []
    attempts = []
    configs = {}
    interrupted = {}
    for entry in queued:
        uid = entry["id"]
        key = fingerprint(entry["features"], tools, rev)
        methods = [recipe] if recipe else [method for method, settings in METHODS.items() if settings["baseline"]]
        if not recipe and experience is not None:
            try:
                methods = experience.compatible(key, tools, rev)
            except (OSError, sqlite3.Error) as exc:
                warn_history(exc)
                experience = None
        configs[uid] = (key, iter(methods))
        entry["attempts"] = []
    for batch_number in itertools.count(1):
        active = []
        jobs = []
        for entry in queued:
            uid = entry["id"]
            method = interrupted.pop(uid, None) or next(configs[uid][1], None)
            if method:
                jobs.append({"id": uid, "spec": entry["spec"], "recipe": method,
                             "catalog": category_ids[entry["category"]]})
                active.append(entry)
            else:
                entry.update(hold_entry(entry, "No compatible recipe passed Blender validation",
                                        *(item["error"] for item in entry["attempts"] if "error" in item)))
        if not jobs:
            break
        progress(f"Blender build and validation {batch_number} · {len(jobs)} asset(s)")
        request, result = f"build-{batch_number}.json", f"result-{batch_number}.json"
        dump(stage / request, jobs)
        log = library / "logs" / f"blender-{batch_number}.log"
        status = worker(
            [blender, "--background", "--threads", "2", "--factory-startup", "--disable-autoexec", "-noaudio",
             "--python-exit-code", "90", "--python", PROJECT / "gametoblend" / "blender_worker.py",
             "--", stage, request, result],
            stage, log, extras=(blender.parent,), timeout=timeout,
        )
        try:
            results = {record["id"]: record for record in read(artifact(stage, result))}
        except (ValueError, OSError):
            results = {}
        try:
            current = read(artifact(stage, Path(result).with_suffix(".active"))) if status else None
        except (ValueError, OSError):
            current = None
        if status and not results and current not in [job["id"] for job in jobs]:
            detail = log.read_text(errors="replace").strip()[-1200:]
            raise RuntimeError(f"Blender worker could not start a build (exit {status}). {detail}")
        queued = []
        after_interruption = False
        for entry, job in zip(active, jobs, strict=True):
            uid = entry["id"]
            method = job["recipe"]
            if after_interruption and uid not in results:
                interrupted[uid] = method
                queued.append(entry)
                continue
            after_interruption |= uid == current
            evidence = results.get(uid) or {"error": f"Blender worker returned {status} before producing validation evidence"}
            log_ref = log.relative_to(library).as_posix()
            passed = bool(evidence.get("checks"))
            detail = {"recipe": method, "checks": evidence["checks"], "log": log_ref} if passed else {
                "recipe": method, "error": evidence["error"], "log": log_ref,
            }
            entry["attempts"].append(detail)
            attempts.append((run_id, uid, configs[uid][0], method, "PASS" if passed else "FAIL", encode(detail)))
            if passed:
                entry.update(evidence.get("provenance", {}))
                preview = entry.get("preview_reasons") or entry.get("material_approximations")
                entry.update(status="PREVIEW" if preview else "READY", recipe=method, qa=evidence["checks"],
                             candidate=evidence["file"], candidate_preview=evidence["preview"],
                             candidate_hashes=evidence.get("hashes", {}))
            else:
                queued.append(entry)
    for entry in entries:
        entry.pop("spec", None)
    return attempts


def recover_fbx(stage, library, root, selected_file, only, timeout, progress):
    report = library / "HOLD" / "assetstudio-recovery.json"

    def report_hold(code, reason, exports):
        result = {"status": "HOLD", "code": code, "reason": reason, "exports": exports}
        dump(report, result)
        progress(f"AssetStudio recovery HOLD: {reason} See HOLD/{report.name}.")
        return result

    if not RECOVERY_MODEL.is_file() or not shutil.which(str(RECOVERY_MODEL)):
        return report_hold("tool_unavailable",
                           f"AssetStudioMod CLI is missing or not executable at {RECOVERY_MODEL}. "
                           "Run ./bin/setup --unity-tools with a writable GAMETOBLEND_TOOLS directory.", [])
    requests = (
        ("objects", ["--mode", "splitObjects", "--fbx-animation", "auto"]),
        ("animators", ["--mode", "animator", "--fbx-animation", "auto"]),
    )
    progress("AssetStudioMod FBX export")
    exports = []
    for key, args in requests:
        directory = stage / f"recovery-{key}"
        directory.mkdir()
        log = library / "logs" / f"assetstudio-{key}.log"
        asset_input = Path("/game-input") / (selected_file or "")
        cmd = [RECOVERY_MODEL, asset_input, *args, "--output", directory]
        if only:
            cmd.extend(("--filter-by-name", only))
        status = worker(cmd, stage, log, source=root, extras=(TOOL_DIR / "AssetStudioMod", TOOL_DIR / "dotnet"), timeout=timeout)
        files = []
        for path in sorted(directory.rglob("*")):
            # Skip generated arbitrary extensions, links, and anything outside the worker's export directory.
            if path.suffix.casefold() not in {".fbx", ".png", ".jpg", ".bmp", ".tga", ".webp"} or path.is_symlink():
                continue
            relative = path.relative_to(directory)
            try:
                path = artifact(directory, relative)
            except Hold:
                continue
            target = library / "HOLD" / "AssetStudio" / key / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
            files.append(target.relative_to(library).as_posix())
        exports.append({"mode": key, "exit": status, "files": files, "log": log.relative_to(library).as_posix()})
    if any(export["exit"] != 0 for export in exports):
        return report_hold("worker_failed", "At least one AssetStudioMod export failed; check its log.", exports)
    if not any(Path(file).suffix.casefold() == ".fbx" for export in exports for file in export["files"]):
        return report_hold("no_fbx", "AssetStudioMod produced no FBX; check the source, filter and export logs.", exports)
    return report_hold("validation_required", "FBX recovery assets require original source and Blender validation.", exports)


def package_source_files(probe, source_files):
    if not source_files:
        return None
    if len(probe["files"].get("unity-package", [])) != 1:
        raise ValueError("SourceFiles requires a single Unity editor package")
    folder = Path(source_files).expanduser().resolve(strict=True)
    if not folder.is_dir():
        raise ValueError("SourceFiles must be a directory")
    return folder


def run(
    source, output, db, permission, *, name=None, only=None, recovery=False, timeout=900,
    progress=print, recipe=None, material_preview=False, source_files=None,
):
    if not permission or not permission.strip():
        raise ValueError("A permission note is required for the input files")
    if recipe and recipe not in METHODS:
        raise ValueError("Unknown Blender recipe")
    source, root, probe = analyze(source)
    external = package_source_files(probe, source_files)
    output = Path(output).expanduser().resolve()
    db = Path(db).expanduser().resolve()
    if source.is_dir() and (contained_path(source, output) or contained_path(source, db)):
        raise ValueError("Choose an output and experience database outside the input directory")
    output.mkdir(parents=True, exist_ok=True)
    project_name = name or (source.name if source.is_dir() else source.stem)
    game_folder = output / safe_name(project_name)
    game_folder.mkdir(exist_ok=True)
    if not game_folder.resolve().is_relative_to(output) or (source.is_dir() and contained_path(source, game_folder)):
        raise ValueError("Library destination resolves outside the output or inside the input")
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
    library_final = game_folder / run_id
    engine = probe["engine"]
    input_count = len(probe["files"].get("unity-native", [])) + len(probe["files"].get("unity-package", []))
    progress(f"Detected {engine} · {input_count} Unity input file(s)")
    tools, rev = toolchain(), revision()
    history_warnings = []

    def warn_history(exc):
        message = f"Experience database {db} is unavailable ({error_text(exc)}). Use --db to select a writable SQLite file."
        history_warnings.append(message)
        progress(message)

    try:
        store = Experience(db)
    except (OSError, sqlite3.Error) as exc:
        warn_history(exc)
        store = None
    with tempfile.TemporaryDirectory(prefix=".building-", dir=game_folder) as pending:
        staging, library = Path(pending) / "stage", Path(pending) / "library"
        staging.mkdir()
        (staging / "candidates").mkdir()
        library.mkdir()
        for folder in (*CATEGORIES, "HOLD", "previews", "logs"):
            (library / folder).mkdir()
        category_ids = catalogs(library)
        config = probe["files"]
        index = {
            "format": 1, "pipeline": __version__, "run_id": run_id, "engine": engine, "name": project_name,
            "created_at": now(), "toolchain": tools, "revision": rev,
            "profile": {"permission_note": permission.strip(), "file_filter": only, "input": source.name, "files": config},
            "catalogs": category_ids,
        }
        if external:
            index["profile"]["source_files"] = external.name
        attempts = []
        if engine in ADAPTERS:
            extras = (external,) if external else ()
            check_isolation(staging, source=root, extras=extras)
            dump(staging / "input.json", {"files": config, "only": only, "selected_file": probe["selected_file"],
                                          "material_preview": material_preview, "source_files": str(external) if external else None})
            progress(f"{ADAPTERS[engine]} dependency mapping")
            log_name = {"unity": "unitypy.log", "unity-package": "unitypackage.log", "unity-mixed": "unity-mixed.log"}[engine]
            log = library / "logs" / log_name
            status = worker([sys.executable, PROJECT / "gametoblend" / "extract_worker.py", staging],
                            staging, log, source=root, extras=extras, timeout=timeout)
            try:
                extraction = read(artifact(staging, "extraction.json"))
            except (OSError, ValueError):
                extraction = {"entries": [], "inventory": {}, "unity_versions": [], "errors": [{
                    "source": source.name, "reason": f"Source worker failed before preparing assets (exit {status}). See logs/{log.name}."
                }]}
            entries = extraction["entries"]
            index["inventory"] = extraction["inventory"]
            index["profile"]["unity_versions"] = extraction["unity_versions"]
            input_diagnostics = extraction.get("input_diagnostics", [])
            if input_diagnostics:
                index["input_diagnostics"] = input_diagnostics
                for diagnostic in input_diagnostics:
                    progress(f"{diagnostic['source']}: {diagnostic['reason']}")
            selected_native = {probe["selected_file"]} if probe["selected_file"] else set(config.get("unity-native", []))
            unsupported_scenes = {item["source"] for item in input_diagnostics
                                  if item["code"] == "unsupported_unity_streamed_scene"}
            scene_only = bool(selected_native and selected_native <= unsupported_scenes
                              and not config.get("unity-package"))
            entries.extend(issue_entry("unreadable", item["source"], item["reason"]) for item in extraction["errors"])
            entries.extend(issue_entry("unreadable", file, HOLD_MESSAGES["unity-unreadable"])
                           for file in config.get("unity-unreadable", []))
            if not entries and not scene_only:
                entries.append(issue_entry("empty", source.name, "No supported assets matched this input or filter"))
            attempts = compile_assets(entries, staging, library, category_ids, store, run_id, tools, rev, recipe, timeout, progress,
                                      warn_history)
            if recovery and config.get("unity-native") and not scene_only:
                index["recovery"] = recover_fbx(staging, library, root, probe["selected_file"], only, timeout, progress)
        else:
            entries = [issue_entry(engine, source.name, HOLD_MESSAGES[engine])]
            index["inventory"] = {}
        install_outputs(entries, library, staging)
        index["entries"] = entries
        counts = Counter(entry["status"] for entry in entries)
        index["summary"] = {status: counts[status] for status in ("READY", "FILE", "PREVIEW", "HOLD")}
        if counts["INDEXED"]:
            index["summary"]["INDEXED"] = counts["INDEXED"]
        if history_warnings:
            index["experience_warnings"] = history_warnings
        dump(library / "asset_index.json", index)
        library.rename(library_final)
    if store is not None:
        try:
            store.record(run_id, index, library_final, attempts)
        except (OSError, sqlite3.Error) as exc:
            progress(f"Library saved. Experience write failed: {error_text(exc)}")
    progress(" · ".join(f"{status} {count}" for status, count in index["summary"].items()))
    return library_final, index
