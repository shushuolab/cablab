import assert from "node:assert/strict";
import { test } from "node:test";
import { compileTestModule } from "./helpers/vm-module.mjs";
const script = compileTestModule(
  new URL("../src/components/ui/TimePickerSheet.tsx", import.meta.url),
);
function picker(currentTime, day, time) {
  let clock = Date.parse(currentTime);
  const confirmed = [];
  const jsx = (type, props) => ({ type, props });
  const dependencies = {
    react: {
      useEffect() {},
      useRef: () => ({ current: null }),
      useState: (v) => [typeof v === "function" ? v() : v, () => {}],
    },
    "react/jsx-runtime": { jsx, jsxs: jsx },
    "./BottomSheet": { default: "sheet" },
    "./NumberWheel": { default: "wheel" },
  };
  const exports = {};
  script.runInNewContext({
    exports,
    Date: class extends Date {
      static now() {
        return clock;
      }
    },
    setInterval,
    clearInterval,
    require: (name) => {
      assert.ok(dependencies[name], name);
      return dependencies[name];
    },
  });
  const tree = exports.default({
    time,
    date: day,
    dates: [{ value: day, label: day }],
    minimumLeadMinutes: 20,
    onConfirm: (...v) => confirmed.push(v),
    onClose() {},
  });
  return {
    footer: tree.props.footer,
    confirmed,
    advance: (ms) => {
      clock += ms;
    },
  };
}
test("reservation accepts a valid time on a leap day", () => {
  const p = picker("2040-02-29T10:00:00", "2040-02-29", "10:21");
  assert.equal(p.footer.props.disabled, false);
  p.footer.props.onClick();
  assert.equal(p.confirmed.length, 1);
});
test("reservation rejects a time inside the required lead window", () => {
  const p = picker("2040-02-29T10:00:00", "2040-02-29", "10:19");
  assert.equal(p.footer.props.disabled, true);
});
test("business clock advances while the picker is open: stale confirmation is rejected", () => {
  const p = picker("2040-02-29T10:00:00", "2040-02-29", "10:21");
  assert.equal(p.footer.props.disabled, false);
  p.advance(2 * 60000);
  p.footer.props.onClick();
  assert.equal(p.confirmed.length, 0);
});
