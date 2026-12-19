"""最后三个空位的保守收尾证明。只用已经持有的牌构造保证策略。"""

from ..domain import RANKS, Action, GameState, MovePreview
from ..domain.rules import slot_points
from .bounds import OUTCOMES, Value

type Board = tuple[str | None, ...]
type Hand = tuple[str, ...]


def filled(board: Board, rank: str, card: str) -> Board:
    i = RANKS.index(rank)
    return board[:i] + (card,) + board[i + 1 :]


class Closing:
    """一方只打已知牌，另一方允许任意取回、落牌或全换。

    对方第一回合按公开手牌扣除不得不花的单换分。后续放宽手牌限制，
    假定单换免费，每回合仍按最大可能耗牌预留库存。
    证明方的新牌一概不用。这样的下界仍严格获胜才构成证据。遇到可能
    缺牌的分支立即放弃该证明。备忘只在请求内有效。
    """

    def __init__(self) -> None:
        self.memo: dict[tuple[Board, Hand, int, bool, int], int | None] = {}

    def floor(self, board: Board, hand: Hand, stock: int, turn: bool, swaps: int = 4) -> int | None:
        key = board, hand, stock, turn, swaps
        if key not in self.memo:
            self.memo[key] = self._floor(*key)
        return self.memo[key]

    def _floor(self, board: Board, hand: Hand, stock: int, turn: bool, swaps: int) -> int | None:
        holes = [r for r, c in zip(RANKS, board, strict=True) if c is None]
        if not holes:
            return 0
        if not hand or stock < 0:
            return None
        if len(holes) == 1 and turn and (holes[0] in hand or "X" in hand):
            return slot_points(board, holes[0]).score
        if turn:
            # 每次行动都填一个空位或减少一个可取的 X，无循环。
            bounds = []
            for card in dict.fromkeys(hand):
                i = hand.index(card)
                rest = hand[:i] + hand[i + 1 :]
                if card != "X" and board[RANKS.index(card)] == "X":
                    nxt = self.floor(filled(board, card, card), rest + ("X",), stock, False)
                    if nxt is not None:
                        bounds.append(nxt)
                if len(holes) == 1 or stock < 1:
                    continue
                for rank in holes:
                    if card not in (rank, "X"):
                        continue
                    nxt = self.floor(filled(board, rank, card), rest, stock - 1, False)
                    if nxt is not None:
                        bounds.append(nxt + slot_points(board, rank).score)
            return max(bounds, default=None)
        # 对方可以把回合交回来，最多再扣 4 次单换和一次全换的库存。
        if stock < swaps + 4:
            return None
        answer = self.floor(board, hand, stock - swaps - 4, True)
        if answer is None:
            return None
        for rank, c in zip(RANKS, board, strict=True):
            if c == "X" and rank in hand:
                # 取走证明方将依赖的 X，不能把这种交棒当成普通跳过。
                passed = self.floor(filled(board, rank, rank), hand, stock - swaps, True)
                if passed is None:
                    return None
                answer = min(answer, passed)
            if c is not None:
                continue
            score = slot_points(board, rank).score
            if len(holes) == 1:
                answer = min(answer, -score)
            else:
                # 对方放普通牌比放 X 给证明方的选择更少，得分相同。
                rest_score = self.floor(filled(board, rank, rank), hand, stock - swaps - 1, True)
                if rest_score is None:
                    return None
                answer = min(answer, rest_score - score)
        return answer

    def reply_floor(
        self,
        board: Board,
        hand: Hand,
        stock: int,
        swaps: int,
        reply: Hand,
        locked: Hand,
        pool: tuple[int, ...],
        new_card: bool,
    ) -> int | None:
        """证明方还没轮到走。枚举对手这回合能怎样交棒或收尾。

        对手单换若干次后必然落牌、取 X 或全换。已在手中的牌可以直接用，
        刚单换的未知新牌允许是原库存中任意一张。其它未持有牌至少还要扣
        一分。每条路均按最少扣分、最大耗牌估计，忽略两者间的约束只会让
        对手更强。下一回合重新放宽，不再依赖原库存或原手牌。
        """
        if stock < swaps:
            return None

        def playable(card: str) -> bool:
            return card == "X" or board[RANKS.index(card)] in (None, "X")

        bounds = []
        # 能落或能取的牌必须在全换前全部换掉。已锁定的一张也不能换。
        must = sum(playable(c) for c in reply)
        if must <= swaps and not any(playable(c) for c in locked):
            if stock < swaps + 4:
                return None
            passed = self.floor(board, hand, stock - swaps - 4, True)
            if passed is None:
                return None
            bounds.append(must + passed)
        last = board.count(None) == 1
        for i, occupant in enumerate(board):
            if occupant not in (None, "X"):
                continue
            rank = RANKS[i]
            held = rank in reply or (occupant is None and "X" in reply)
            if not held and not (
                (new_card or swaps) and (pool[i] or (occupant is None and pool[-1]))
            ):
                continue
            spent = int(not held and not new_card)
            score = 0 if occupant else slot_points(board, rank).score
            if not occupant and last:
                bounds.append(spent - score)
                continue
            remaining = stock - swaps - int(not occupant)
            after = self.floor(filled(board, rank, rank), hand, remaining, True)
            if after is None:
                return None
            bounds.append(spent - score + after)
        return min(bounds, default=None)

    def after(self, s: GameState, a: Action, move: MovePreview) -> Value | None:
        if move.issues or move.is_terminal or s.history_mode != "full" or s.board.count(None) > 3:
            return None
        remaining = s.remaining_count
        assert remaining is not None
        stock = remaining - move.draw_count
        actor = a.actor
        other = "opponent" if actor == "me" else "me"
        board = s.board
        hand = s.hands[actor]
        if a.hand_slot:
            i = a.hand_slot - 1
            if a.slot_rank:
                board = filled(board, a.slot_rank, hand[i])
            hand = hand[:i] + hand[i + 1 :]
            if a.kind == "take_joker":
                hand += ("X",)
        else:
            hand = ()
        delta = s.scores[actor] + move.score_delta - s.scores[other]
        for side, cards, margin in ((other, s.hands[other], -delta), (actor, hand, delta)):
            turn = move.next_player == side
            cap = s.trade_capacity - 1 if a.kind == "trade_one" else min(4, s.scores[other])
            if margin + board.count(None) * 7 <= 0:
                continue
            proven = self.floor(board, cards, stock, turn, cap)
            if not turn and (proven is None or margin + proven <= 0):
                single = a.kind == "trade_one"
                locks = tuple(s.hands[actor][i - 1] for i in s.locked_hand_slots) if single else ()
                proven = self.reply_floor(
                    board,
                    cards,
                    stock,
                    cap,
                    hand if single else s.hands[other],
                    locks,
                    s.unseen_by_rank,
                    single,
                )
            if proven is not None and margin + proven > 0:
                return OUTCOMES["win" if side == "me" else "loss"]
        return None
