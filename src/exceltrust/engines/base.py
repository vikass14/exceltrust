"""Common spreadsheet processing engine interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class EngineCapabilities:

    name: str
    available: bool
    extensions: tuple[str, ...]
    supports_recalculation: bool
    supports_cached_values: bool
    preserves_workbook_structure: bool
    supports_tabular_processing: bool
    requires_native_excel: bool
    reason: str = ""


@dataclass(frozen=True)
class EngineResult:

    engine: str
    source: Path
    destination: Path
    formulas_replaced: int
    duration_seconds: float
    warnings: tuple[str, ...] = ()


class BaseEngine(ABC):

    @abstractmethod
    def capabilities(self) -> EngineCapabilities:

        """Describe engine capabilities."""

    @abstractmethod
    def convert_values_only(
        self,
        source: str | Path,
        destination: str | Path,
        allow_cached_values: bool = False,
    ) -> EngineResult:

        """Convert formulas into values safely."""
