"""手工录入记号与校验提示。"""

import re

from ..domain import RANKS, RuleViolationError, ValidationIssue

PLAYER = {"me": "我方", "opponent": "对方"}
FIELD = {
    "opening_card": "开场牌",
    "hands.me": "我方手牌",
    "hands.opponent": "对方手牌",
    "hands": "双方手牌",
    "scores.me": "我方分数",
    "scores.opponent": "对方分数",
    "board": "棋盘",
    "drawn_cards": "补牌",
    "discarded_by_rank": "已知弃牌",
    "unknown_discard_count": "漏记数量",
    "locked_hand_slots": "已换标记",
    "active_player": "行动方",
    "action.hand_slot": "手牌",
    "action.slot_rank": "目标槽",
    "history_mode": "弃牌记录",
}


def split_cards(text: str) -> tuple[str, ...]:
    return tuple(re.findall(r"[^\s,，]+", text.upper()))


def parse_board(text: str) -> tuple[str | None, ...]:
    board: dict[str, str] = {}
    for index, token in enumerate(split_cards(text), 1):
        rank = token.removeprefix("X@")
        if rank not in RANKS or rank in board:
            detail = "牌槽重复" if rank in board else "请用普通点数或 X@点数"
            raise RuleViolationError(
                ValidationIssue("INVALID_CARD", f"board[{index}]", f"{token} 无效，{detail}")
            )
        board[rank] = "X" if token.startswith("X@") else rank
    return tuple(board.get(rank) for rank in RANKS)


def location(index: int) -> str:
    """读屏用相对位置区分相邻同点数牌，视觉上只标出对应牌面。"""
    return ("左侧", "中间靠左", "中间靠右", "右侧")[index]


def conflict(issue: ValidationIssue) -> str:
    rank = issue.message.partition(" ")[0]
    if issue.code == "CARD_COUNT_EXCEEDED" or (
        rank in RANKS + ("X",) and "超过 4 张" in issue.message
    ):
        return rank
    return ""


def describe(issue: ValidationIssue) -> str:
    field, _, index = issue.field_path.partition("[")
    prefix = f"第 {issue.event_index} 步 · " if issue.event_index is not None else ""
    if issue.code == "REPLAY_CONFLICT" and issue.message.startswith("存档 "):
        return prefix + "存档内容有误，请检查文件是否完整或选择其他记录"
    if issue.code == "UNSUPPORTED_RULESET":
        return prefix + "存档规则版本不兼容，请选择本版对局"
    if issue.code == "UNSUPPORTED_SCHEMA":
        return prefix + "存档格式不兼容，仅支持 1.1"
    if issue.code == "DRAW_POLICY_UNKNOWN":
        return prefix + "余牌不足，请核对记录"
    if rank := conflict(issue):
        return prefix + f"{rank} 已有 4 张，请核对高亮的牌与已知弃牌"
    name = FIELD.get(field, "")
    if name and field in ("board", "discarded_by_rank") and index.rstrip("]") in RANKS + ("X",):
        name += " " + index.rstrip("]")
    text = issue.message.replace("请选择 partial", "请选择「有遗漏」")
    text = text.replace("锁定格数", "已换张数").replace("手牌格", "手牌")
    if field == "locked_hand_slots" and "1～4" in text:
        text = "请重新核对本回合已换的手牌"
    for key, title in FIELD.items():
        text = text.replace(key, title)
    text = re.sub(r"\[[^\]]*\]", "", text)
    return prefix + (name + " · " if name else "") + text
