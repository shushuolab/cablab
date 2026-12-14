import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter } from "react-router-dom";
import {
  act,
  fireEvent,
  mockApi,
  render,
  screen,
  userEvent,
  waitFor,
  within,
} from "./helpers/browser.mjs";

const { default: KnowledgeCardFace } =
  await import("../src/components/learning/KnowledgeCardFace.tsx");
const { default: QuestionFlipCard } =
  await import("../src/components/learning/QuestionFlipCard.tsx");
const { useKnowledgeCardStore } = await import("../src/stores/knowledgeCard.ts");
const { useToastStore } = await import("../src/stores/toast.ts");
const { dispatchBackInterceptors } = await import("../src/utils/backIntercept.ts");

const kpId = "shutter";
const title = "快门";
const oneLiner = "快门速度决定感光元件接收光线的时间。";
const root = `/api/v1/knowledge-cards/${kpId}`;
const attachmentRoot = `/api/v1/chat-attachments/card/${kpId}`;
const supplement = "慢快门可能需要三脚架。";
const source = {
  reference: "reference-a",
  material_id: "photography",
  title: "相机手册.pdf",
  origin: "第 12 页",
  text: "快门位置由拍摄模式决定。",
  cells: [
    ["模式", "动作"],
    ["手动", "转动拨盘"],
  ],
};
const sourceTwo = {
  ...source,
  reference: "reference-b",
  material_id: "daily-practice",
  title: "课堂练习.txt",
  origin: "第 2 段",
  text: "以拍摄自行车为例。",
  cells: [],
};

const bundle = {
  kp_id: kpId,
  revision: 1,
  status: "ready",
  card: {
    version: 1,
    one_liner: oneLiner,
    key_terms: ["快门时间", "曝光"],
    key_reminder: "手持时注意安全快门。",
    sections: [{ heading: "拍摄建议", body_markdown: `**${supplement}**` }],
  },
  generated_at: "2026-10-07T10:00:00Z",
  error_message: null,
  conversation: null,
};

const defaultRoutes = (current = bundle) => ({
  [`GET ${root}`]: current,
  [`GET ${attachmentRoot}/files`]: [],
  [`GET ${attachmentRoot}/materials`]: { materials: [] },
});

function renderCard() {
  render(h(MemoryRouter, null, h(KnowledgeCardFace, { kpId, kpTitle: title, active: true })));
  return userEvent.setup();
}

async function click(user, name, scope = screen) {
  const button = await scope.findByRole("button", { name });
  await waitFor(() => assert.equal(button.disabled, false));
  await user.click(button);
}

afterEach(() => {
  useKnowledgeCardStore.getState().resetTimers();
  useKnowledgeCardStore.setState(useKnowledgeCardStore.getInitialState(), true);
  useToastStore.setState(useToastStore.getInitialState(), true);
});

test("步骤图解按顺序展开细节，知识卡可折叠并查看各段引用", async () => {
  mockApi(
    defaultRoutes({
      ...bundle,
      sources: [source, sourceTwo],
      card: {
        ...bundle.card,
        diagram: {
          kind: "steps",
          title: "操作顺序",
          steps: [
            { label: "先选模式", summary: "设置快门优先", detail: "把模式拨盘调至 S。" },
            { label: "调整速度", summary: "用拨盘调节", detail: "" },
          ],
        },
      },
    }),
  );
  const user = renderCard();
  const diagram = within(await screen.findByRole("region", { name: "操作顺序" }));
  assert.equal(diagram.getAllByRole("listitem").length, 2);
  const first = diagram.getByRole("button", { name: /先选模式/ });
  assert.equal(first.getAttribute("aria-expanded"), "false");
  assert.equal(diagram.getByText("把模式拨盘调至 S。").hidden, true);
  await click(user, /先选模式/, diagram);
  assert.equal(first.getAttribute("aria-expanded"), "true");
  assert.equal(diagram.getByText("把模式拨盘调至 S。").hidden, false);
  assert.equal(diagram.getByRole("button", { name: /调整速度/ }).disabled, true);
  await click(user, "补充说明");
  assert.equal(
    screen.getByRole("button", { name: "补充说明" }).getAttribute("aria-expanded"),
    "true",
  );
  assert.ok(screen.getByText(supplement));
  await click(user, /相机手册.*等 2 处/);
  const sources = within(screen.getByRole("dialog", { name: "资料来源" }));
  assert.ok(sources.getByText(source.text));
  assert.ok(sources.getByRole("table"));
  await click(user, /课堂练习/, sources);
  assert.ok(sources.getByText(sourceTwo.text));
  assert.ok(sources.queryByRole("table") === null);
  await click(user, "关闭", sources);
  await click(user, oneLiner);
  assert.ok(screen.queryByRole("region", { name: "操作顺序" }) === null);
  await click(user, oneLiner);
  assert.ok(screen.getByRole("region", { name: "操作顺序" }));
  assert.ok(screen.getByText("手持时注意安全快门。"));
});

test("分组图解只展开当前选中的组，并能再次收起", async () => {
  mockApi(
    defaultRoutes({
      ...bundle,
      card: {
        ...bundle.card,
        diagram: {
          kind: "groups",
          title: "影响快门选择的因素",
          groups: [
            {
              label: "光线",
              items: [{ label: "弱光", summary: "延长曝光", detail: "暗处有时需要更慢的快门。" }],
            },
            {
              label: "运动",
              items: [{ label: "快速移动", summary: "缩短曝光", detail: "更快的快门冻结运动。" }],
            },
          ],
        },
      },
    }),
  );
  const user = renderCard();
  const diagram = within(await screen.findByRole("region", { name: "影响快门选择的因素" }));
  await click(user, /光线.*1 项/, diagram);
  await click(user, /弱光.*延长曝光/, diagram);
  assert.equal(diagram.getByText("暗处有时需要更慢的快门。").hidden, false);
  await click(user, /运动.*1 项/, diagram);
  assert.ok(diagram.queryByRole("button", { name: /弱光.*延长曝光/ }) === null);
  await click(user, /快速移动.*缩短曝光/, diagram);
  assert.equal(diagram.getByText("更快的快门冻结运动。").hidden, false);
  await click(user, /运动.*1 项/, diagram);
  assert.ok(diagram.queryByRole("button", { name: /快速移动.*缩短曝光/ }) === null);
});

test("不同对比维度替换各拍摄对象的说明，并重置已展开的细节", async () => {
  mockApi(
    defaultRoutes({
      ...bundle,
      card: {
        ...bundle.card,
        diagram: {
          kind: "comparison",
          title: "快门场景对比",
          dimensions: ["曝光", "拖影"],
          objects: [
            {
              label: "短曝光",
              values: [
                { summary: "进光较少", detail: "其他参数不变时会更暗。" },
                { summary: "冻结运动", detail: "适合拍摄静止瞬间。" },
              ],
            },
            { label: "长曝光", values: [{ summary: "进光较多", detail: "" }] },
          ],
        },
      },
    }),
  );
  const user = renderCard();
  const diagram = within(await screen.findByRole("region", { name: "快门场景对比" }));
  await click(user, /短曝光.*进光较少/, diagram);
  assert.equal(diagram.getByText("其他参数不变时会更暗。").hidden, false);
  await click(user, "拖影", diagram);
  assert.equal(diagram.getByRole("button", { name: "拖影" }).getAttribute("aria-pressed"), "true");
  assert.ok(diagram.queryByRole("button", { name: /长曝光/ }) === null);
  assert.equal(diagram.getByText("适合拍摄静止瞬间。").hidden, true);
  await click(user, /短曝光.*冻结运动/, diagram);
  assert.equal(diagram.getByText("适合拍摄静止瞬间。").hidden, false);
});

test("知识卡初次打开仅读取，读取和生成失败均可显式重试", async () => {
  let reads = 0;
  let generations = 0;
  mockApi({
    ...defaultRoutes(),
    [`GET ${root}`]: () =>
      ++reads === 1
        ? Response.json({ detail: "卡片暂不可读取" }, { status: 404 })
        : { ...bundle, status: "not_generated", card: null },
    [`POST ${root}/generate`]: () =>
      ++generations === 1
        ? { ...bundle, status: "failed", card: null, error_message: "知识卡暂未生成" }
        : bundle,
  });
  const user = renderCard();
  assert.ok(await screen.findByText("卡片暂不可读取"));
  await click(user, /^重试/);
  const generate = await screen.findByRole("button", { name: "生成知识卡" });
  assert.equal(generations, 0);
  assert.equal(generate.disabled, false);
  await click(user, "生成知识卡");
  assert.ok(await screen.findByText("知识卡暂未生成"));
  await click(user, /重试/);
  assert.ok(await screen.findByRole("button", { name: oneLiner }));
  assert.ok(screen.getByText(supplement));
  assert.equal(reads, 2);
  assert.equal(generations, 2);
});

test("翻卡记录辅助练习，失败对话可以原样重试并在确认后清除", async (context) => {
  context.mock.method(window, "matchMedia", (media) => ({
    matches: media === "(prefers-reduced-motion: reduce)",
    media,
    addEventListener() {},
    removeEventListener() {},
  }));
  const calls = [];
  const observations = [];
  let clears = 0;
  let resets = 0;
  const prompt = "怎么拍运动中的自行车？";
  const reply = "先尝试 1/500 秒。";
  const makeMessage = (seq, role, content) => ({
    seq,
    role,
    content,
    created_at: "2026-10-07T10:00:00Z",
  });
  mockApi({
    ...defaultRoutes(),
    "POST /api/v1/sessions/session-a/question-observation": async (request) => {
      observations.push(await request.json());
      return {};
    },
    "POST /api/v1/sessions/session-a/reset-question-timer": () => {
      resets++;
      return {};
    },
    [`GET ${root}/agent-activity`]: { activity: "web_search" },
    [`POST ${root}/chat`]: async (request) => {
      calls.push(await request.json());
      if (calls.length === 1) return Response.json({ detail: "答疑暂未发送" }, { status: 409 });
      return {
        revision: 2,
        messages: [makeMessage(1, "user", prompt), makeMessage(2, "ai", reply)],
        cleared_upto_seq: 0,
      };
    },
    [`POST ${root}/chat/clear`]: () => {
      clears++;
      return { cleared_upto_seq: 2 };
    },
  });
  render(
    h(
      MemoryRouter,
      null,
      h(QuestionFlipCard, {
        question: { question_id: "question-a", kp_id: kpId, kp_title: title },
        sessionId: "session-a",
        front: h("p", null, "课堂问题"),
        onQuestionSwipe: () => () => {},
      }),
    ),
  );
  const user = userEvent.setup();
  await click(user, "翻到知识卡");
  assert.ok(await screen.findByRole("button", { name: oneLiner }));
  await waitFor(() =>
    assert.deepEqual(observations, [
      { question_id: "question-a", assisted: false },
      { question_id: "question-a", assisted: true },
    ]),
  );
  const input = screen.getByRole("textbox");
  fireEvent.change(input, { target: { value: prompt } });
  await click(user, "发送");
  await waitFor(() => assert.equal(useToastStore.getState().message, "答疑暂未发送"));
  await waitFor(() => assert.equal(document.querySelectorAll(".kc-chat-msg.user").length, 0));
  assert.equal(input.value, prompt);
  await click(user, "发送");
  assert.ok(await screen.findByText(reply));
  assert.equal(input.value, "");
  assert.deepEqual(
    calls.map(({ message }) => message),
    [prompt, prompt],
  );
  await click(user, "清空对话");
  await click(user, "取消", within(screen.getByRole("alertdialog", { name: "清空对话" })));
  assert.equal(clears, 0);
  assert.ok(screen.getByText(reply));
  await click(user, "清空对话");
  await click(user, "清空", within(screen.getByRole("alertdialog", { name: "清空对话" })));
  await waitFor(() => assert.equal(Boolean(screen.queryByText(reply)), false));
  assert.equal(clears, 1);
  await act(async () => assert.equal(dispatchBackInterceptors(), true));
  assert.ok(await screen.findByRole("button", { name: "翻到知识卡" }));
  assert.equal(resets, 1);
});
