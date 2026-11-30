"""Shared deterministic settings for opt-in v11."""
import json
from pathlib import Path

def config():
    return json.loads(Path(__file__).with_suffix(".json").read_text(encoding="utf-8"))

def subtitle_anchor_ratio():
    from .v11_admission import enabled
    return config()["subtitle"]["anchor_y_ratio"] if enabled() else .833
