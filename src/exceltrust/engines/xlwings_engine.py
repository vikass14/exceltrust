"""Native Excel engine adapter registration."""

from pathlib import Path
import platform
from importlib.util import find_spec

from exceltrust.engines.base import (
    BaseEngine,
    EngineCapabilities,
    EngineResult,
)

from exceltrust.exceptions import (
    EngineUnavailableError,
)


class XlwingsEngine(BaseEngine):

    def capabilities(self) -> EngineCapabilities:

        windows = platform.system() == "Windows"

        installed = (
            find_spec("xlwings") is not None
        )

        return EngineCapabilities(
            name="xlwings",
            available=False,
            extensions=(".xlsx", ".xlsm"),
            supports_recalculation=True,
            supports_cached_values=True,
            preserves_workbook_structure=True,
            supports_tabular_processing=True,
            requires_native_excel=True,
            reason=(
                "Native Excel integration requires "
                "implementation and Windows testing. "
                f"Windows detected: {windows}; "
                f"xlwings installed: {installed}."
            ),
        )

    def convert_values_only(
        self,
        source: str | Path,
        destination: str | Path,
        allow_cached_values: bool = False,
    ) -> EngineResult:

        raise EngineUnavailableError(
            "Native Excel adapter has not been validated."
        )
