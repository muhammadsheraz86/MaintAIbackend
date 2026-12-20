"""Pydantic-validated loader for the 6 qualitative YAML failure-mode knowledge files."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from app.models.domain import EquipmentCategory

KNOWLEDGE_DIR = Path(__file__).resolve().parent


class FailureModeEntry(BaseModel):
    """Qualitative failure-mode guide entry (NO numeric limits, torque, intervals, or part #s)."""

    model_config = ConfigDict(extra="forbid")

    failure_mode_id: str = Field(pattern=r"^LIB_[A-Z0-9_]+$")
    name: str = Field(min_length=2, max_length=120)
    typical_symptoms: list[str] = Field(min_length=1)
    visual_signs: list[str] = Field(default_factory=list)
    discriminating_checks: list[str] = Field(min_length=1)
    hazards: list[str] = Field(min_length=1)


class FailureModeLibraryFile(BaseModel):
    """Schema validating each category YAML file at app startup."""

    model_config = ConfigDict(extra="forbid")

    category: EquipmentCategory
    review_status: Literal["draft_pending_engineer_review", "engineer_approved"]
    entries: list[FailureModeEntry] = Field(min_length=1)


class KnowledgeLibrary:
    """In-memory validated index of qualitative failure-mode guides keyed by category."""

    def __init__(self, by_category: dict[str, FailureModeLibraryFile]) -> None:
        self._by_category = by_category

    def get_entries_for_category(self, category: str) -> list[dict[str, object]]:
        lib = self._by_category.get(category)
        if lib is None:
            return []
        return [entry.model_dump() for entry in lib.entries]

    @property
    def loaded_categories(self) -> list[str]:
        return sorted(self._by_category.keys())


def load_knowledge_library(directory: Path | None = None) -> KnowledgeLibrary:
    """Load and Pydantic-validate all 6 YAML failure-mode files at startup."""
    root = directory or KNOWLEDGE_DIR
    by_category: dict[str, FailureModeLibraryFile] = {}
    yaml_files = sorted(root.glob("*.yaml"))
    for path in yaml_files:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        parsed = FailureModeLibraryFile.model_validate(raw)
        if parsed.category.value in by_category:
            raise ValueError(f"Duplicate knowledge YAML for category: {parsed.category.value}")
        by_category[parsed.category.value] = parsed

    missing = [cat.value for cat in EquipmentCategory if cat.value not in by_category]
    if missing:
        raise ValueError(f"Missing qualitative failure-mode YAML files for: {', '.join(missing)}")
    return KnowledgeLibrary(by_category)
