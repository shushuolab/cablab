// Pure geometry only: this bundle runs inside bounded QuickJS, without a DOM or Node at runtime.
import rough from "../frontend/node_modules/roughjs/bin/rough.js";
import { getStroke } from "../frontend/node_modules/perfect-freehand/dist/esm/index.mjs";

export function render(input) {
  const { type, box: b, color, seed, filled = false, points = [] } = input;
  const g = rough.generator();
  const options = {
    seed,
    stroke: color,
    strokeWidth: 2.8,
    roughness: 1.9,
    bowing: 1.8,
    fill: filled ? color : undefined,
    fillStyle: "hachure",
    fillWeight: 1.1,
    hachureGap: 7,
  };
  let drawable;
  if (type === "rect")
    drawable = g.rectangle(b.x, b.y, b.width, b.height, options);
  else if (type === "ellipse")
    drawable = g.ellipse(
      b.x + b.width / 2,
      b.y + b.height / 2,
      b.width,
      b.height,
      options,
    );
  else if (type === "line")
    drawable = g.line(b.x, b.y, b.x + b.width, b.y + b.height, options);
  else if (type === "curve" || type === "connector") {
    drawable = input.orthogonal ? g.linearPath(points, options) : g.curve(points, options);
    if (type === "connector") {
      const end = points[points.length - 1],
        previous = points[points.length - 2];
      const angle = Math.atan2(end[1] - previous[1], end[0] - previous[0]);
      const head = g.linearPath(
        [
          [
            end[0] - 19 * Math.cos(angle - 0.45),
            end[1] - 19 * Math.sin(angle - 0.45),
          ],
          end,
          [
            end[0] - 19 * Math.cos(angle + 0.45),
            end[1] - 19 * Math.sin(angle + 0.45),
          ],
        ],
        { ...options, seed: seed + 1 },
      );
      return [...g.toPaths(drawable), ...g.toPaths(head)];
    }
  } else if (type === "circle" || type === "underline") {
    const trajectory =
      type === "underline"
        ? Array.from({ length: 50 }, (_, i) => [
            b.x + (b.width * i) / 49,
            b.y + b.height / 2 + Math.sin(i / 12) * 2.2,
            0.35 + Math.sin((i / 49) * Math.PI) * 0.3,
          ])
        : Array.from({ length: 100 }, (_, i) => {
            const t = -0.7 + (i / 99) * Math.PI * 2.08;
            return [
              b.x +
                b.width / 2 +
                ((Math.cos(t) * b.width) / 2) * (1 + 0.015 * Math.sin(t * 3)),
              b.y +
                b.height / 2 +
                ((Math.sin(t) * b.height) / 2) * (1 + 0.02 * Math.cos(t * 2)),
              0.45 + Math.sin(t * 1.4) * 0.15,
            ];
          });
    const outline = getStroke(trajectory, {
      size: 6,
      thinning: 0.65,
      smoothing: 0.6,
      streamline: 0.25,
      simulatePressure: false,
      start: { taper: 10 },
      end: { taper: 18 },
    });
    return [
      {
        d: "M" + outline.map((p) => p.join(" ")).join("L") + "Z",
        fill: color,
        stroke: "none",
        strokeWidth: 0,
        trajectory: trajectory.map((p) => p.slice(0, 2)),
      },
    ];
  } else throw new Error("Unsupported shape: " + type);
  return g.toPaths(drawable);
}
