"""确定性的正交连线；仅操作矩形和折点，不调用模型。"""

import heapq
import math
from itertools import pairwise

Rect = tuple[float, float, float, float]
Point = tuple[float, float]
ROUTING_VERSION = 4
LINE_CLEARANCE = 16.0


def connector_ports(rects: dict[str, Rect], edges: list[dict]) -> dict[str, tuple[list[Point], list[Point]]]:
    """同一节点的不同连线使用不同端口，避免共用线段形成虚假的双向关系。"""
    incidents: dict[str, list[tuple[int, str, int]]] = {}
    result = {edge["object_id"]: ([], []) for edge in edges}
    for index, edge in enumerate(edges):
        incidents.setdefault(edge["source_id"], []).append((index, edge["target_id"], 0))
        incidents.setdefault(edge["target_id"], []).append((index, edge["source_id"], 1))
    for key, links in incidents.items():
        left, top, right, bottom = rects[key]
        for side in range(4):  # 右、下、左、上，保持稳定端口顺序。
            ordered = sorted(
                links,
                key=lambda item: (
                    (rects[item[1]][1] + rects[item[1]][3])
                    if side in {0, 2}
                    else (rects[item[1]][0] + rects[item[1]][2]),
                    item[0],
                    item[2],
                ),
            )
            for rank, (index, _, endpoint) in enumerate(ordered, 1):
                x = left + (right - left) * rank / (len(links) + 1)
                y = top + (bottom - top) * rank / (len(links) + 1)
                port = [(right + 8, y), (x, bottom + 8), (left - 8, y), (x, top - 8)][side]
                result[edges[index]["object_id"]][endpoint].append(port)
    return result


def crosses(a: Point, b: Point, rect: Rect) -> bool:
    left, top, right, bottom = rect
    if a[0] == b[0]:
        return left < a[0] < right and max(min(a[1], b[1]), top) < min(max(a[1], b[1]), bottom)
    if a[1] == b[1]:
        return top < a[1] < bottom and max(min(a[0], b[0]), left) < min(max(a[0], b[0]), right)
    raise ValueError("连线路径必须正交")


def route_connector(
    source: Rect,
    target: Rect,
    obstacles: list[Rect],
    *,
    source_ports: list[Point] | None = None,
    target_ports: list[Point] | None = None,
    existing_routes: list[list[Point]] | None = None,
) -> list[Point]:
    """在障碍矩形边界构成的可见网格中，寻找长度与转弯代价最小的路径。"""

    def ports(rect: Rect) -> list[Point]:
        left, top, right, bottom = rect
        return [
            (right, (top + bottom) / 2),
            ((left + right) / 2, bottom),
            (left, (top + bottom) / 2),
            ((left + right) / 2, top),
        ]

    source = (source[0] - 8, source[1] - 8, source[2] + 8, source[3] + 8)
    target = (target[0] - 8, target[1] - 8, target[2] + 8, target[3] + 8)
    blocked = [
        source,
        target,
        *[(left - 12, top - 12, right + 12, bottom + 12) for left, top, right, bottom in obstacles],
    ]
    # 给整条已画连线留出走廊，包含箭头头部；不同关系不能共线或贴线变成假双向箭头。
    blocked.extend(
        (
            min(a[0], b[0]) - LINE_CLEARANCE,
            min(a[1], b[1]) - LINE_CLEARANCE,
            max(a[0], b[0]) + LINE_CLEARANCE,
            max(a[1], b[1]) + LINE_CLEARANCE,
        )
        for path in existing_routes or []
        for a, b in pairwise(path)
    )

    def outward(rect: Rect, point: Point) -> int:
        if point[0] == rect[2]:
            return 1
        if point[1] == rect[3]:
            return 3
        if point[0] == rect[0]:
            return 0
        if point[1] == rect[1]:
            return 2
        raise ValueError("连线端口必须位于节点外侧边界")

    starts = source_ports or ports(source)
    departures = {point: outward(source, point) for point in starts}
    ends = {point: outward(target, point) ^ 1 for point in (target_ports or ports(target))}
    xs = sorted(
        {
            24.0,
            1256.0,
            *[p[0] for p in starts],
            *[p[0] for p in ends],
            *[x for rect in blocked for x in (rect[0], rect[2]) if 24 <= x <= 1256],
        }
    )
    ys = sorted(
        {
            24.0,
            696.0,
            *[p[1] for p in starts],
            *[p[1] for p in ends],
            *[y for rect in blocked for y in (rect[1], rect[3]) if 24 <= y <= 696],
        }
    )
    valid = {
        (i, j)
        for i, x in enumerate(xs)
        for j, y in enumerate(ys)
        if 24 <= x <= 1256
        and 24 <= y <= 696
        and not any(left < x < right and top < y < bottom for left, top, right, bottom in blocked)
    }
    queue, distance, previous = [], {}, {}
    for port in starts:
        node = (xs.index(port[0]), ys.index(port[1]))
        if node in valid:
            state = (*node, -1)
            distance[state] = 0.0
            heapq.heappush(queue, (0.0, state))
    final = None
    while queue:
        cost, state = heapq.heappop(queue)
        if cost != distance[state]:
            continue
        i, j, direction = state
        a = (xs[i], ys[j])
        if a in ends and direction == ends[a]:
            final = state
            break
        for ni, nj, movement in [(i - 1, j, 0), (i + 1, j, 1), (i, j - 1, 2), (i, j + 1, 3)]:
            if direction == -1 and movement != departures[a]:
                continue
            if direction != -1 and movement == (direction ^ 1):
                continue
            if (ni, nj) not in valid:
                continue
            b = (xs[ni], ys[nj])
            if b in ends and movement != ends[b]:
                continue
            if any(crosses(a, b, rect) for rect in blocked):
                continue
            new_cost = cost + math.dist(a, b) + (32 if direction != -1 and direction // 2 != movement // 2 else 0)
            child = (ni, nj, movement)
            if new_cost < distance.get(child, math.inf):
                distance[child], previous[child] = new_cost, state
                heapq.heappush(queue, (new_cost, child))
    if final is None:
        raise ValueError("连接路径被其他对象阻挡，请换布局或拆幕")
    path = []
    while final is not None:
        path.append((xs[final[0]], ys[final[1]]))
        final = previous.get(final)
    path.reverse()
    result: list[Point] = []
    for point in path:
        if len(result) >= 2 and (
            result[-2][0] == result[-1][0] == point[0] or result[-2][1] == result[-1][1] == point[1]
        ):
            result[-1] = point
        else:
            result.append(point)
    if len(result) < 2 or len(result) > 40:
        raise ValueError("连接路径退化或过于复杂，请调整结构")
    return result
