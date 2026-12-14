import assert from "node:assert/strict";
import { test } from "node:test";
import { compileTestModule } from "./helpers/vm-module.mjs";

const script = compileTestModule(
  new URL("../src/components/home/OutlineSettingsSheet.tsx", import.meta.url),
  { target: "ES5" },
);

function harness({ deleteGoal } = {}) {
  const slots = [];
  const effects = [];
  const backs = [];
  const calls = { closed: 0, toasts: [], deletes: [] };
  let cursor = 0;
  const jsx = (type, props) => ({ type, props });
  const AlertDialog = () => null;
  const stubs = {
    react: {
      useState(initial) {
        const index = cursor++;
        if (!(index in slots)) slots[index] = initial;
        return [
          slots[index],
          (next) => {
            slots[index] = next;
          },
        ];
      },
      useRef(initial) {
        const index = cursor++;
        if (!(index in slots)) slots[index] = { current: initial };
        return slots[index];
      },
      useEffect(work, deps) {
        const index = cursor++;
        const previous = slots[index];
        if (!previous || deps.some((value, i) => previous.deps[i] !== value)) {
          effects.push(() => {
            previous?.cleanup?.();
            slots[index] = { deps, cleanup: work() };
          });
        }
      },
    },
    "react/jsx-runtime": { jsx, jsxs: jsx, Fragment: "fragment" },
    "react-dom": { createPortal: (element) => element },
    "@/components/AlertDialog": { __esModule: true, default: AlertDialog },
    "@/components/ui/BottomSheet": { __esModule: true, default: () => null },
    "@/components/ui/UIIcon": { __esModule: true, default: () => null },
    "@/services/outline": {
      async deleteOutline(id) {
        calls.deletes.push(id);
        if (deleteGoal) await deleteGoal(id);
      },
    },
    "@/stores/toast": {
      useToastStore: () => ({ showToast: (message) => calls.toasts.push(message) }),
    },
    "@/utils/backIntercept": {
      onBackPress(fn) {
        backs.push(fn);
        return () => backs.splice(backs.indexOf(fn), 1);
      },
    },
  };
  const module = { exports: {} };
  script.runInNewContext({
    module,
    exports: module.exports,
    Error,
    document: { body: { style: { overflow: "" } } },
    require(name) {
      if (name.endsWith(".css")) return {};
      assert.ok(stubs[name], name);
      return stubs[name];
    },
  });
  const target = { id: "selected-outline", domain: "当前卡片", mode: "question_first" };
  const inner = module.exports.default({
    target,
    onClose: () => {
      calls.closed++;
    },
    onChanged() {},
  });
  let tree;
  const walk = (node, predicate) => {
    if (!node || typeof node !== "object") return null;
    if (predicate(node)) return node;
    for (const child of [node.props?.children].flat(Infinity)) {
      const found = walk(child, predicate);
      if (found) return found;
    }
    return null;
  };
  const api = {
    calls,
    render() {
      cursor = 0;
      tree = inner.type(inner.props);
      effects.splice(0).forEach((run) => run());
    },
    openDelete() {
      walk(tree, (node) => node.props?.className === "os-delete").props.onClick();
      api.render();
    },
    alert() {
      return walk(tree, (node) => node.type === AlertDialog && node.props.open)?.props;
    },
    back() {
      backs.at(-1)();
      api.render();
    },
    unmount() {
      slots.forEach((slot) => slot?.cleanup?.());
    },
  };
  api.render();
  return api;
}

async function settle(ui) {
  await new Promise((resolve) => setImmediate(resolve));
  ui.render();
}

// 目标对话入口已迁移到首页伙伴；配置弹层只管理模式和删除。
// 按当前交互验证带入的目标归属，学习进度不再限制打开对话。
for (const state of [
  { pendingCount: 3 },
  { pendingCount: 0 },
  { pendingCount: 0, loadError: "暂时无法加载今日安排" },
]) {
  test(`首页伙伴打开当前目标对话：${JSON.stringify(state)}`, () => {
    const navigated = [];
    const guides = [];
    const jsx = (type, props) => ({ type, props });
    const Companion = () => null;
    const dependencies = {
      "react/jsx-runtime": { jsx, jsxs: jsx },
      "react-router-dom": { useNavigate: () => (path) => navigated.push(path) },
      "@/stores/onboarding": { completeGuide: (key) => guides.push(key) },
      "@/hooks/useGoalCarousel": { useGoalCarousel: () => null },
      "./HomeCompanion": { __esModule: true, default: Companion },
      "@/components/ui/UIIcon": { __esModule: true, default: () => null },
    };
    const module = { exports: {} };
    compileTestModule(new URL("../src/components/home/HomeGoalCarousel.tsx", import.meta.url), {
      target: "ES5",
    }).runInNewContext({
      module,
      exports: module.exports,
      require(name) {
        assert.ok(dependencies[name], name);
        return dependencies[name];
      },
    });
    const tree = module.exports.default({
      items: [{ outline: { id: "selected-outline", domain: "当前目标" }, ...state }],
      selectedId: "selected-outline",
      onSelect() {},
      onSwitch() {},
      onLearn() {},
      onRetry() {},
    });
    function findCompanion(node) {
      if (!node || typeof node !== "object") return null;
      if (node.type === Companion) return node;
      if (typeof node.type === "function") return findCompanion(node.type(node.props));
      for (const child of [node.props?.children].flat(Infinity)) {
        const found = findCompanion(child);
        if (found) return found;
      }
      return null;
    }
    const entry = findCompanion(tree);
    assert.ok(entry);
    entry.props.onOpen();
    assert.deepEqual(navigated, ["/outlines/selected-outline/guided"]);
    assert.deepEqual(guides, ["goal-conversation"]);
  });
}

test("删除请求进行中重复确认不会重复调用删除接口", async () => {
  let finish;
  const ui = harness({
    deleteGoal: () =>
      new Promise((resolve) => {
        finish = resolve;
      }),
  });
  ui.openDelete();
  ui.alert().onConfirm();
  ui.render();
  assert.equal(ui.alert().pending, true);
  ui.alert().onConfirm();
  assert.deepEqual(ui.calls.deletes, ["selected-outline"]);
  finish();
  await settle(ui);
  assert.equal(ui.calls.closed, 1);
});
