import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import { afterEach, test } from "node:test";
import { fileURLToPath } from "node:url";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { compileTestModule } from "./helpers/vm-module.mjs";

const root = fileURLToPath(new URL("../src/", import.meta.url));
const require = createRequire(import.meta.url);
const modules = new Map();
let attachmentController = null;
afterEach(() => {
  attachmentController = null;
});
const stubs = {
  "@/stores/auth": { useAuthStore: { getState: () => ({ user: { id: "test-user" } }) } },
  "@/components/common/chatAttachmentContext": {
    useChatAttachments: () => attachmentController,
  },
  "@/services/learningMaterials": { errorMessage: async (error) => error.message },
  "@/components/common/ChatAttachments": {
    PendingAttachmentMessage: () => null,
    AttachmentBatch: ({ ids }) =>
      React.createElement("aside", { "data-attachments": ids?.join(",") }),
  },
  "@/components/onboarding/GuideHint": {
    __esModule: true,
    default: ({ children }) => React.createElement("aside", null, children),
  },
  "@/stores/onboarding": { completeGuide() {} },
  "@/hooks/useAgentActivity": { useAgentActivityText: () => null },
  "@/services/guidedOutline": {},
  "@/components/MarkdownText": {
    __esModule: true,
    default: ({ content }) => React.createElement("p", null, content),
  },
};
function load(filename) {
  if (modules.has(filename)) return modules.get(filename).exports;
  const module = { exports: {} };
  modules.set(filename, module);
  compileTestModule(filename).runInNewContext({
    module,
    exports: module.exports,
    require(name) {
      if (stubs[name]) return stubs[name];
      if (!name.startsWith("@/") && !name.startsWith(".")) return require(name);
      const base = name.startsWith("@/")
        ? path.join(root, name.slice(2))
        : path.resolve(path.dirname(filename), name);
      if (base.endsWith(".css")) return {};
      const resolved = [base, `${base}.tsx`, `${base}.ts`].find(existsSync);
      assert.ok(resolved, name);
      return load(resolved);
    },
  });
  return module.exports;
}
const { default: MessageList } = load(path.join(root, "components/guided/GuidedMessageList.tsx"));
const { default: ConfirmCard } = load(path.join(root, "components/guided/ConfirmCard.tsx"));
const { default: SuggestionChips } = load(path.join(root, "components/guided/SuggestionChips.tsx"));
const { default: GoalPlanDetails } = load(path.join(root, "components/guided/GoalPlanDetails.tsx"));
const { materialReferencePrefix } = load(path.join(root, "utils/materialReference.ts"));
const { default: MaterialIssues } = load(
  path.join(root, "components/materials/MaterialIssues.tsx"),
);
const noop = async () => {};
const draft = {
  id: "edit-draft",
  status: "active",
  stage: "confirm",
  domain: "沟通小技巧",
  depth_type: "basic",
  depth_options: [
    { depth_type: "basic", label: "日常应用", description: "", estimated_duration: "" },
  ],
  generation_status: "completed",
  revision: 1,
  daily_minutes: 15,
  preferences: { style_tags: [], style_note: "多结合生活举例", general_notes: [] },
  files: [],
  chapters: [
    {
      index: 0,
      title: "调整后的章节",
      description: "",
      kp_status: "completed",
      knowledge_points: [
        { id: "kp", title: "先听再说", description: "", order_index: 0, user_note: null },
      ],
    },
  ],
};
const callbacks = {
  onPickDepth: noop,
  onPickMinutes: noop,
  onKpNote: noop,
  onRetry: noop,
  onCommit: noop,
  onSavePreferences: noop,
  onOpenFile: noop,
  onRetryFile: noop,
  onDeleteFile: noop,
};
const summary = {
  changes: { added: ["表达重点"], removed: [], restored: [], modified: [] },
  cancelled_reservations: [],
};
function html(Component, props) {
  return renderToStaticMarkup(React.createElement(Component, props));
}

test("续聊在原时间线直接展示创建消息，并用原章节卡显示历史快照与当前方案", () => {
  const oldDraft = { ...draft, chapters: [{ ...draft.chapters[0], title: "创建时的章节" }] };
  const messages = [
    { id: "1", role: "user", content: "这是最初创建目标的要求", meta: { readonly: true } },
    {
      id: "2",
      role: "ai",
      content: "这是最初的学习方案",
      meta: { card: "outline", readonly: true, draft_snapshot: oldDraft },
    },
    { id: "3", role: "user", content: "继续帮我调整知识点", meta: null },
    { id: "4", role: "ai", content: "已更新调整方案", meta: { card: "outline", purpose: "edit" } },
  ];
  const output = html(MessageList, {
    draft,
    messages,
    mode: "edit",
    editSummary: summary,
    busy: false,
    chatSending: false,
    aiTurnPending: false,
    committing: false,
    ...callbacks,
  });
  for (const text of [
    "这是最初创建目标的要求",
    "这是最初的学习方案",
    "创建时的章节",
    "调整后的章节",
  ])
    assert.ok(output.includes(text), text);
  assert.ok(output.includes("go-outline-card"));
  assert.ok(!output.includes("创建与修改记录"));
  assert.ok(!output.includes("kp-edit-history"));
});

test("已提交创建卡只读，不再显示创建按钮", () => {
  const output = html(ConfirmCard, {
    draft,
    readOnly: true,
    busy: false,
    committing: false,
    ...callbacks,
  });
  assert.ok(output.includes("目标已创建"));
  assert.ok(!output.includes("查看并创建"));
  assert.ok(!output.includes("确认创建"));
  assert.ok(!output.includes("每日创建额度"));
  assert.ok(!output.includes("<textarea"));
});

test("续聊确认卡显示修改及影响，不提供创建入口", () => {
  const output = html(ConfirmCard, {
    draft,
    mode: "edit",
    editSummary: summary,
    busy: false,
    committing: false,
    ...callbacks,
  });
  for (const text of ["方案已更新", "查看修改", "新增", "表达重点"])
    assert.ok(output.includes(text), text);
  for (const text of ["查看并创建", "确认创建", "每日创建额度", "<textarea"])
    assert.ok(!output.includes(text), text);
});

test("学习安排完整时提供可点击的查看并创建入口", () => {
  const output = html(ConfirmCard, {
    draft: { ...draft, initial_question_count: 1 },
    busy: false,
    committing: false,
    ...callbacks,
  });
  assert.ok(output.includes("查看并创建"));
  assert.ok(!output.includes('disabled=""'));
  assert.ok(output.includes("每天"));
  assert.ok(output.includes(String(draft.daily_minutes)));
});

test("同轮旧卡片可以收起，但不会吞掉原始 AI 消息正文", () => {
  const messages = [
    { id: "1", role: "ai", content: "旧方案的解释仍应保留", meta: { card: "outline" } },
    { id: "2", role: "ai", content: "最新方案", meta: { card: "outline" } },
  ];
  const output = html(MessageList, {
    draft,
    messages,
    busy: false,
    chatSending: false,
    aiTurnPending: false,
    committing: false,
    ...callbacks,
  });
  assert.ok(output.includes("旧方案的解释仍应保留"));
  assert.ok(output.includes("查看最新章节"));
});

function setupHtml(overrides, messages = []) {
  attachmentController = { workspace: { dirty: true, materials: [] }, files: [] };
  return html(MessageList, {
    draft: { ...draft, initial_question_count: null, ...overrides },
    messages,
    busy: false,
    chatSending: false,
    aiTurnPending: false,
    committing: false,
    ...callbacks,
    onPickQuestionCount: noop,
  });
}

test("上传资料后生成未完成时，不提前显示创建卡片", () => {
  const output = setupHtml({ generation_status: "generating", daily_minutes: null });
  assert.ok(!output.includes("goal-plan-card"));
  assert.ok(!output.includes("go-time-pick"));
});

test("资料待应用但尚未选择时长时，展示时长选择并隐藏提前创建入口", () => {
  const output = setupHtml({ daily_minutes: null });
  assert.equal(output.match(/class="go-card go-time-pick"/g)?.length, 1);
  assert.ok(output.includes("每天学多久"));
  assert.ok(!output.includes("goal-plan-card"));
  assert.ok(!output.includes("查看并创建"));
  assert.ok(!output.includes("请先确认首次题量"));
});

test("未确认题量时保留 AI 正文，以可操作的题量选择代替旧确认卡", () => {
  const output = setupHtml({ first_question_preview: { recommended: 2, maximum: 4 } }, [
    { id: "confirm", role: "ai", content: "学习方案的说明", meta: { card: "confirm" } },
  ]);
  assert.ok(output.includes("学习方案的说明"));
  assert.ok(output.includes("推荐 2 题"));
  assert.ok(output.includes('value="2"'));
  assert.equal(output.match(/type="submit"/g)?.length, 1);
  assert.ok(!output.includes("采用推荐"));
  assert.ok(!output.includes("自定义题量"));
  assert.ok(!output.includes('disabled=""'));
  assert.ok(!output.includes("goal-plan-card"));
  assert.ok(!output.includes("请先确认首次题量"));
});

test("已有时长或题量卡时，不重复添加相同的选择入口", () => {
  for (const [card, overrides] of [
    ["time_pick", { daily_minutes: null }],
    ["question_count_pick", { first_question_preview: { recommended: 2, maximum: 4 } }],
  ]) {
    const output = setupHtml(overrides, [
      { id: card, role: "ai", content: "设置学习安排", meta: { card } },
    ]);
    const selector = card === "time_pick" ? "go-time-pick" : "go-question-count-card";
    assert.equal(output.match(new RegExp(`class="go-card ${selector}"`, "g"))?.length, 1);
  }
});

test("确认学习安排后，资料修改提供唯一且可点击的创建入口", () => {
  const output = setupHtml({ initial_question_count: 2 });
  assert.equal(output.match(/data-testid="goal-plan-card"/g)?.length, 1);
  assert.ok(output.includes("查看并创建"));
  assert.ok(!output.includes('disabled=""'));
  assert.ok(!output.includes("请先确认首次题量"));
});

test("确认学习安排时不重复展示时长快捷入口，也不提示跳过当前选择", () => {
  for (const daily_minutes of [null, 15]) {
    assert.equal(
      html(SuggestionChips, {
        draft: { ...draft, daily_minutes, initial_question_count: null },
        disabled: false,
        onSend: noop,
      }),
      "",
    );
  }
});

test("学习内容先展示可选建议，章节默认收起，不重复提供资料入口", () => {
  attachmentController = {
    workspace: {
      materials: [
        {
          id: "source",
          selected: true,
          proposals: [
            { id: "proposal", title: "补充建议", description: "这是详细建议", accepted: false },
          ],
        },
      ],
    },
  };
  const output = html(GoalPlanDetails, { draft, busy: false });
  assert.ok(output.indexOf("建议补充") < output.indexOf("章节与知识点"));
  assert.ok(output.includes("可选"));
  assert.ok(output.includes("调整后的章节"));
  assert.ok(output.includes('aria-expanded="false"'));
  assert.ok(!output.includes("先听再说"));
  assert.ok(!output.includes("mf-confirm-source"));
  assert.ok(!output.includes("学习资料"));
  assert.ok(!output.includes("学习范围"));
});

test("资料提问发送完整的可见引用，不丢弃段尾", () => {
  const text = "开头" + "资料正文".repeat(200) + "这里是用户真正要问的段尾";
  const prefix = materialReferencePrefix({
    materialId: "source",
    title: "资料.pdf",
    blockIds: ["s1"],
    intent: "discuss",
    text,
  });
  assert.ok(prefix.includes(text));
  assert.ok(prefix.endsWith("这里是用户真正要问的段尾\n\n"));
  assert.equal(
    materialReferencePrefix({
      materialId: "source",
      title: "资料.pdf",
      blockIds: ["s1"],
      intent: "revise",
      text,
    }),
    "",
  );
});

test("全部段落未采用时，明确说明没有可用学习内容", () => {
  const output = html(MaterialIssues, {
    blocks: [{ id: "s1", status: "excluded" }],
    initialIssues: [],
    expanded: new Set(),
    onToggle: noop,
    busy: false,
    onRead: noop,
    onEdit: noop,
    onExclude: noop,
  });
  assert.ok(output.includes("所有段落均未采用"));
  assert.ok(output.includes("请更新文件或停止使用这份资料"));
  assert.ok(!output.includes("资料问题已处理"));
});

test("资料状态尚未加载时，不提前开放确认入口", () => {
  attachmentController = { workspace: null, files: [], loading: true };
  const output = html(ConfirmCard, {
    draft: { ...draft, initial_question_count: 2 },
    busy: false,
    committing: false,
    ...callbacks,
  });
  assert.ok(output.includes("正在加载方案"));
  assert.ok(output.includes('disabled=""'));
  assert.ok(!output.includes("查看并创建"));
});
