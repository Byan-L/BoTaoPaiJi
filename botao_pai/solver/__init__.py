"""无需 Qt 的精确与限时求解入口。"""

from .bounds import UNKNOWN, Value, verify_recommendation
from .draws import Draw, enumerate_draws
from .model import (
    AnalysisProgress,
    AnalysisRequest,
    AnalysisResult,
    Candidate,
    DecisionOptions,
    HybridOptions,
    SearchOptions,
    delivery_options,
    i4_options,
)
from .search import solve

__all__ = [
    "UNKNOWN",
    "AnalysisProgress",
    "AnalysisRequest",
    "AnalysisResult",
    "Candidate",
    "DecisionOptions",
    "Draw",
    "HybridOptions",
    "SearchOptions",
    "Value",
    "delivery_options",
    "i4_options",
    "enumerate_draws",
    "solve",
    "verify_recommendation",
]
