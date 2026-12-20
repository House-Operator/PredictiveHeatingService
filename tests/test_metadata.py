"""The JSON files of the component are valid and the English translation matches strings.json."""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).parent.parent
COMPONENT = ROOT / "custom_components" / "predictive_heating"


def _json_files() -> list[Path]:
    return [*COMPONENT.glob("*.json"), *COMPONENT.glob("translations/*.json"), ROOT / "hacs.json"]


def test_json_files_are_valid() -> None:
    files = _json_files()
    assert COMPONENT / "manifest.json" in files and COMPONENT / "strings.json" in files
    for path in files:
        json.loads(path.read_text(encoding="utf-8"))  # raises on invalid JSON


def test_english_translation_matches_strings_json() -> None:
    strings = json.loads((COMPONENT / "strings.json").read_text(encoding="utf-8"))
    english = json.loads((COMPONENT / "translations" / "en.json").read_text(encoding="utf-8"))
    assert strings == english, "translations/en.json differs from strings.json"
