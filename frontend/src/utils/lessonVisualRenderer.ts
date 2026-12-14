import type { PenMotion, LessonVisualPart } from "@/services/lessonVisual";
import { lessonDrawingTools } from "@/utils/lessonDrawingTools";
import { eraserFrameAt, eraserStrokes } from "@/utils/lessonVisualTimeline";

export function loadAnimationImage(url: string): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    const image = new Image();
    image.onload = () => resolve(image);
    image.onerror = () => reject(new Error("动画图片读取失败"));
    image.src = url;
  });
}

const clamp = (value: number, min = 0, max = 1) => Math.min(max, Math.max(min, value));
const ease = (value: number) => {
  const x = clamp(value);
  return x * x * (3 - 2 * x);
};

export interface PenPosition {
  x: number;
  y: number;
  dx: number;
  dy: number;
  lifted: boolean;
  opacity: number;
}

function ctxFor(canvas: HTMLCanvasElement) {
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error("当前浏览器不支持画布");
  return ctx;
}

export function motionPosition(motion: PenMotion, progress: number): PenPosition {
  const first = motion.points[0] ?? [0, 0];
  let total = 0;
  const distances = motion.points.slice(1).map((point, index) => {
    const previous = motion.points[index] ?? first;
    const distance = Math.hypot(point[0] - previous[0], point[1] - previous[1]);
    total += distance;
    return distance;
  });
  let remaining = total * clamp(progress);
  let x = first[0];
  let y = first[1];
  let dx = 1;
  let dy = 0;
  for (let i = 0; i < distances.length; i++) {
    const a = motion.points[i] ?? first;
    const b = motion.points[i + 1] ?? a;
    const distance = distances[i] ?? 0;
    const fraction = distance ? clamp(remaining / distance) : 1;
    dx = b[0] - a[0];
    dy = b[1] - a[1];
    x = a[0] + dx * fraction;
    y = a[1] + dy * fraction;
    if (remaining <= distance) break;
    remaining -= distance;
  }
  return { x, y, dx, dy, lifted: !motion.draw, opacity: motion.draw ? 1 : 0.25 };
}

function drawMotion(ctx: CanvasRenderingContext2D, motion: PenMotion, progress: number) {
  const first = motion.points[0];
  if (!motion.draw || !first || progress <= 0) return;
  const endpoint = motionPosition(motion, progress);
  const total = motion.points.slice(1).reduce((sum, point, index) => {
    const previous = motion.points[index] ?? first;
    return sum + Math.hypot(point[0] - previous[0], point[1] - previous[1]);
  }, 0);
  let budget = total * progress;
  ctx.lineWidth = motion.width;
  ctx.beginPath();
  ctx.moveTo(first[0], first[1]);
  for (let i = 1; i < motion.points.length; i++) {
    const a = motion.points[i - 1];
    const b = motion.points[i];
    if (!a || !b) continue;
    const distance = Math.hypot(b[0] - a[0], b[1] - a[1]);
    if (budget >= distance) {
      ctx.lineTo(b[0], b[1]);
      budget -= distance;
    } else {
      ctx.lineTo(endpoint.x, endpoint.y);
      break;
    }
  }
  ctx.stroke();
}

export class LessonVisualRenderer {
  private readonly layer = document.createElement("canvas");
  private readonly reveal = document.createElement("canvas");
  private readonly base = document.createElement("canvas");
  private completedKey: string | null = null;
  private idleKey: string | null = null;
  private readonly output: HTMLCanvasElement;
  private readonly image: HTMLImageElement;
  private readonly parts: LessonVisualPart[];
  private readonly masks: HTMLImageElement[];
  private readonly hand: HTMLImageElement;
  private readonly partImages?: HTMLImageElement[];

  constructor(
    output: HTMLCanvasElement,
    image: HTMLImageElement,
    parts: LessonVisualPart[],
    masks: HTMLImageElement[],
    hand: HTMLImageElement,
    partImages?: HTMLImageElement[],
  ) {
    this.output = output;
    this.image = image;
    this.parts = parts;
    this.masks = masks;
    this.hand = hand;
    this.partImages = partImages;
    for (const canvas of [output, this.layer, this.reveal, this.base]) {
      canvas.width = image.naturalWidth;
      canvas.height = image.naturalHeight;
    }
  }

  invalidate() {
    this.completedKey = "invalid";
    this.idleKey = null;
  }

  render(seconds: number) {
    const output = ctxFor(this.output);
    const layer = ctxFor(this.layer);
    const reveal = ctxFor(this.reveal);
    const { width, height } = this.output;
    const completed = this.parts
      .map((part, index) => (seconds >= part.end ? index : -1))
      .filter((index) => index >= 0);
    const completedKey = completed.join(",");
    const active = this.parts.some((part) => seconds > part.start && seconds < part.end);
    if (!active && this.idleKey === completedKey) return false;
    this.idleKey = active ? null : completedKey;
    if (!this.partImages && completedKey !== this.completedKey) {
      const base = ctxFor(this.base);
      base.fillStyle = "white";
      base.fillRect(0, 0, width, height);
      completed.forEach((index) => {
        const mask = this.masks[index];
        if (!mask) return;
        layer.globalCompositeOperation = "source-over";
        layer.clearRect(0, 0, width, height);
        layer.drawImage(this.image, 0, 0);
        layer.globalCompositeOperation = "destination-in";
        layer.drawImage(mask, 0, 0);
        base.drawImage(this.layer, 0, 0);
      });
      this.completedKey = completedKey;
    }
    output.globalAlpha = 1;
    if (this.partImages) {
      output.fillStyle = "white";
      output.fillRect(0, 0, width, height);
    } else output.drawImage(this.base, 0, 0);
    let pen: PenPosition | null = null;
    let action = "idle";
    this.parts.forEach((part, index) => {
      const mask = this.masks[index];
      const source = this.partImages?.[index] ?? this.image;
      if (this.partImages && seconds >= part.end) {
        output.globalAlpha = 1;
        output.drawImage(source, 0, 0);
        return;
      }
      if (!mask || seconds <= part.start || seconds >= part.end) return;
      const progress = clamp((seconds - part.start) / (part.end - part.start));
      const active = progress < 1;
      if (active) action = part.action;
      reveal.globalAlpha = 1;
      reveal.globalCompositeOperation = "source-over";
      reveal.clearRect(0, 0, width, height);
      if (progress >= 1 || part.action === "fade") {
        reveal.drawImage(mask, 0, 0);
      } else if (part.action === "wipe") {
        const [left, top, right, bottom] = part.bounds;
        reveal.save();
        reveal.beginPath();
        reveal.rect(
          left,
          top,
          (right - left) * (part.direction === "left_to_right" ? ease(progress / 0.88) : 1),
          (bottom - top) * (part.direction === "top_to_bottom" ? ease(progress / 0.88) : 1),
        );
        reveal.clip();
        reveal.drawImage(mask, 0, 0);
        reveal.restore();
      } else {
        const motionTime = clamp((progress - 0.04) / 0.78);
        reveal.strokeStyle = "white";
        reveal.lineCap = "round";
        reveal.lineJoin = "round";
        for (const motion of part.motion) {
          const local = clamp((motionTime - motion.start) / (motion.end - motion.start));
          drawMotion(reveal, motion, local);
          if (part.has_hand && motionTime >= motion.start && motionTime <= motion.end) {
            pen = motionPosition(motion, local);
            pen.opacity *= ease(progress / 0.07) * (1 - ease((progress - 0.8) / 0.12));
          }
        }
        // 笔尖与开遮罩共用运动进度; 漏线在本区域内渐补, 不在结尾整图闪现。
        reveal.globalAlpha = ease((progress - 0.78) / 0.18);
        reveal.drawImage(mask, 0, 0);
        reveal.globalAlpha = 1;
        reveal.globalCompositeOperation = "destination-in";
        reveal.drawImage(mask, 0, 0);
      }
      layer.globalCompositeOperation = "source-over";
      layer.clearRect(0, 0, width, height);
      layer.drawImage(source, 0, 0);
      layer.globalCompositeOperation = "destination-in";
      layer.drawImage(this.reveal, 0, 0);
      output.globalAlpha = part.action === "fade" ? ease(progress / 0.82) : 1;
      output.drawImage(this.layer, 0, 0);
    });
    output.globalAlpha = 1;
    const position = pen as PenPosition | null;
    if (position && position.opacity > 0.01) {
      output.save();
      output.translate(position.x, position.y);
      output.rotate(clamp(Math.atan2(position.dy, Math.abs(position.dx) + 50) * 0.13, -0.15, 0.15));
      output.globalAlpha = position.opacity;
      output.shadowColor = "rgba(0,0,0,.12)";
      output.shadowBlur = 4;
      output.shadowOffsetY = 2;
      const tool = lessonDrawingTools.hand;
      const scale = tool.displayWidth / tool.width;
      output.drawImage(
        this.hand,
        -tool.anchor.x * scale,
        -tool.anchor.y * scale,
        tool.displayWidth,
        tool.height * scale,
      );
      output.restore();
    }
    this.output.dataset.action = action;
    this.output.dataset.handVisible = String(Boolean(position && position.opacity > 0.05));
    this.output.dataset.penX = position ? String(position.x) : "";
    this.output.dataset.penY = position ? String(position.y) : "";
    return true;
  }
}

/** Composites from scratch at an audio timestamp, including when seeking backwards. */
export class LessonVisualTransitionRenderer {
  private readonly layer = document.createElement("canvas");

  render(
    output: HTMLCanvasElement,
    previous: HTMLCanvasElement,
    next: HTMLCanvasElement | null,
    eraser: HTMLImageElement,
    progress: number,
  ) {
    const { width, height } = output;
    if (this.layer.width !== width || this.layer.height !== height) {
      this.layer.width = width;
      this.layer.height = height;
    }
    const state = eraserFrameAt(progress);
    const layer = ctxFor(this.layer);
    layer.globalCompositeOperation = "source-over";
    layer.clearRect(0, 0, width, height);
    fitFrame(layer, previous, width, height);
    layer.globalCompositeOperation = "destination-out";
    layer.lineWidth = height * 0.24;
    layer.lineCap = "round";
    eraserStrokes.forEach(([x1, y1, x2, y2], index) => {
      const amount = state.strokes[index] ?? 0;
      if (amount <= 0) return;
      layer.beginPath();
      layer.moveTo(x1 * width, y1 * height);
      layer.lineTo((x1 + (x2 - x1) * amount) * width, (y1 + (y2 - y1) * amount) * height);
      layer.stroke();
    });
    const ctx = ctxFor(output);
    ctx.globalAlpha = 1;
    ctx.fillStyle = "white";
    ctx.fillRect(0, 0, width, height);
    if (next) fitFrame(ctx, next, width, height);
    ctx.globalAlpha = state.imageOpacity;
    ctx.drawImage(this.layer, 0, 0);
    ctx.globalAlpha = state.eraserOpacity;
    if (state.eraserOpacity > 0) {
      const tool = lessonDrawingTools.eraser;
      const displayWidth = width * (tool.displayWidth / 768);
      const scale = displayWidth / tool.width;
      ctx.drawImage(
        eraser,
        state.x * width - tool.anchor.x * scale,
        state.y * height - tool.anchor.y * scale,
        displayWidth,
        tool.height * scale,
      );
    }
    ctx.globalAlpha = 1;
    output.dataset.action = state.eraserOpacity > 0 ? "erase" : "transition-fade";
    output.dataset.eraserVisible = String(state.eraserOpacity > 0.05);
    output.dataset.handVisible = "false";
    output.dataset.eraserX = String(state.x * width);
    output.dataset.eraserY = String(state.y * height);
  }
}

export function fitFrame(
  ctx: CanvasRenderingContext2D,
  frame: HTMLCanvasElement,
  width: number,
  height: number,
) {
  const scale = Math.min(width / frame.width, height / frame.height);
  const w = frame.width * scale;
  const h = frame.height * scale;
  ctx.drawImage(frame, (width - w) / 2, (height - h) / 2, w, h);
}
