import assert from "node:assert/strict";
import { afterEach, beforeEach, test } from "node:test";
import { mockApi, waitFor } from "./helpers/browser.mjs";

const { useKnowledgeCardStore } = await import("../src/stores/knowledgeCard.ts");
const { useToastStore } = await import("../src/stores/toast.ts");

const store = () => useKnowledgeCardStore.getState();
const kp = "exposure";
const path = `/api/v1/knowledge-cards/${kp}`;
const entry = () => store().byKp[kp];
const originalCard = { one_liner: "曝光决定画面的明暗", key_terms: [], sections: [] };
const card = {
  kp_id: kp,
  revision: 1,
  status: "ready",
  card: originalCard,
  error_message: null,
  conversation: null,
};

beforeEach(() => {
  useKnowledgeCardStore.setState(useKnowledgeCardStore.getInitialState(), true);
  useToastStore.setState(useToastStore.getInitialState(), true);
});
afterEach(() => store().resetTimers());

test("后台生成遇到抖动时继续读进度，长时间准备降频，完成后关闭轮询", async (context) => {
  const interval = 17;
  let poll;
  let timerActive = false;
  context.mock.method(window, "setInterval", (tick, milliseconds) => {
    assert.equal(milliseconds, 2_000);
    assert.equal(timerActive, false);
    poll = tick;
    timerActive = true;
    return interval;
  });
  context.mock.method(window, "clearInterval", (timer) => {
    assert.equal(timer, interval);
    timerActive = false;
  });
  let clock = 1_000_000;
  context.mock.method(Date, "now", () => clock);
  const pending = Promise.withResolvers();
  const completed = Promise.withResolvers();
  let reads = 0;
  const generating = { ...card, card: null, status: "generating" };
  mockApi({
    [`GET ${path}`]: () => {
      switch (++reads) {
        case 1:
          return generating;
        case 2:
          return pending.promise;
        case 3:
          return completed.promise;
        default:
          assert.fail(`unexpected poll ${reads}`);
      }
    },
  });

  await store().prefetch(kp);
  assert.equal(entry().bundle.status, "generating");
  clock += 181_000;
  poll();
  await waitFor(() => assert.equal(reads, 2));
  poll();
  assert.equal(reads, 2);
  pending.resolve(Response.json({ detail: "暂未读取到进度" }, { status: 503 }));
  // Let the failed read settle before invoking the next virtual scheduling tick.
  await new Promise((resolve) => setImmediate(resolve));
  clock += 2_000;
  poll();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(reads, 2);
  assert.equal(entry().bundle.status, "generating");
  assert.equal(entry().error, null);

  clock += 4_000;
  poll();
  await waitFor(() => assert.equal(reads, 3));
  completed.resolve(card);
  await waitFor(() => assert.equal(entry().bundle.status, "ready"));
  assert.equal(timerActive, false);
  await store().prefetch(kp);
  assert.equal(reads, 3);
});

test("答疑失败回退临时消息，重发后采用服务端权威消息和新版卡片", async () => {
  const question = "快门优先时怎样调整曝光？";
  const answer = "保持快门速度，先调整光圈，再检查感光度。";
  const previous = { seq: 5, role: "ai", content: "已保存的对话" };
  const revision = { ...originalCard, key_reminder: "检查高光是否过曝" };
  const deferred = Promise.withResolvers();
  const requestIds = [];
  mockApi({
    [`GET ${path}`]: {
      ...card,
      conversation: { messages: [previous], cleared_upto_seq: 4 },
    },
    [`POST ${path}/chat`]: async (request) => {
      const body = await request.json();
      assert.equal(body.message, question);
      assert.match(body.request_id, /^[a-f0-9-]{36}$/);
      requestIds.push(body.request_id);
      if (requestIds.length === 1) return deferred.promise;
      return {
        card: revision,
        revision: 2,
        messages: [
          previous,
          { seq: 6, role: "user", content: question },
          { seq: 7, role: "ai", content: answer },
        ],
        cleared_upto_seq: 4,
        sources: [{ reference: "source-1", title: "摄影手册" }],
      };
    },
  });
  await store().prefetch(kp);
  const request = store().sendChat(kp, question);
  assert.equal(entry().chatLoading, true);
  assert.deepEqual(
    entry().bundle.conversation.messages.map((message) => message.content),
    [previous.content, question],
  );
  await store().sendChat(kp, "连点产生的重复请求");
  deferred.resolve(Response.json({ detail: "本次答疑未保存" }, { status: 409 }));
  await assert.rejects(request, /本次答疑未保存/);
  assert.deepEqual(entry().bundle.conversation, { messages: [previous], cleared_upto_seq: 4 });
  assert.equal(entry().chatLoading, false);
  assert.match(useToastStore.getState().message, /本次答疑未保存/);

  await store().sendChat(kp, question);
  assert.equal(new Set(requestIds).size, 2);
  assert.equal(entry().bundle.revision, 2);
  assert.equal(entry().bundle.card.key_reminder, revision.key_reminder);
  assert.equal(entry().bundle.sources[0].reference, "source-1");
  assert.deepEqual(
    entry().bundle.conversation.messages.map((message) => message.seq),
    [5, 6, 7],
  );
});

test("清空答疑失败时保留历史，成功时按水位保留更晚的消息", async () => {
  const messages = [
    { seq: 4, role: "user", content: "较旧的问题" },
    { seq: 7, role: "ai", content: "最近的答复" },
  ];
  let clearing = 0;
  mockApi({
    [`GET ${path}`]: { ...card, conversation: { messages, cleared_upto_seq: 3 } },
    [`POST ${path}/chat/clear`]: () => {
      if (++clearing === 1) return Response.json({ detail: "清空未完成" }, { status: 409 });
      return { cleared_upto_seq: 4 };
    },
  });
  await store().clearChat("missing");
  assert.equal(clearing, 0);
  await store().prefetch(kp);
  await store().clearChat(kp);
  assert.equal(useToastStore.getState().message, "清空未完成");
  assert.deepEqual(entry().bundle.conversation.messages, messages);
  await store().clearChat(kp);
  assert.deepEqual(entry().bundle.conversation, { messages: [messages[1]], cleared_upto_seq: 4 });
  assert.equal(entry().bundle.card.one_liner, originalCard.one_liner);
});
