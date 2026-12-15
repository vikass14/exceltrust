"""Optional Spire.XLS engine adapter registration."""

from pathlib import Path

from exceltrust.engines.base import (
    BaseEngine,
    EngineCapabilities,
    EngineResult,
)

from exceltrust.exceptions import (
    EngineUnavailableError,
)


class SpireEngine(BaseEngine):

    def capabilities(self) -> EngineCapabilities:

        return EngineCapabilities(
            name="spire",
            available=False,
            extensions=(".xlsx", ".xlsm"),
            supports_recalculation=True,
            supports_cached_values=True,
            preserves_workbook_structure=True,
            supports_tabular_processing=True,
            requires_native_excel=False,
            reason=(
                "Commercial engine integration, "
                "licensing and formula compatibility "
                "require validation."
            ),
        )

    def convert_values_only(
        self,
        source: str | Path,
        destination: str | Path,
        allow_cached_values: bool = False,
    ) -> EngineResult:

        raise EngineUnavailableError(
            "Spire.XLS adapter has not been validated."
        )
