"""Stage 5 pure-Python readings statistics & pattern engine (zero LLM, zero invented limits)."""

from __future__ import annotations

import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from app.modules.faults.schemas import CANONICAL_READING_UNITS

MIN_HISTORY_SAMPLES = 3
ROBUST_Z_ELEVATED = 2.0
PCT_CHANGE_ELEVATED = 15.0


@dataclass(frozen=True, slots=True)
class ReadingSignal:
    """Statistical comparison of one reading against the same equipment's history."""

    signal_id: str
    parameter: str
    unit: str
    current_value: float
    sample_count: int
    status: str  # insufficient_history | baseline | elevated | depressed
    baseline_median: float | None = None
    pct_change: float | None = None
    robust_z: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "signal_id": self.signal_id,
            "parameter": self.parameter,
            "unit": self.unit,
            "current_value": self.current_value,
            "sample_count": self.sample_count,
            "status": self.status,
            "baseline_median": self.baseline_median,
            "pct_change": self.pct_change,
            "robust_z": self.robust_z,
        }


@dataclass(frozen=True, slots=True)
class ReadingsAnalysis:
    """Output of Stage 5 Readings Engine passed to Reasoner as [READINGS_SIGNAL]."""

    signals: list[ReadingSignal] = field(default_factory=list)
    co_rising_patterns: list[str] = field(default_factory=list)
    recurring_fault_count: int = 0
    missing_parameters: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "signals": [s.to_dict() for s in self.signals],
            "co_rising_patterns": self.co_rising_patterns,
            "recurring_fault_count": self.recurring_fault_count,
            "missing_parameters": self.missing_parameters,
        }


def analyze_readings(
    *,
    current_parameters: Mapping[str, float | None] | None,
    historical_parameters: Sequence[Mapping[str, float | None]],
    recurring_fault_count: int = 0,
) -> ReadingsAnalysis:
    """Compare submitted readings against the same asset's own org history (median + MAD).

    Strictly NEVER uses invented manufacturer thresholds or generic ISO numeric limits.
    """
    current = current_parameters or {}
    signals: list[ReadingSignal] = []
    missing: list[str] = []
    elevated_params: set[str] = set()

    for idx, (param, unit) in enumerate(CANONICAL_READING_UNITS.items()):
        val = current.get(param)
        if val is None:
            missing.append(param)
            continue

        cur_val = float(val)
        history_vals: list[float] = []
        for h in historical_parameters:
            hv = h.get(param)
            if hv is not None:
                history_vals.append(float(hv))
        sig_id = f"SIG_{idx}"

        if len(history_vals) < MIN_HISTORY_SAMPLES:
            signals.append(
                ReadingSignal(
                    signal_id=sig_id,
                    parameter=param,
                    unit=unit,
                    current_value=cur_val,
                    sample_count=len(history_vals),
                    status="insufficient_history",
                )
            )
            continue

        med = float(statistics.median(history_vals))
        abs_devs = [abs(x - med) for x in history_vals]
        mad = float(statistics.median(abs_devs))
        pct_change = ((cur_val - med) / abs(med) * 100.0) if med != 0.0 else None

        # Modified z-score factor 0.6745 scales MAD to std-dev equivalent.
        robust_z = 0.6745 * (cur_val - med) / mad if mad > 0.0 else None

        status = "baseline"
        if (robust_z is not None and robust_z >= ROBUST_Z_ELEVATED) or (
            pct_change is not None and pct_change >= PCT_CHANGE_ELEVATED
        ):
            status = "elevated"
            elevated_params.add(param)
        elif (robust_z is not None and robust_z <= -ROBUST_Z_ELEVATED) or (
            pct_change is not None and pct_change <= -PCT_CHANGE_ELEVATED
        ):
            status = "depressed"

        signals.append(
            ReadingSignal(
                signal_id=sig_id,
                parameter=param,
                unit=unit,
                current_value=round(cur_val, 3),
                sample_count=len(history_vals),
                status=status,
                baseline_median=round(med, 3),
                pct_change=round(pct_change, 2) if pct_change is not None else None,
                robust_z=round(robust_z, 2) if robust_z is not None else None,
            )
        )

    co_rising: list[str] = []
    if {"temperature_c", "vibration_mm_s", "current_a"} <= elevated_params:
        co_rising.append(
            "temperature_c, vibration_mm_s, and current_a are elevated together "
            "relative to equipment history"
        )
    elif {"temperature_c", "vibration_mm_s"} <= elevated_params:
        co_rising.append(
            "temperature_c and vibration_mm_s are co-rising relative to equipment history"
        )
    elif {"temperature_c", "current_a"} <= elevated_params:
        co_rising.append("temperature_c and current_a are co-rising relative to equipment history")
    elif {"pressure_bar", "temperature_c"} <= elevated_params:
        co_rising.append(
            "pressure_bar and temperature_c are co-rising relative to equipment history"
        )

    return ReadingsAnalysis(
        signals=signals,
        co_rising_patterns=co_rising,
        recurring_fault_count=recurring_fault_count,
        missing_parameters=missing,
    )
