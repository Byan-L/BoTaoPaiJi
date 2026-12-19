"""tau_45_turn_v1 的计分、合法性、动作预览与确定性迁移。"""

from collections.abc import Sequence
from dataclasses import replace
from functools import lru_cache

from .model import (
    CARDS,
    HAND_SLOTS,
    RANKS,
    Action,
    GameState,
    MatchSnapshot,
    MovePreview,
    RuleSet,
    RuleViolationError,
    SlotScore,
    TradeOptions,
    ValidationIssue,
    clean_card,
    hand_index,
)
from .validation import board_issues, check_draws, require_valid

_KINDS = ("play", "play_joker", "take_joker", "trade_one", "trade_all")


def score_slot(board: Sequence[str | None], slot_rank: str) -> SlotScore:
    if issues := board_issues(board):
        raise RuleViolationError(*issues)
    rank = clean_card(slot_rank)
    if rank not in RANKS:
        raise RuleViolationError(
            ValidationIssue("INVALID_CARD", "slot_rank", "请选择 A～K 的目标槽")
        )
    index = RANKS.index(rank)
    if board[index] is not None:
        raise RuleViolationError(
            ValidationIssue("ILLEGAL_ACTION", f"board[{rank}]", "目标槽已被占用")
        )

    return slot_points(board, rank)


def slot_points(board: Sequence[str | None], rank: str) -> SlotScore:
    """已验证的空位按占用掩码计分。可取回的 X 仍由完整棋盘判断。"""
    return _points(sum(1 << i for i, c in enumerate(board) if c), RANKS.index(rank))


@lru_cache(maxsize=8192 * 13)
def _points(mask: int, index: int) -> SlotScore:
    before = mask & ((1 << index) - 1)
    after = mask >> (index + 1)
    left = before.bit_length() - 1 if before else None
    right = index + (after & -after).bit_length() if after else None
    if left is None or right is None:
        score = 2
    else:
        score = 7 if index - left == right - index else 4
    return SlotScore(
        score,
        RANKS[left] if left is not None else None,
        RANKS[right] if right is not None else None,
    )


@lru_cache(maxsize=384)
def _listed(actor: str, kind: str, slot: int | None = None, rank: str | None = None) -> Action:
    """只复用规则生成的不可变动作，手牌来源和目标均属于键。"""
    return Action(actor, kind, slot, rank)


@lru_cache(maxsize=2048)
def _priority(
    slot: int | None,
    target: str | None,
    kind: str,
    card: str,
    wins: bool,
    keeps: bool,
    draws: int,
    locked: bool,
) -> tuple[int, ...]:
    return (
        not wins,
        kind != "play",
        not keeps,
        draws,
        _KINDS.index(kind),
        RANKS.index(target) if target else len(RANKS),
        CARDS.index(card) if slot else len(CARDS),
        locked,
        slot or 5,
    )


def clear_move_templates() -> None:
    """求解请求从空表开始。这里不保存局面、证明或评估结果。"""
    _listed.cache_clear()
    _priority.cache_clear()


def _plays(state: GameState, actor: str) -> list[Action]:
    actions: list[Action] = []
    for slot, card in enumerate(state.hands[actor], 1):
        if card == "X":
            actions.extend(
                _listed(actor, "play_joker", slot, rank)
                for rank, occupant in zip(RANKS, state.board, strict=True)
                if occupant is None
            )
        else:
            occupant = state.board[RANKS.index(card)]
            if occupant is None:
                actions.append(_listed(actor, "play", slot, card))
            elif occupant == "X":
                actions.append(_listed(actor, "take_joker", slot, card))
    return actions


def _eligible(state: GameState) -> tuple[int, ...]:
    if not state.trade_capacity:
        return ()
    return tuple(slot for slot in HAND_SLOTS if slot not in state.locked_hand_slots)


def _trade_options(state: GameState, plays: list[Action]) -> TradeOptions:
    actor = state.active_player
    if actor is None:
        issue = ValidationIssue("ILLEGAL_ACTION", "active_player", "已结算，不能再换牌")
        return TradeOptions((), 0, False, (issue,))
    issues = []
    if state.scores[actor] == 0:
        issues.append(ValidationIssue("INSUFFICIENT_SCORE", "trade_one", "单换需要至少 1 分"))
    if state.trades_used_turn == 4:
        issues.append(ValidationIssue("TRADE_LIMIT_REACHED", "trade_one", "本回合已单换 4 次"))
    for slot in state.locked_hand_slots:
        issues.append(
            ValidationIssue(
                "TRADE_LOCKED",
                f"trade_one[{slot}]",
                f"{state.hands[actor][slot - 1]} 本回合已换，仍可出牌",
            )
        )
    eligible = _eligible(state)
    if plays:
        message = "有牌可出，不能全换"
        if all(action.kind == "take_joker" for action in plays):
            message = "仅可取回 X 时暂按不能全换处理，若客户端允许全换请核实规则"
        issues.append(ValidationIssue("ILLEGAL_ACTION", "trade_all", message))
    return TradeOptions(eligible, state.trade_capacity, not plays, tuple(issues))


def get_trade_options(state: GameState, ruleset: RuleSet) -> TradeOptions:
    require_valid(state, ruleset)
    plays = _plays(state, state.active_player) if state.active_player else []
    return _trade_options(state, plays)


def list_legal_actions(state: GameState, ruleset: RuleSet) -> list[Action]:
    """保留重复牌各自的格号。补牌政策不明时仍列出该动作，由预览标注。"""
    require_valid(state, ruleset)
    return legal_actions(state)


def legal_actions(state: GameState) -> list[Action]:
    """供已经校验过的状态使用。顺序同时定义严格等值时的继续策略。"""
    actor = state.active_player
    if actor is None:
        return []
    actions = _plays(state, actor)
    if not actions:
        actions.append(_listed(actor, "trade_all"))
    actions.extend(_listed(actor, "trade_one", i) for i in _eligible(state))
    last = state.board.count(None) == 1
    hand = state.hands[actor]
    wilds = hand.count("X")
    wins = False
    if last:
        other = "opponent" if actor == "me" else "me"
        margin = state.scores[actor] - state.scores[other]
        rank = RANKS[state.board.index(None)]
        wins = margin + slot_points(state.board, rank).score > 0

    def order(action: Action) -> tuple[int, ...]:
        slot = action.hand_slot
        card = hand[slot - 1] if slot else ""
        kind = action.kind
        end = last and kind in ("play", "play_joker")
        keeps = wilds > int(card == "X") and slot is not None
        count = 0 if end or kind == "take_joker" else 4 if not slot else 1
        return _priority(
            slot,
            action.slot_rank,
            kind,
            card,
            end and wins,
            keeps,
            count,
            slot in state.locked_hand_slots,
        )

    return sorted(actions, key=order)


def _check_action(state: GameState, action: Action) -> None:
    if state.is_terminal or action.actor != state.active_player:
        raise RuleViolationError(
            ValidationIssue("ILLEGAL_ACTION", "action.actor", "已结算或当前不是该方行动")
        )
    kind = action.kind
    if kind not in _KINDS:
        raise RuleViolationError(ValidationIssue("ILLEGAL_ACTION", "action.kind", "未知动作"))
    if kind == "trade_all":
        if action.hand_slot is not None:
            raise RuleViolationError(
                ValidationIssue("ILLEGAL_ACTION", "action.hand_slot", "全换不指定单张手牌")
            )
    elif action.hand_slot is None:
        raise RuleViolationError(
            ValidationIssue("MISSING_STATE", "action.hand_slot", "请选择手牌格")
        )
    else:
        hand_index(action.hand_slot)

    plays = _plays(state, action.actor)
    if kind in ("trade_one", "trade_all"):
        if action.slot_rank is not None:
            raise RuleViolationError(
                ValidationIssue("ILLEGAL_ACTION", "action.slot_rank", "换牌不指定棋盘目标")
            )
        options = _trade_options(state, plays)
        if kind == "trade_one" and action.hand_slot in options.eligible_slots:
            return
        if kind == "trade_all" and options.can_trade_all:
            return
        reasons = [
            issue
            for issue in options.issues
            if issue.field_path in (kind, f"{kind}[{action.hand_slot}]")
        ]
        raise RuleViolationError(*reasons)
    elif action not in plays:
        raise RuleViolationError(
            ValidationIssue(
                "ILLEGAL_ACTION", "action.slot_rank", "请核对手牌、动作和目标槽（A～K）"
            )
        )


def _preview(state: GameState, ruleset: RuleSet, action: Action) -> MovePreview:
    require_valid(state, ruleset)
    _check_action(state, action)
    return legal_preview(state, action)


def legal_preview(state: GameState, action: Action) -> MovePreview:
    """调用方已用同一状态列出合法动作。仍须核对余牌是否充足。"""
    other = "opponent" if action.actor == "me" else "me"
    if action.kind == "take_joker":
        return MovePreview(0, 0, other, False)
    if action.kind == "trade_one":
        delta, count, next_player = -1, 1, action.actor
    elif action.kind == "trade_all":
        delta, count, next_player = 0, 4, other
    else:
        assert action.slot_rank is not None
        delta = slot_points(state.board, action.slot_rank).score
        if state.board.count(None) == 1:
            return MovePreview(delta, 0, None, True)
        count, next_player = 1, other

    remaining = state.remaining_count
    limit = sum(state.unseen_by_rank) if remaining is None else remaining
    if limit < count:
        issue = ValidationIssue(
            "DRAW_POLICY_UNKNOWN",
            "drawn_cards",
            f"本步需补 {count} 张，最多剩 {limit} 张，请核对历史与重洗规则",
        )
        return MovePreview(delta, count, next_player, False, (issue,))
    return MovePreview(delta, count, next_player, False)


def preview_action(snapshot: MatchSnapshot, action: Action) -> MovePreview:
    return _preview(snapshot.state, RuleSet(snapshot.ruleset_id), action)


def apply_action(
    state: GameState, ruleset: RuleSet, action: Action, drawn_cards: Sequence[str]
) -> GameState:
    """仅在动作和整批实抽牌都有效时生成新状态。原快照始终保持不变。"""
    preview = _preview(state, ruleset, action)
    if preview.issues:
        raise RuleViolationError(*preview.issues)
    draws = check_draws(state, drawn_cards, preview.draw_count)
    return transition(state, action, preview, draws)


def transition(
    state: GameState, action: Action, preview: MovePreview, draws: tuple[str, ...]
) -> GameState:
    """实录和求解共用的后继。调用方保证动作合法、补牌取自动作前库存。"""
    actor = action.actor
    hand = list(state.hands[actor])
    board = list(state.board)
    discarded = list(state.discarded_by_rank)
    locks: tuple[int, ...] = ()

    if action.kind == "trade_all":
        for card in hand:
            discarded[CARDS.index(card)] += 1
        hand = list(draws)
    else:
        assert action.hand_slot is not None
        index = hand_index(action.hand_slot)
        if action.kind == "trade_one":
            discarded[CARDS.index(hand.pop(index))] += 1
            hand.extend(draws)
            # 来源右侧的牌跟随左移，补到末尾的牌本回合不能再换。
            locks = tuple(i - int(i > index + 1) for i in state.locked_hand_slots) + (4,)
        else:
            assert action.slot_rank is not None
            board[RANKS.index(action.slot_rank)] = hand.pop(index)
            if action.kind == "take_joker":
                hand.append("X")  # 从棋盘取回，不计入实抽。
            else:
                hand.extend(draws)  # 末格无补牌。

    change_turn = preview.next_player is not None and preview.next_player != actor
    return replace(
        state,
        board=tuple(board),
        hands=state.hands.updated(actor, tuple(hand)),
        scores=state.scores.updated(actor, state.scores[actor] + preview.score_delta),
        active_player=preview.next_player,
        locked_hand_slots=locks,
        discarded_by_rank=tuple(discarded),
        turn_no=state.turn_no + int(change_turn),
    )
