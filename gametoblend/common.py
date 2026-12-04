import hashlib
import json
import re
from pathlib import Path


CATEGORIES = (
    "Characters", "Animals", "Objects", "Buildings", "Environments", "Nature",
    "VFX", "Textures", "Audio", "UI", "Fonts",
)
CATEGORY_TERMS = {
    "Characters": {"character", "characters", "npc", "npcs", "humanoid", "дүр", "дүрүүд"},
    "Animals": {"animal", "animals", "creature", "creatures", "wildlife", "амьтан", "амьтад"},
    "Buildings": {"building", "buildings", "house", "houses", "architecture", "барилга", "байшин"},
    "Environments": {"scene", "scenes", "environment", "environments", "level", "levels", "орчин"},
    "Nature": {"nature", "plant", "plants", "vegetation", "tree", "trees", "ургамал", "мод"},
    "VFX": {"vfx", "effect", "effects", "particle", "particles", "эффект"},
}


class Hold(ValueError):
    """Required source information is missing or outside the supported formats."""


def category(name):
    words = set(re.findall(r"[^\W\d_]+", name.casefold()))
    return next((key for key, terms in CATEGORY_TERMS.items() if words & terms), "Objects")


def encode(data):
    return json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def dump(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def data_hash(data):
    return hashlib.sha256(encode(data).encode()).hexdigest()


def file_hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def safe_name(value):
    # Keep space for both the stable ID and filesystem component byte limits.
    cleaned = re.sub(r"[\\/:*?\"<>|\x00-\x1f]", "_", value).strip(" .")
    return cleaned.encode("utf-8", errors="replace")[:110].decode("utf-8", errors="ignore") or "Asset"


def artifact(staging, relative):
    candidate = staging / relative
    if candidate.is_symlink() or not candidate.is_file() or not candidate.resolve().is_relative_to(staging.resolve()):
        raise Hold(f"Invalid staged artifact: {relative}")
    return candidate


def error_text(error):
    return f"{type(error).__name__}: {error}"[:900]


def contained_path(root, path):
    root = Path(root).resolve()
    path = Path(path).resolve()
    return path == root or path.is_relative_to(root)
