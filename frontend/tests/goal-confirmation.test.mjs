import assert from "node:assert/strict";
import { test } from "node:test";
import { compileTestModule } from "./helpers/vm-module.mjs";

const script = compileTestModule(
  new URL("../src/components/guided/ConfirmCard.tsx", import.meta.url),
);
const settle = () => new Promise((resolve) => setImmediate(resolve));

function harness({ materials = [], controller = true, save, ...overrides } = {}) {
  const slots = [];
  let cursor = 0;
  let tree;
  const calls = { modes: [], commits: 0 };
  const props = {
    draft: {
      revision: 1,
      domain: "摄影入门",
      generation_status: "completed",
      daily_minutes: 15,
      initial_question_count: 5,
      chapters: [],
    },
    busy: false,
    committing: false,
    onCommit: async () => {
      calls.commits++;
    },
    onSaveLearningMode: async (mode) => {
      calls.modes.push(mode);
      await save?.(mode);
      props.draft = { ...props.draft, learning_mode: mode };
    },
    ...overrides,
  };
  const attachments = controller
    ? {
        workspace: { revision: 1, mode: "topic", materials, dirty: false },
        files: [],
        refreshMaterials: async () => {},
      }
    : null;
  const jsx = (type, props) => ({ type, props });
  const stub = (name) => ({ __esModule: true, default: name });
  const stubs = {
    react: {
      useState(initial) {
        const i = cursor++;
        if (!(i in slots)) slots[i] = typeof initial === "function" ? initial() : initial;
        return [
          slots[i],
          (value) => {
            slots[i] = typeof value === "function" ? value(slots[i]) : value;
          },
        ];
      },
      useRef(initial) {
        const i = cursor++;
        if (!(i in slots)) slots[i] = { current: initial };
        return slots[i];
      },
      useEffect() {},
      useLayoutEffect() {},
    },
    "react/jsx-runtime": { jsx, jsxs: jsx, Fragment: "fragment" },
    "@/components/ui/BottomSheet": stub("sheet"),
    "@/components/ui/PressButton": stub("button"),
    "@/components/ui/UIIcon": stub("icon"),
    "@/components/Spinner": stub("spinner"),
    "@/hooks/usePageViewport": { usePageViewport: () => ({}) },
    "@/components/materials/MaterialUi": { MaterialButton: "button", SourceIcon: "icon" },
    "@/components/common/chatAttachmentContext": { useChatAttachments: () => attachments },
    "@/services/learningMaterials": { errorMessage: async (error) => error.message },
    "./GoalPlanDetails": stub("details"),
  };
  const module = { exports: {} };
  script.runInNewContext({
    module,
    exports: module.exports,
    Error,
    require(name) {
      if (name.endsWith(".css")) return {};
      assert.ok(stubs[name], name);
      return stubs[name];
    },
  });
  const walk = (node, predicate) => {
    if (!node || typeof node !== "object") return [];
    return [
      ...(predicate(node) ? [node] : []),
      ...[node.props?.children, node.props?.footer]
        .flat(Infinity)
        .flatMap((child) => walk(child, predicate)),
    ];
  };
  const text = (node) => {
    if (node == null || typeof node === "boolean") return "";
    if (typeof node !== "object") return String(node);
    return [node.props?.children, node.props?.footer].flat(Infinity).map(text).join("");
  };
  const api = {
    calls,
    props,
    attachments,
    render() {
      cursor = 0;
      tree = module.exports.default(props);
    },
    nodes(predicate) {
      return walk(tree, predicate);
    },
    button(label) {
      const button = walk(
        tree,
        (node) => node.type === "button" && text(node).startsWith(label),
      ).at(-1);
      assert.ok(button, `Missing button ${label}`);
      return button;
    },
    click(label) {
      const button = api.button(label);
      assert.ok(!button.props.disabled, `${label} is disabled`);
      button.props.onClick();
      api.render();
    },
    open() {
      api.click(props.mode === "edit" ? "查看修改" : "查看并创建");
    },
    sheet(title) {
      return walk(tree, (node) => node.type === "sheet" && node.props.title === title)[0];
    },
    text() {
      return text(tree);
    },
    order() {
      api.click("学习顺序");
    },
  };
  api.render();
  return api;
}
const material = {
  id: "material",
  title: "摄影资料",
  selected: true,
  status: "review",
  role: "reference",
  issue_count: 0,
  proposals: [],
  bindings: [{ status: "ready", kp_ids: ["kp"] }],
};

test("无资料、未选用资料和没有资料控制器时均隐藏内容范围", () => {
  for (const config of [
    {},
    { materials: [{ ...material, selected: false }] },
    { controller: false },
  ]) {
    const ui = harness(config);
    ui.open();
    assert.ok(!ui.text().includes("内容范围"));
    assert.ok(!ui.text().includes("资料用于后续"));
    assert.ok(ui.text().includes("学习顺序先练后学"));
  }
});

test("本次已选用的资料显示范围，不要求已经发布", () => {
  const ui = harness({ materials: [{ ...material, published_selected: false }] });
  ui.open();
  assert.ok(ui.text().includes("内容范围以资料为主，可补充解释"));
  assert.ok(ui.text().includes("资料用于后续出题、知识卡和课程"));
});

test("取消仅限资料模式的最后一份资料后，仍能打开范围设置退回主题学习", () => {
  const ui = harness();
  ui.attachments.workspace.mode = "materials";
  ui.open();
  assert.ok(ui.text().includes("内容范围仅限资料"));
  ui.click("内容范围");
  assert.equal(ui.button("围绕主题学习").props.disabled, false);
  assert.equal(ui.button("仅限资料").props.disabled, true);
});

test("已有目标编辑不添加学习顺序；只读历史卡不提供可写入口", () => {
  const edit = harness({
    mode: "edit",
    editSummary: { changes: { added: ["曝光"] }, cancelled_reservations: [] },
  });
  edit.open();
  assert.ok(!edit.text().includes("内容范围"));
  assert.ok(!edit.text().includes("学习顺序"));
  const history = harness({ readOnly: true });
  assert.equal(history.nodes((node) => node.type === "button").length, 0);
  assert.equal(history.nodes((node) => node.type === "sheet").length, 0);
});

test("选择层显示服务端模式；返回只关闭选择层，确认页保留且恢复可交互", () => {
  const ui = harness();
  ui.props.draft.learning_mode = "knowledge_first";
  ui.open();
  ui.order();
  assert.equal(ui.button("先学后练").props["aria-pressed"], true);
  assert.equal(ui.sheet("确认创建").props.inactive, true);
  ui.sheet("学习顺序").props.onClose();
  ui.render();
  assert.ok(ui.sheet("确认创建"));
  assert.equal(ui.sheet("确认创建").props.inactive, false);
  assert.equal(ui.sheet("学习顺序"), undefined);
  assert.deepEqual(ui.calls.modes, []);
});

test("切换学习顺序保存成功后更新确认页，重开仍显示新值", async () => {
  const ui = harness();
  ui.open();
  ui.order();
  ui.click("先学后练");
  await settle();
  ui.render();
  assert.deepEqual(ui.calls.modes, ["knowledge_first"]);
  assert.ok(ui.text().includes("学习顺序先学后练"));
  assert.equal(ui.sheet("学习顺序"), undefined);
  ui.sheet("确认创建").props.onClose();
  ui.render();
  ui.open();
  assert.ok(ui.text().includes("学习顺序先学后练"));
  ui.order();
  ui.click("先学后练");
  assert.deepEqual(
    ui.calls.modes,
    ["knowledge_first"],
    "Selecting the saved value does not send again",
  );
});

test("慢保存阻止重复提交与创建，失败保留原模式并可显式重试", async () => {
  let reject;
  let fail = true;
  const ui = harness({
    save: () =>
      fail
        ? new Promise((_, no) => {
            reject = no;
          })
        : Promise.resolve(),
  });
  ui.open();
  ui.order();
  const originalClick = ui.button("先学后练").props.onClick;
  originalClick();
  originalClick();
  ui.render();
  assert.deepEqual(ui.calls.modes, ["knowledge_first"]);
  assert.equal(ui.button("创建目标").props.disabled, true);
  assert.equal(ui.button("先练后学").props.disabled, true);
  assert.equal(ui.sheet("学习顺序").props.pending, true);
  assert.ok(ui.text().includes("正在保存"));
  reject(new Error("网络异常，请重试"));
  await settle();
  ui.render();
  assert.ok(ui.sheet("学习顺序"));
  assert.equal(ui.button("先练后学").props["aria-pressed"], true);
  assert.ok(ui.text().includes("学习顺序未保存，请重试。"));
  assert.ok(!ui.text().includes("资料和修改已保留"));
  assert.equal(ui.button("创建目标").props.disabled, false);
  fail = false;
  ui.click("先学后练");
  await settle();
  ui.render();
  assert.equal(ui.sheet("学习顺序"), undefined);
  assert.ok(ui.text().includes("学习顺序先学后练"));
  assert.equal(ui.calls.commits, 0);
});
