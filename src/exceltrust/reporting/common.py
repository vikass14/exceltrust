"""Shared reporting utilities."""

import json
import math
import re

from datetime import date, datetime
from pathlib import Path

import numpy as np
import pandas as pd

from exceltrust.exceptions import ReportingError


def safe_report_name(name: str) -> str:

    if not re.fullmatch(
        r"[A-Za-z0-9_-]+", name
    ):
        raise ReportingError(
            "Invalid report name."
        )

    return name


def normalise_value(value):

    if value is None or value is pd.NA:
        return None

    if isinstance(value, dict):
        return {
            str(key): normalise_value(item)
            for key, item in value.items()
        }

    if isinstance(value, (list, tuple)):
        return [
            normalise_value(item)
            for item in value
        ]

    if isinstance(value, np.generic):
        return normalise_value(value.item())

    if isinstance(value, float):

        if math.isnan(value):
            return None

        if not math.isfinite(value):
            raise ReportingError(
                "Infinite report value."
            )

    if isinstance(value, (datetime, date)):
        return value.isoformat()

    if isinstance(value, Path):
        return str(value)

    if isinstance(value, (str, int, float, bool)):
        return value

    if pd.isna(value):
        return None

    raise ReportingError(
        f"Unsupported report value: {type(value).__name__}"
    )


def spreadsheet_safe_value(value):

    value = normalise_value(value)

    if isinstance(value, (dict, list)):

        value = json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
        )

    if isinstance(value, str):

        if (
            value.lstrip().startswith(
                ("=", "+", "-", "@")
            )
            or value.startswith(("\t", "\r", "\n"))
        ):

            return "'" + value

    return value


def spreadsheet_safe_frame(
    data: pd.DataFrame,
) -> pd.DataFrame:

    if not data.columns.is_unique:

        raise ReportingError(
            "Duplicate report columns."
        )

    output = data.copy(deep=True)

    output.columns = [
        spreadsheet_safe_value(str(column))
        for column in output.columns
    ]

    if not output.columns.is_unique:

        raise ReportingError(
            "Report column collision after sanitisation."
        )

    for column in output.columns:

        output[column] = (
            output[column]
            .astype(object)
            .map(spreadsheet_safe_value)
        )

    return output


def dataframe_records(data: pd.DataFrame) -> list:

    if not data.columns.is_unique:
        raise ReportingError(
            "Duplicate report columns."
        )

    return normalise_value(
        data.to_dict(orient="records")
    )
