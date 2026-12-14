"""确定性的天平和赛点规则；不访问数据库或 AI。"""

VICTORY_THRESHOLD = 60
ASSIST_LIMIT = 2
BUSY_PHASES = frozenset(
    {"designing", "researching", "polishing", "opponent", "judging", "verifying", "assisting", "recap"}
)


def opposite(side: str) -> str:
    return "con" if side == "pro" else "pro"


def score_award(side: str, impact: int) -> tuple[str | None, int]:
    """负分作为对方的优势球；零分消耗发言机会，但不产生得分球。"""
    if side not in {"pro", "con"} or impact not in range(-3, 4):
        raise ValueError("无效评分")
    return (side if impact > 0 else opposite(side) if impact < 0 else None), abs(impact)


def score_totals(events: list[dict]) -> dict[str, int]:
    totals = {"pro": 0, "con": 0}
    for event in events:
        if event["side"] in totals:
            totals[event["side"]] += event["points"]
    return totals


def score_turn(balance: int, side: str, impact: int, match_point: str | None) -> tuple[int, str | None, str | None]:
    """在赛点只给落后方一次回应；阈值失守恢复交锋，不自动重开另一个赛点。"""
    if side not in {"pro", "con"} or impact not in range(-3, 4):
        raise ValueError("无效评分")
    updated = max(-100, min(100, balance + impact * 4 * (1 if side == "pro" else -1)))
    if match_point and side != match_point:
        remains = updated >= VICTORY_THRESHOLD if match_point == "pro" else updated <= -VICTORY_THRESHOLD
        return updated, None, match_point if remains else None
    candidate = "pro" if updated >= VICTORY_THRESHOLD else "con" if updated <= -VICTORY_THRESHOLD else None
    # 发言削弱自己而触发对方赛点时，本人仍应得到一次回应机会。
    return updated, match_point or candidate, None
