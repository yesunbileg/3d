from collections import Counter
import sys
from pathlib import Path

# This entry point also works when mounted without the Git checkout.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gametoblend.common import dump, error_text, read
from gametoblend.unity import extract


stage = Path(sys.argv[1])
request = read(stage / "input.json")
root = Path("/game-input")
if request["files"].get("unity-native"):
    result = extract(root, stage, request["files"], request.get("only"), request.get("selected_file"),
                     index_only=request.get("index_only", False), material_preview=request.get("material_preview", False))
else:
    from gametoblend.unitypackage import prepare

    entries, inventory, errors = [], Counter(), []
    external = Path(request["source_files"]) if request.get("source_files") else None
    for relative in request["files"]["unity-package"]:
        try:
            assets, count = prepare(root, stage, relative, external=external, only=request.get("only"),
                                    index_only=request.get("index_only", False), preview=request.get("material_preview", False))
        except Exception as exc:
            errors.append({"source": relative, "reason": error_text(exc)})
        else:
            entries.extend(assets)
            inventory.update(count)
    result = {"entries": entries, "inventory": dict(inventory), "unity_versions": [], "errors": errors}
dump(stage / "extraction.json", result)
