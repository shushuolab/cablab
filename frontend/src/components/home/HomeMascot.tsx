/**
 * 首页虚拟形象 — 使用本机设置中选择的角色。
 *
 * 点按 = 创建新目标（原悬浮加号的语义）；按住拖动 = 用户自行摆放,
 * 松手弹簧吸附到最近侧边并持久化位置（放置权交给用户, 悬浮物才不突兀）。
 * 形象本体抽取为 MascotArt(与空目标创建卡共用, 渐变 ID 已 useId 去重);
 * 三种形象共用交互外壳，各自的造型和动作由 MascotArt 提供。
 * 头顶消息气泡提示「点我创建新的目标」: 每次进入首页都显示,
 * 点击气泡炸开后仅在本次首页停留期间隐藏，不点则常驻。
 */

import { useEffect, useLayoutEffect, useRef, useState } from "react";
import type { CSSProperties, FC, PointerEvent as ReactPointerEvent } from "react";

import MascotArt from "./MascotArt";

const POS_KEY = "home_mascot_pos";
/** 移动超过该距离判定为拖拽而非点按 */
const DRAG_THRESHOLD = 8;
/** 吸附后距侧边的间距 */
const EDGE_MARGIN = 12;
const SIZE = 64;
/** 炸开动画时长(ms) — 与 CSS bubbleSpark 对齐, 兼作 reduced-motion 下的兜底隐藏 */
const POP_MS = 380;

/** 星屑落点: 控制在气泡半宽/半高内, 保证"原地炸开"不出框 */
const BUBBLE_SPARKS = [
  { dx: -46, dy: -8, color: "#6366f1" },
  { dx: -26, dy: 10, color: "#8b5cf6" },
  { dx: -8, dy: -12, color: "#ec4899" },
  { dx: 12, dy: 11, color: "#6366f1" },
  { dx: 30, dy: -9, color: "#8b5cf6" },
  { dx: 48, dy: 6, color: "#ec4899" },
] as const;

interface StoredPos {
  side: "left" | "right";
  /** 距视口顶边距离 — 顶边不随导航栏显隐变化; 旧版存档是 bottom, 读取时换算 */
  top: number;
}

interface Box {
  left: number;
  top: number;
}

function parsePos(raw: string | null): StoredPos | null {
  try {
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<StoredPos> & { bottom?: number };
    if (parsed.side !== "left" && parsed.side !== "right") return null;
    if (typeof parsed.top === "number") {
      return { side: parsed.side, top: parsed.top };
    }
    // 旧版存档: bottom(距底边) → 按当前视口换算成 top
    if (typeof parsed.bottom === "number") {
      return { side: parsed.side, top: window.innerHeight - parsed.bottom - SIZE };
    }
  } catch {
    // 损坏值视同未设置
  }
  return null;
}

/** localStorage 快路径: WebView 里它异步落盘, 强杀进程可能丢最近写入 */
function loadPos(): StoredPos | null {
  return parsePos(localStorage.getItem(POS_KEY));
}

/** 落盘: 存 top(距顶边) — 顶边不随导航栏显隐变化, 基准稳定 */
function persistPos(pos: StoredPos): void {
  localStorage.setItem(POS_KEY, JSON.stringify(pos));
}

function clampTop(value: number): number {
  const min = 48;
  const max = Math.max(min + 10, window.innerHeight - SIZE - 72);
  return Math.min(Math.max(value, min), max);
}

/** 默认落位: 界面中部偏右 — 目标卡片上边框上方留一点空白 */
function defaultTop(): number {
  const gap = 10;
  const card = document.querySelector(".home-carousel-card");
  // 卡片未就位时退到屏幕垂直居中
  const cardTop = card ? card.getBoundingClientRect().top : window.innerHeight / 2 + SIZE / 2;
  return clampTop(cardTop - gap - SIZE);
}

function boxFromStored(stored: StoredPos | null): Box {
  const top = stored ? clampTop(stored.top) : defaultTop();
  const left = stored?.side === "left" ? EDGE_MARGIN : window.innerWidth - EDGE_MARGIN - SIZE;
  return { left, top };
}

interface HomeMascotProps {
  onCreate: () => void;
}

const HomeMascot: FC<HomeMascotProps> = ({ onCreate }) => {
  const [box, setBox] = useState<Box>(() => boxFromStored(loadPos()));
  const [dragging, setDragging] = useState(false);
  const [settling, setSettling] = useState(false);
  const [bubbleGone, setBubbleGone] = useState(false);
  const [bubblePopping, setBubblePopping] = useState(false);
  const pointerStart = useRef<{ x: number; y: number; left: number; top: number } | null>(null);
  const movedRef = useRef(false);
  const settleTimer = useRef<number | null>(null);
  const popTimer = useRef<number | null>(null);
  // pointermove 的 setBox 在连续事件批处理下可能晚于 pointerup 提交:
  // 松手落盘必须读 ref 里的最新值, 不能读渲染闭包里的 box(会是拖拽起点的旧值)
  const boxRef = useRef<Box>(box);

  const applyBox = (next: Box) => {
    boxRef.current = next;
    setBox(next);
  };

  // 首帧渲染期 DOM 尚未提交, 量不到目标卡片: 未存过位置的用户
  // 在提交后、绘制前的 layout effect 里校准默认落位(无视觉跳变)。
  // 此处 setState 是刻意的: 校准源是已提交 DOM 的测量值, 渲染期拿不到。
  useLayoutEffect(() => {
    if (loadPos()) return;
    const calibrated = boxFromStored(null);
    boxRef.current = calibrated;
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setBox(calibrated);
  }, []);

  useEffect(
    () => () => {
      if (settleTimer.current !== null) window.clearTimeout(settleTimer.current);
      if (popTimer.current !== null) window.clearTimeout(popTimer.current);
    },
    [],
  );

  const handlePointerDown = (e: ReactPointerEvent<HTMLButtonElement>) => {
    e.currentTarget.setPointerCapture(e.pointerId);
    pointerStart.current = {
      x: e.clientX,
      y: e.clientY,
      left: boxRef.current.left,
      top: boxRef.current.top,
    };
    movedRef.current = false;
  };

  const handlePointerMove = (e: ReactPointerEvent<HTMLButtonElement>) => {
    const start = pointerStart.current;
    if (!start) return;
    const dx = e.clientX - start.x;
    const dy = e.clientY - start.y;
    if (!movedRef.current && Math.hypot(dx, dy) < DRAG_THRESHOLD) return;
    if (!movedRef.current) {
      movedRef.current = true;
      setDragging(true);
    }
    const left = Math.min(Math.max(start.left + dx, -SIZE / 2), window.innerWidth - SIZE / 2);
    // 顶部留出气泡高度, 底部不低于 tab bar 区
    const top = Math.min(Math.max(start.top + dy, 48), window.innerHeight - SIZE - 8);
    applyBox({ left, top });
  };

  const handlePointerUp = (e: ReactPointerEvent<HTMLButtonElement>) => {
    const start = pointerStart.current;
    pointerStart.current = null;
    if (!start) return;
    try {
      e.currentTarget.releasePointerCapture(e.pointerId);
    } catch {
      // 已释放
    }
    if (!movedRef.current) return; // 点按: 交给 onClick
    setDragging(false);

    // 松手吸附: 按中心点选侧边, 垂直位置保留并 clamp
    const current = boxRef.current;
    const center = current.left + SIZE / 2;
    const side: StoredPos["side"] = center < window.innerWidth / 2 ? "left" : "right";
    const top = clampTop(current.top);
    const snapped: Box = {
      left: side === "left" ? EDGE_MARGIN : window.innerWidth - EDGE_MARGIN - SIZE,
      top,
    };
    persistPos({ side, top });
    setSettling(true);
    applyBox(snapped);
    if (settleTimer.current !== null) window.clearTimeout(settleTimer.current);
    settleTimer.current = window.setTimeout(() => setSettling(false), 450);
  };

  const handleBubbleClick = () => {
    if (bubblePopping) return;
    setBubblePopping(true);
    popTimer.current = window.setTimeout(() => {
      setBubbleGone(true);
    }, POP_MS);
  };

  // 靠右时气泡右对齐(防出屏), 尾巴指向角色头顶; 靠左时镜像
  const bubbleSide = box.left + SIZE / 2 > window.innerWidth / 2 ? "right" : "left";

  return (
    <div
      className={[
        "home-mascot",
        dragging ? "home-mascot--dragging" : "",
        settling ? "home-mascot--settling" : "",
      ]
        .filter(Boolean)
        .join(" ")}
      style={{ left: box.left, top: box.top }}
    >
      <button
        type="button"
        className="home-mascot-hit"
        aria-label="创建新的目标（可按住拖动摆放）"
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={handlePointerUp}
        onPointerCancel={handlePointerUp}
        onClick={() => {
          if (movedRef.current) return;
          onCreate();
        }}
      >
        <MascotArt />
      </button>

      {!bubbleGone && (
        <button
          type="button"
          className={[
            "home-mascot-bubble",
            `home-mascot-bubble--${bubbleSide}`,
            bubblePopping ? "home-mascot-bubble--popping" : "",
          ]
            .filter(Boolean)
            .join(" ")}
          onClick={handleBubbleClick}
        >
          <span className="home-mascot-bubble-text">点我创建新的目标</span>
          {/* 炸开星屑: 位移限制在气泡自身尺寸范围内, 原地迸出即灭 */}
          {BUBBLE_SPARKS.map((s) => (
            <i
              key={`${s.dx},${s.dy}`}
              className="home-mascot-bubble-spark"
              style={
                {
                  "--dx": `${s.dx}px`,
                  "--dy": `${s.dy}px`,
                  background: s.color,
                } as CSSProperties
              }
            />
          ))}
        </button>
      )}
    </div>
  );
};

export default HomeMascot;
