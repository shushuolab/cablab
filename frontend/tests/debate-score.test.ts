import assert from "node:assert/strict";
import test from "node:test";
import {
  BALL_RADIUS,
  BALL_DIAMETER,
  ballSlot,
  ballSupports,
  landingPlan,
  landingPosition,
  eventScores,
  flightPoint,
  relativeBalance,
  slotOnScale,
} from "../src/components/debate/scoreGeometry.ts";

const distance = (a: { x: number; y: number }, b: { x: number; y: number }) =>
  Math.hypot(a.x - b.x, a.y - b.y);

test("every upper ball is supported by two earlier balls, never stacked on one", () => {
  for (let i = 0; i < 14; i++) {
    const slot = ballSlot(i),
      supports = ballSupports(i).map(ballSlot);
    if (slot.row === 0) assert.equal(supports.length, 0);
    else {
      assert.equal(supports.length, 2);
      assert.ok(supports[0]!.x < slot.x && supports[1]!.x > slot.x);
      for (const support of supports)
        assert.ok(Math.abs(distance(slot, support) - BALL_DIAMETER) < 1e-7);
    }
    assert.ok(Math.abs(slot.x) + BALL_RADIUS < 24);
    const cordClearance = ((slot.y - 1) * (2 / 3) - Math.abs(slot.x)) / Math.hypot(1, 2 / 3);
    assert.ok(cordClearance > BALL_RADIUS, "larger balls remain inside the suspension cords");
    for (let j = 0; j < i; j++) assert.ok(distance(slot, ballSlot(j)) >= BALL_DIAMETER - 1e-7);
  }
  const layers = Array.from(
    { length: 4 },
    (_, row) =>
      Array.from({ length: 14 }, (_, i) => ballSlot(i)).filter((s) => s.row === row).length,
  );
  assert.deepEqual(layers, [5, 4, 3, 2]);
  assert.equal(ballSlot(0).x, 0);
  assert.ok(Math.abs(ballSlot(0).y + BALL_RADIUS - 37.9) < 1e-7);
  assert.throws(() => ballSlot(14), RangeError);
});

test("all 14 incoming paths clear existing balls on both pans at all angles", () => {
  for (const left of [true, false])
    for (let i = 0; i < 14; i++) {
      const plan = landingPlan(i, left);
      for (const angle of [-30, -15, 0, 15, 30]) {
        const target = slotOnScale(plan.contact, left, angle),
          origin = slotOnScale({ x: 0, y: 0 }, left, angle);
        assert.ok(distance(flightPoint(target, 1, plan.velocityX), target) < 1e-7);
        for (let frame = 0; frame <= 1000; frame++) {
          const point = flightPoint(target, frame / 1000, plan.velocityX),
            local = { x: point.x - origin.x, y: point.y - origin.y };
          for (let j = 0; j < i; j++)
            assert.ok(
              distance(local, ballSlot(j)) >= BALL_DIAMETER - 1e-7,
              `flight overlaps: ${left}, ball ${i}, existing ${j}, angle ${angle}, frame ${frame}`,
            );
        }
      }
    }
});

test("contact, rebound and rolling never penetrate supports or jump to the final slot", () => {
  for (const left of [true, false])
    for (let i = 0; i < 14; i++) {
      const plan = landingPlan(i, left);
      assert.ok(distance(landingPosition(plan, 0), plan.contact) < 1e-7);
      assert.ok(distance(landingPosition(plan, 1), ballSlot(i)) < 1e-7);
      let previous = plan.contact;
      for (let frame = 0; frame <= 1000; frame++) {
        const point = landingPosition(plan, frame / 1000);
        assert.ok(distance(point, previous) < 0.05, "no position discontinuity");
        for (let j = 0; j < i; j++)
          assert.ok(
            distance(point, ballSlot(j)) >= BALL_DIAMETER - 1e-7,
            `settle overlaps ${i},${j}`,
          );
        if (plan.support && frame >= 220 && frame <= 880)
          assert.ok(
            Math.abs(distance(point, plan.support) - BALL_DIAMETER) < 1e-7,
            "rolling follows support surface",
          );
        previous = point;
      }
      if (ballSlot(i).row > 0)
        assert.ok(distance(plan.contact, plan.slot) > 2, "visible roll into the two-ball gap");
    }
});

test("visual score and balance preserve recipient mapping and zero turns", () => {
  const events = [
    { id: "a", sequence: 1, side: "pro" as const, points: 3 },
    { id: "b", sequence: 2, side: "con" as const, points: 1 },
    { id: "c", sequence: 3, side: null, points: 0 },
  ];
  assert.deepEqual(eventScores(events), { pro: 3, con: 1 });
  assert.equal(relativeBalance(events, "pro"), 8);
  assert.equal(relativeBalance(events, "con"), -8);
});
