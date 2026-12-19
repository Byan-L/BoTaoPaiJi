"""无界面纯规则接口。"""

from .model import (
    CARDS,
    RANKS,
    RULES,
    RULESET_ID,
    Action,
    GameState,
    InitialState,
    MatchSnapshot,
    MovePreview,
    PlayerMap,
    RuleSet,
    RuleViolationError,
    SlotScore,
    TradeOptions,
    ValidationIssue,
)
from .rules import apply_action, get_trade_options, list_legal_actions, preview_action, score_slot
from .validation import build_state, validate_state

__all__ = [
    "CARDS",
    "RANKS",
    "RULES",
    "RULESET_ID",
    "Action",
    "GameState",
    "InitialState",
    "MatchSnapshot",
    "MovePreview",
    "PlayerMap",
    "RuleSet",
    "RuleViolationError",
    "SlotScore",
    "TradeOptions",
    "ValidationIssue",
    "apply_action",
    "build_state",
    "get_trade_options",
    "list_legal_actions",
    "preview_action",
    "score_slot",
    "validate_state",
]
