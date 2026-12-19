"""收集可定位的输入错误，校验通过后再冻结原始输入。"""

from collections.abc import Mapping, Sequence

from .model import (
    CARDS,
    COPIES,
    HAND_SLOTS,
    PLAYERS,
    RANKS,
    RULESET_ID,
    GameState,
    InitialState,
    PlayerMap,
    RuleSet,
    RuleViolationError,
    ValidationIssue,
    clean_card,
)


def _is_count(value: object) -> bool:
    return type(value) is int and value >= 0


def _is_array(value: object) -> bool:
    return isinstance(value, (list, tuple))


def board_issues(board: Sequence[str | None]) -> list[ValidationIssue]:
    issues = []
    if not _is_array(board) or len(board) != len(RANKS):
        issues.append(ValidationIssue("MISSING_STATE", "board", "棋盘应有 A～K 共 13 格"))
    if _is_array(board):
        for rank, card in zip(RANKS, board, strict=False):
            if card not in (None, rank, "X"):
                issues.append(
                    ValidationIssue(
                        "INVALID_CARD", f"board[{rank}]", f"{rank} 槽只可填 {rank}、X 或留空"
                    )
                )
    return issues


def _turn_issues(state: GameState | InitialState, terminal: bool) -> list[ValidationIssue]:
    issues = []
    if not _is_count(state.turn_no) or state.turn_no < 1:
        issues.append(ValidationIssue("MISSING_STATE", "turn_no", "回合数应为正整数"))
    if terminal and state.active_player is not None:
        issues.append(ValidationIssue("ILLEGAL_ACTION", "active_player", "终局应清空行动方"))
    if not terminal and state.active_player not in PLAYERS:
        issues.append(ValidationIssue("MISSING_STATE", "active_player", "请指定当前行动方"))
    locks = state.locked_hand_slots
    if not _is_array(locks):
        issues.append(ValidationIssue("MISSING_STATE", "locked_hand_slots", "请明确本回合锁定格"))
    else:
        if terminal and locks:
            issues.append(
                ValidationIssue("ILLEGAL_ACTION", "locked_hand_slots", "终局应清空锁定格")
            )
        seen = set[int]()
        for pos, slot in enumerate(locks, 1):
            if type(slot) is not int or slot not in HAND_SLOTS or slot in seen:
                issues.append(
                    ValidationIssue(
                        "TRADE_LOCKED", f"locked_hand_slots[{pos}]", "锁定格应为不重复的 1～4"
                    )
                )
            else:
                seen.add(slot)
    return issues


def _player_issues(state: GameState | InitialState, terminal: bool) -> list[ValidationIssue]:
    issues = []
    lengths = []
    for name, data in (("hands", state.hands), ("scores", state.scores)):
        if isinstance(data, Mapping) and any(key not in PLAYERS for key in data):
            issues.append(ValidationIssue("MISSING_STATE", name, "只允许 me 和 opponent 两方"))
    for player in PLAYERS:
        if not isinstance(state.scores, Mapping) or not _is_count(state.scores.get(player)):
            issues.append(
                ValidationIssue("MISSING_STATE", f"scores.{player}", "请填写非负整数分数")
            )
        hand = state.hands.get(player) if isinstance(state.hands, Mapping) else None
        path = f"hands.{player}"
        if hand is None or not _is_array(hand):
            issues.append(ValidationIssue("MISSING_STATE", path, "请填写该方的有序手牌"))
            continue
        lengths.append(len(hand))
        if not terminal and len(hand) != 4:
            issues.append(ValidationIssue("MISSING_STATE", path, "非终局须有 4 张手牌"))
        for slot, card in enumerate(hand, 1):
            if card not in CARDS:
                code = "MISSING_STATE" if card in (None, "") else "INVALID_CARD"
                issues.append(ValidationIssue(code, f"{path}[{slot}]", "请填入 A～K 或 X"))
    if terminal and sorted(lengths) != [3, 4]:
        issues.append(ValidationIssue("MISSING_STATE", "hands", "终局最后出牌者剩 3 张，对方 4 张"))
    return issues


def _inventory_issues(
    state: GameState | InitialState, drawn_cards: Sequence[str] = ()
) -> list[ValidationIssue]:
    """从已知实体逐项扣除。补牌仍与动作前的所有实体一起核对。"""
    issues = []
    locations: dict[str, list[str]] = {rank: [] for rank in CARDS}
    if _is_array(state.board):
        for rank, card in zip(RANKS, state.board, strict=False):
            if card is not None and card in CARDS:
                locations[card].append(f"board[{rank}]")
    if isinstance(state.hands, Mapping):
        for player in PLAYERS:
            hand = state.hands.get(player, ())
            if _is_array(hand):
                for slot, card in enumerate(hand, 1):
                    if card in CARDS:
                        locations[card].append(f"hands.{player}[{slot}]")
    discards = state.discarded_by_rank
    complete = _is_array(discards) and len(discards) == len(CARDS)
    if not complete:
        issues.append(ValidationIssue("MISSING_STATE", "discarded_by_rank", "请填写 14 项弃牌数"))
    unseen = 0
    for index, rank in enumerate(CARDS):
        paths = locations[rank]
        count = len(paths)
        if _is_array(discards) and index < len(discards):
            amount = discards[index]
            path = f"discarded_by_rank[{rank}]"
            if not _is_count(amount):
                complete = False
                issues.append(ValidationIssue("MISSING_STATE", path, "弃牌数应为非负整数"))
            elif amount:
                count += amount
                paths.append(path)
        unseen += COPIES - count
        for pos, card in enumerate(drawn_cards, 1):
            if card == rank:
                count += 1
                paths.append(f"drawn_cards[{pos}]")
        if count > COPIES:
            complete = False
            issues.append(
                ValidationIssue(
                    "CARD_COUNT_EXCEEDED",
                    paths[-1],
                    f"{rank} 共 {count} 张，超过 {COPIES} 张，请核对 " + "、".join(paths),
                )
            )
    missing = state.unknown_discard_count
    if state.history_mode not in ("full", "partial"):
        issues.append(ValidationIssue("MISSING_STATE", "history_mode", "请选择 full 或 partial"))
    if (
        (missing is not None and not _is_count(missing))
        or (state.history_mode == "full" and missing != 0)
        or (complete and missing is not None and missing > unseen)
    ):
        issues.append(
            ValidationIssue(
                "MISSING_STATE",
                "unknown_discard_count",
                "完整记录漏记数须为 0，部分记录可留空或填写不超过未见牌数的非负整数",
            )
        )
    elif complete and _is_array(state.locked_hand_slots):
        # 每个锁定格都对应本回合的一张弃牌，漏记的牌不能凭空补进已知库存。
        possible_discards = sum(discards) + (unseen if missing is None else missing)
        if possible_discards < len(state.locked_hand_slots):
            issues.append(
                ValidationIssue(
                    "MISSING_STATE",
                    "discarded_by_rank",
                    "弃牌总数少于本回合锁定格数，请核对弃牌，记录有遗漏时请选择 partial",
                )
            )
    return issues


def validate_state(
    state: GameState | InitialState, ruleset: RuleSet
) -> tuple[ValidationIssue, ...]:
    issues = []
    if ruleset.ruleset_id != RULESET_ID:
        issues.append(ValidationIssue("UNSUPPORTED_RULESET", "ruleset_id", "不支持该规则版本"))
    if isinstance(state, GameState):
        for field, values in (("hands", state.hands), ("scores", state.scores)):
            if not isinstance(values, PlayerMap):
                issues.append(
                    ValidationIssue(
                        "MISSING_STATE",
                        field,
                        "已确认的局面须使用不可变双人映射，请从 InitialState 建局",
                    )
                )
    issues.extend(board_issues(state.board))
    terminal = _is_array(state.board) and len(state.board) == len(RANKS) and None not in state.board
    if _is_array(state.board) and not any(state.board):
        issues.append(ValidationIssue("MISSING_STATE", "board", "请填写开场牌或已有牌槽"))
    issues.extend(_turn_issues(state, terminal))
    issues.extend(_player_issues(state, terminal))
    issues.extend(_inventory_issues(state))
    return tuple(issues)


def require_valid(state: GameState | InitialState, ruleset: RuleSet) -> None:
    if issues := validate_state(state, ruleset):
        raise RuleViolationError(*issues)


def build_state(initial: InitialState, ruleset: RuleSet) -> GameState:
    require_valid(initial, ruleset)
    return GameState(
        board=tuple(initial.board),
        hands=PlayerMap(tuple(initial.hands["me"]), tuple(initial.hands["opponent"])),
        scores=PlayerMap(initial.scores["me"], initial.scores["opponent"]),
        active_player=initial.active_player,
        locked_hand_slots=tuple(sorted(initial.locked_hand_slots)),
        discarded_by_rank=tuple(initial.discarded_by_rank),
        history_mode=initial.history_mode,
        unknown_discard_count=initial.unknown_discard_count,
    )


def check_draws(state: GameState, drawn_cards: Sequence[str], expected: int) -> tuple[str, ...]:
    if not _is_array(drawn_cards):
        raise RuleViolationError(
            ValidationIssue("DRAW_COUNT_MISMATCH", "drawn_cards", "请按顺序提供补牌数组")
        )
    if len(drawn_cards) != expected:
        difference = expected - len(drawn_cards)
        detail = f"还需 {difference} 张" if difference > 0 else f"多填 {-difference} 张"
        raise RuleViolationError(
            ValidationIssue(
                "DRAW_COUNT_MISMATCH", "drawn_cards", f"本步须补 {expected} 张，{detail}"
            )
        )
    cards = tuple(clean_card(card) for card in drawn_cards)
    issues = [
        ValidationIssue("INVALID_CARD", f"drawn_cards[{pos}]", "请填入实际补牌 A～K 或 X")
        for pos, card in enumerate(cards, 1)
        if card not in CARDS
    ]
    if cards and any(cards.count(r) > n for r, n in zip(CARDS, state.unseen_by_rank, strict=True)):
        # 仅在超量时收集从棋盘到本次补牌的所有冲突位置。
        issues.extend(_inventory_issues(state, cards))
    if issues:
        raise RuleViolationError(*issues)
    return cards
