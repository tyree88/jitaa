"""Host configuration for the dashboard's local agents. No browser-supplied paths."""
import json
import os
from pathlib import Path
import re
from shutil import which

from cluster_settings import ROOT

MODEL = "Qwen3 4B Instruct 2507"
DIGEST = "3605803b982cb64aead44f6c1b2ae36e3acdb41d8e46c8a94c6533bc4c67e597"

WEIGHTS = "ac2d97712095a558e31573f62f466a3f9d93990898b0ec79d7c974c1780d524a"


def catalog():
    scratch = ROOT / ".scratch"
    models = [
        (MODEL, Path(os.getenv("EA_PLANNER_MODEL", scratch / "planner.gguf")), DIGEST),
        ("Qwen3 0.6B", Path(os.getenv("EA_MODEL", scratch / "qwen.gguf")), WEIGHTS),
    ]
    manifest = Path(os.getenv("EA_GATEWAY_MODELS", scratch / "operations/models.json"))
    if manifest.exists():
        extra = json.loads(manifest.read_text())
        if not isinstance(extra, list) or len(extra) > 32:
            raise ValueError("Invalid model list")
        for row in extra:
            if set(row) != {"name", "path", "sha256"}:
                raise ValueError("Invalid model fields")
            path = Path(row["path"])
            if not path.is_absolute() or path.suffix.lower() != ".gguf":
                raise ValueError("Expected an absolute GGUF path")
            models.append((row["name"], path, row["sha256"]))
    result = {}
    labels = set()
    for name, path, digest in models:
        if (not re.fullmatch(r"[\w][\w .+:/()-]{0,79}", name) or name.strip() != name
                or not re.fullmatch("[0-9a-f]{64}", digest)
                or name.casefold() in labels or digest in result):
            raise ValueError("Invalid or ambiguous local model")
        if path.is_file() and os.access(path, os.R_OK):
            labels.add(name.casefold())
            result[digest] = (name, path)
    return result


def resolve_model(selection):
    name, path = catalog()[selection["id"]]
    if name != selection["name"]:
        raise ValueError("Model configuration changed")
    return path, selection["id"]


if __name__ == "__main__":
    models = catalog()
    print(json.dumps({"runner": bool(which("llama-server")),
                      "research": WEIGHTS, "planner": DIGEST,
                      "models": [{"id": digest, "name": name} for digest, (name, _) in models.items()]}))
