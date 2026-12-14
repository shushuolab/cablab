import type { DebateScoreEvent, DebateSide } from "@/services/debate";

export const BALL_RADIUS = 3.25;
export const BALL_DIAMETER = BALL_RADIUS * 2;
export const FLIGHT_MS = 650;
export const SETTLE_MS = 800;
const LAYER_HEIGHT = BALL_RADIUS * Math.sqrt(3);
const FLOOR_Y = 37.9;

// 半径为横向单位；先成三角，再向两侧扩展。任何上层球的两个支点都已存在。
const HEAP = [
  [0, 0],
  [-2, 0],
  [-1, 1],
  [2, 0],
  [1, 1],
  [0, 2],
  [-4, 0],
  [-3, 1],
  [-2, 2],
  [-1, 3],
  [4, 0],
  [3, 1],
  [2, 2],
  [1, 3],
] as const;

export function ballSlot(index: number) {
  if (!Number.isInteger(index) || index < 0 || index >= HEAP.length)
    throw new RangeError("得分球槽位超出范围");
  const [column, row] = HEAP[index]!;
  return { x: column * BALL_RADIUS, y: FLOOR_Y - BALL_RADIUS - row * LAYER_HEIGHT, row };
}

export function ballSupports(index: number): number[] {
  const slot = ballSlot(index);
  if (slot.row === 0) return [];
  return Array.from({ length: index }, (_, i) => i)
    .filter((i) => {
      const other = ballSlot(i);
      return (
        other.row === slot.row - 1 &&
        Math.abs(Math.hypot(other.x - slot.x, other.y - slot.y) - BALL_DIAMETER) < 1e-7
      );
    })
    .sort((a, b) => ballSlot(a).x - ballSlot(b).x);
}

type Point = { x: number; y: number };
export interface LandingPlan {
  slot: ReturnType<typeof ballSlot>;
  contact: Point;
  support: Point | null;
  velocityX: number;
  startAngle: number;
  endAngle: number;
}

const smooth = (t: number) => {
  const p = Math.max(0, Math.min(1, t));
  return p * p * (3 - 2 * p);
};

/** 首次接触后轻弹，沿支撑球表面滚入两球之间；末段留出静止时间。 */
export function landingPosition(plan: LandingPlan, progress: number): Point {
  const p = Math.max(0, Math.min(1, progress));
  if (p >= 0.88) return plan.slot;
  if (!plan.support) {
    const q = Math.min(1, p / 0.88);
    const roll = 1 - (1 - q) ** 2;
    return {
      x: plan.contact.x + (plan.slot.x - plan.contact.x) * roll,
      y: plan.slot.y - (p < 0.28 ? 2.8 * (p / 0.28) * (1 - p / 0.28) : 0),
    };
  }
  const roll = smooth((p - 0.22) / 0.66);
  const angle = plan.startAngle + (plan.endAngle - plan.startAngle) * roll;
  const radius = BALL_DIAMETER + (p < 0.22 ? 2.6 * (p / 0.22) * (1 - p / 0.22) : 0);
  return {
    x: plan.support.x + Math.cos(angle) * radius,
    y: plan.support.y + Math.sin(angle) * radius,
  };
}

/** 选择未被已有球挡住的接触侧，避免从球堆内侧穿入新的缝隙。 */
export function landingPlan(index: number, left: boolean): LandingPlan {
  const slot = ballSlot(index);
  if (slot.row === 0)
    return {
      slot,
      contact: { x: slot.x + Math.sign(slot.x) * 2.2, y: slot.y },
      support: null,
      startAngle: 0,
      endAngle: 0,
      velocityX: (-Math.sign(slot.x) * 2.2 * 2 * FLIGHT_MS) / (0.88 * SETTLE_MS),
    };
  const supports = ballSupports(index);
  if (supports.length !== 2) throw new Error("上层得分球缺少两个支点");
  const candidates = supports.map((supportIndex, side) => {
    const support = ballSlot(supportIndex);
    const startAngle = ((side === 0 ? -86 : -94) * Math.PI) / 180;
    const endAngle = ((side === 0 ? -60 : -120) * Math.PI) / 180;
    return {
      slot,
      support,
      startAngle,
      endAngle,
      velocityX: 0,
      contact: {
        x: support.x + Math.cos(startAngle) * BALL_DIAMETER,
        y: support.y + Math.sin(startAngle) * BALL_DIAMETER,
      },
    };
  });
  if (left) candidates.reverse();
  const clear = candidates.find((plan) =>
    Array.from({ length: 101 }, (_, frame) => landingPosition(plan, frame / 100)).every((point) =>
      Array.from({ length: index }, (_, i) => ballSlot(i)).every(
        (other) => Math.hypot(point.x - other.x, point.y - other.y) >= BALL_DIAMETER - 1e-7,
      ),
    ),
  );
  if (!clear) throw new Error("得分球滚动路径被已有球阻挡");
  return clear;
}

export function eventScores(events: readonly DebateScoreEvent[]) {
  const result = { pro: 0, con: 0 };
  for (const event of events) if (event.side) result[event.side] += event.points;
  return result;
}

export function relativeBalance(events: readonly DebateScoreEvent[], side: DebateSide) {
  const scores = eventScores(events);
  return Math.max(-100, Math.min(100, (scores[side] - scores[side === "pro" ? "con" : "pro"]) * 4));
}

export function scaleAngle(balance: number) {
  return Math.max(-30, Math.min(30, -balance * 0.3));
}

/** 托盘反向补偿保持水平，所以局部槽位只需加上旋转后悬挂点的位置。 */
export function slotOnScale(slot: { x: number; y: number }, left: boolean, angle: number) {
  const radians = (angle * Math.PI) / 180;
  const x = (left ? 26 : 134) - 80;
  return {
    x: 80 + x * Math.cos(radians) - Math.sin(radians) + slot.x,
    y: 32 + x * Math.sin(radians) + Math.cos(radians) + slot.y,
  };
}

/** 先落到首次接触点；盘底球保留向内的切向速度，衔接接触后的滚动。 */
export function flightPoint(target: { x: number; y: number }, progress: number, velocityX = 0) {
  const t = Math.max(0, Math.min(1, progress)),
    u = 1 - t;
  return {
    x: u * u * 80 + 2 * u * t * target.x + t * t * target.x - velocityX * t * t * u,
    y: u * u * -8 + 2 * u * t * -18 + t * t * target.y,
  };
}
