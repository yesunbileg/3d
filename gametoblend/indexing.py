"""Read-only source indexing and evidence-based tool selection."""
import sys
import tempfile
from collections import Counter
from pathlib import Path

from .analyzer import analyze
from .common import dump, read
from .isolation import PROJECT, check_isolation, worker
from .pipeline import ADAPTERS, package_source_files


ROUTES = (
    (("light pathid",),
     "light_fidelity", "UnityPy", "Compare source color, intensity, transform and on/off state against Unity and Blender."),
    (("particlesystemrenderer", "linerenderer", "trailrenderer"),
     "effect_fidelity", "UnityPy", "Resolve effect materials and compare source timing, size, and color."),
    (("mecanim", "animator", "avatar", "clip ", "binding to a converted asset"),
     "animation_binding", "AssetStudioMod", "Compare Unity clip IDs, target bones and sampled playback in Blender."),
    (("shader", "unmapped textures", "source slots", "surface mode", "material slot", "texture wrap", "materiallist"),
     "material_mapping", "AssetRipper", "Inspect shader and material properties, then verify the Blender node mapping."),
    (("skin", "bind pose", "blend shape", "bone influence"),
     "deformation", "AssetStudioMod", "Check bone targets, source weights and deformed geometry."),
    (("pathid", "guid", "external", "missing", "dependency", "resource"),
     "source_dependency", "UnityPy", "Resolve source-file and PathID references before conversion."),
)


def diagnostic(reason):
    folded = reason.casefold()
    for phrases, code, tool, check in ROUTES:
        if any(phrase in folded for phrase in phrases):
            return {"code": code, "tool": tool, "next_check": check}
    return {"code": "unsupported_feature", "tool": "UnityPy",
            "next_check": "Inspect the source object type and required dependencies."}


def source_index(source, only=None, timeout=120, *, source_files=None, material_preview=False):
    if timeout < 1:
        raise ValueError("--timeout must be at least one second")
    _, root, probe = analyze(source)
    external = package_source_files(probe, source_files)
    if probe["engine"] not in ADAPTERS:
        raise ValueError(f"Source indexing requires readable Unity files. Detected {probe['engine']}.")
    with tempfile.TemporaryDirectory(prefix="gametoblend-index-") as directory:
        stage = Path(directory)
        extras = (external,) if external else ()
        check_isolation(stage, source=root, extras=extras)
        dump(stage / "input.json", {"files": probe["files"], "selected_file": probe["selected_file"],
                                   "only": only, "index_only": True, "material_preview": material_preview,
                                   "source_files": str(external) if external else None})
        log = stage / "index.log"
        status = worker([sys.executable, PROJECT / "gametoblend" / "extract_worker.py", stage],
                        stage, log, source=root, extras=extras, timeout=timeout)
        if status:
            raise RuntimeError(f"Index worker exited {status}. {log.read_text(errors='replace')[-1200:]}")
        result = read(stage / "extraction.json")
    routes = Counter()
    for entry in result["entries"]:
        entry["diagnostics"] = [dict(diagnostic(reason), evidence=reason) for reason in entry.get("reasons", [])]
        routes.update({item["code"] for item in entry["diagnostics"]})
        if entry["status"] == "SOURCE_PASS":
            entry["next_tool"] = "Blender"
            entry["next_check"] = "Validate an exported file against source geometry, materials and Action playback."
        entry["clip_ids"] = [
            uid for uid, ref in entry.get("dependencies", {}).items() if ref["class"] == "AnimationClip"
        ]
    return {"engine": probe["engine"], "source_files": probe["files"], "mode": "source_index",
            "summary": dict(Counter(entry["status"] for entry in result["entries"])),
            "diagnostic_counts": dict(routes), **result}
