import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter } from "react-router-dom";
import { act, fireEvent, mockApi, render, screen, userEvent, waitFor } from "./helpers/browser.mjs";

const { AttachmentBatch, ChatAttachmentProvider, PendingAttachmentMessage } =
  await import("../src/components/common/ChatAttachments.tsx");
const { default: ChatInput } = await import("../src/components/common/ChatInput.tsx");
const { useAuthStore } = await import("../src/stores/auth.ts");
const { useToastStore } = await import("../src/stores/toast.ts");

const root = "/api/v1/chat-attachments/edit/photography";
const workspace = {
  id: "workspace",
  revision: 4,
  mode: "topic",
  materials: [],
  knowledge_points: [],
};
const textBlock = {
  id: "block-1",
  title: "光圈",
  kind: "text",
  text: "光圈值越小，进光越少。",
  cells: [],
  origin: "第 1 页",
  status: "ready",
};
const correctBlock = { ...textBlock, text: "光圈值越小，进光越多。" };
const material = {
  id: "material-1",
  title: "拍摄手册",
  file_type: "pdf",
  revision: 7,
  blocks: [textBlock],
};
const file = {
  id: "aperture",
  filename: "光圈.txt",
  size_bytes: 10,
  file_type: "txt",
  status: "ready",
  read_only: false,
  truncated: false,
};

function renderChat({ reference, onSend = () => {}, ...providerProps } = {}) {
  useAuthStore.getState().login("token", "refresh", { id: "learner" });
  return render(
    h(
      MemoryRouter,
      {
        initialEntries: [
          {
            pathname: "/outlines/photography/knowledge-points",
            state: { materialReference: reference },
          },
        ],
      },
      h(
        ChatAttachmentProvider,
        { scope: "edit", ownerId: "photography", ...providerProps },
        h(PendingAttachmentMessage),
        h(AttachmentBatch, { ids: [file.id, "gone"] }),
        h(ChatInput, { onSend, maxLength: 100 }),
      ),
    ),
  );
}

async function click(user, name) {
  const button = await screen.findByRole("button", { name });
  await waitFor(() => assert.equal(button.disabled, false));
  await user.click(button);
}

afterEach(() => {
  useAuthStore.setState(useAuthStore.getInitialState());
  useToastStore.setState(useToastStore.getInitialState());
});

test("the composer uses its one-line height when an empty draft has a wrapped placeholder", () => {
  const props = { onSend: () => {}, placeholder: "有疑问？和 AI 聊聊…" };
  const { rerender } = render(h(ChatInput, { ...props, value: "", disabled: true }));
  const input = screen.getByRole("textbox");
  assert.equal(input.style.height, "");

  Object.defineProperties(input, {
    scrollHeight: { get: () => (input.value ? 96 : 63) },
    offsetHeight: { value: 46 },
    clientHeight: { value: 44 },
  });
  rerender(h(ChatInput, { ...props, value: "第一行\n第二行" }));
  assert.equal(input.style.height, "98px");
  rerender(h(ChatInput, { ...props, value: "", disabled: true }));
  assert.equal(input.style.height, "");
});

test("an uploaded file appears in the message while AI is pending, and an idempotent batch is sent only for valid files", async () => {
  let uploaded = false;
  let notifications = 0;
  let finishReply;
  const reply = new Promise((resolve) => (finishReply = resolve));
  const busy = [];
  const conversations = [];
  mockApi({
    [`GET ${root}/files`]: () => (uploaded ? [file] : []),
    [`GET ${root}/materials`]: workspace,
    [`POST ${root}/files`]: async (request) => {
      const data = await request.formData();
      assert.deepEqual([...data.keys()], ["file"]);
      const selected = data.get("file");
      assert.equal(selected.name, "光圈.txt");
      assert.equal(await selected.text(), "光圈练习");
      uploaded = true;
      return file;
    },
    [`POST ${root}/notify`]: async (request) => {
      notifications++;
      const body = await request.json();
      assert.match(body.batch_id, /^[a-f0-9-]{36}$/i);
      assert.deepEqual(body.file_ids, [file.id]);
      assert.equal(body.position_seconds, 21);
      return reply;
    },
  });
  const ui = renderChat({
    onBusyChange: (value) => busy.push(value),
    onConversation: (value) => conversations.push(value),
    positionSeconds: () => 21,
  });
  const user = userEvent.setup();
  await click(user, "添加资料");
  await click(user, /上传文件/);
  fireEvent.change(ui.container.querySelector('input[type="file"]'), {
    target: {
      files: [
        new File(["bad"], "不支持.exe"),
        new File([], "空.txt"),
        new File(["光圈练习"], file.filename, { type: "text/plain" }),
      ],
    },
  });
  assert.ok(await screen.findByText("上传了 1 个文件"));
  await waitFor(() => assert.equal(notifications, 1));
  assert.equal(screen.getByRole("button", { name: "添加资料" }).disabled, true);
  assert.deepEqual(busy, [true]);
  assert.deepEqual(conversations, []);
  assert.match(useToastStore.getState().message, /空文件/);
  await act(async () => finishReply({ files: [file], conversation: { answer: "附件已读取" } }));
  await waitFor(() => assert.deepEqual(busy, [true, false]));
  assert.deepEqual(conversations, [{ answer: "附件已读取" }]);
  assert.ok(screen.queryByText("上传了 1 个文件") === null);
  assert.ok(screen.getByText("附件不可用"));
  assert.ok(screen.getByRole("button", { name: /光圈\.txt.*仅当前对话/ }));
});

test("an oversized quote must be shortened before the composer sends the edited text exactly once", async () => {
  const sent = [];
  mockApi({ [`GET ${root}/files`]: [], [`GET ${root}/materials`]: workspace });
  renderChat({
    reference: {
      materialId: material.id,
      title: material.title,
      text: "过长的引用".repeat(30),
      blockIds: [textBlock.id],
      intent: "discuss",
    },
    onSend: (message) => sent.push(message),
  });
  const user = userEvent.setup();
  assert.match((await screen.findByRole("alert")).textContent, /引用内容过长/);
  await click(user, "查看引用");
  assert.equal(screen.getByRole("button", { name: "使用这段引用" }).disabled, true);
  fireEvent.change(screen.getByRole("textbox", { name: "引用内容" }), {
    target: { value: " 光圈与曝光的关系 " },
  });
  await click(user, "使用这段引用");
  const prompt = await screen.findByPlaceholderText("你想了解这段的什么？");
  fireEvent.change(prompt, { target: { value: "请解释" } });
  await click(user, "发送");
  await waitFor(() => assert.deepEqual(sent, ["关于《拍摄手册》：\n光圈与曝光的关系\n\n请解释"]));
  assert.ok(screen.queryByRole("alert") === null);
  assert.ok(screen.queryByRole("button", { name: "取消引用资料" }) === null);
});

test("a lost revision response reads back the same request, previews changes and stages the latest revision", async () => {
  const sent = [];
  let posted;
  let writes = 0;
  let recovered = 0;
  let body;
  const handlers = {
    [`GET ${root}/files`]: [],
    [`GET ${root}/materials`]: () => ({ ...workspace, dirty: writes > 0 }),
    [`GET ${root}/materials/${material.id}`]: () => ({ ...material, revision: recovered ? 8 : 7 }),
    [`POST ${root}/materials/${material.id}/chat`]: async (request) => {
      assert.equal(posted, undefined, "one supplier request is enough");
      posted = await request.json();
      assert.equal(posted.revision, 7);
      assert.deepEqual(posted.block_ids, [textBlock.id]);
      assert.equal(posted.message, "请更正进光方向");
      assert.match(posted.request_id, /^[a-f0-9-]{36}$/i);
      const result = {
        id: posted.request_id,
        status: "ready",
        response: "已核对光圈说明。",
        blocks: [
          correctBlock,
          { ...textBlock, id: "excluded", title: "旧解释", status: "excluded" },
          { ...textBlock, id: "new", title: "补充", text: "**补充示例**" },
        ],
      };
      handlers[`GET ${root}/materials/${material.id}/suggestions/${posted.request_id}`] = () => {
        recovered++;
        return result;
      };
      handlers[`POST ${root}/materials/${material.id}/suggestions/${posted.request_id}/accept`] =
        async (accept) => {
          writes++;
          body = await accept.json();
          return { ...material, blocks: result.blocks };
        };
      return Response.json({ detail: "响应超时" }, { status: 503 });
    },
  };
  mockApi(handlers);
  renderChat({
    reference: {
      materialId: material.id,
      title: material.title,
      text: textBlock.text,
      blockIds: [textBlock.id],
      intent: "revise",
    },
    onSend: (message) => sent.push(message),
  });
  const user = userEvent.setup();
  const prompt = await screen.findByPlaceholderText("描述需要修订的内容…");
  fireEvent.change(prompt, { target: { value: "请更正进光方向" } });
  await click(user, "发送");
  assert.ok(await screen.findByRole("dialog", { name: "修订预览" }));
  assert.ok(screen.getByText("已核对光圈说明。"));
  assert.ok(screen.getByText("暂不采用此段，原文保留。"));
  assert.ok(screen.getByText("补充示例"));
  assert.equal(document.querySelector(".material-diff-after mark")?.textContent, "多");
  assert.deepEqual(sent, []);
  assert.ok(recovered >= 1, "the original request ID was used to read the result");
  assert.equal(writes, 0);
  await click(user, "加入调整方案");
  await waitFor(() => assert.ok(screen.queryByRole("dialog", { name: "修订预览" }) === null));
  assert.equal(writes, 1);
  assert.deepEqual(body, { revision: 8 });
  assert.ok(screen.queryByLabelText("资料修订状态") === null);
});

test("guided chat adopts only eligible files and uses the current workspace revision", async () => {
  const guided = "/api/v1/chat-attachments/guided/photography";
  const pendingFiles = [
    file,
    { ...file, id: "preview", filename: "截取资料.pdf", truncated: true },
    { ...file, id: "failed", filename: "无法读取.txt", status: "failed" },
  ];
  let current = workspace;
  const adopted = [];
  mockApi({
    [`GET ${guided}/files`]: pendingFiles,
    [`GET ${guided}/materials`]: () => current,
    [`POST ${guided}/materials/adopt`]: async (request) => {
      const body = await request.json();
      adopted.push(body);
      assert.deepEqual(body, {
        revision: 4,
        mode: "topic",
        sources: [{ attachment_id: file.id, role: "primary" }],
      });
      current = {
        ...current,
        revision: 5,
        materials: [
          { ...material, attachment_id: file.id, selected: true, published_selected: false },
        ],
      };
      return current;
    },
  });
  render(
    h(
      MemoryRouter,
      null,
      h(
        ChatAttachmentProvider,
        { scope: "guided", ownerId: "photography" },
        h(AttachmentBatch, { ids: pendingFiles.map((item) => item.id) }),
      ),
    ),
  );
  assert.ok(await screen.findByRole("button", { name: /光圈\.txt.*待确认用于本目标/ }));
  assert.ok(await screen.findByRole("button", { name: /截取资料\.pdf.*待用于本目标/ }));
  assert.ok(await screen.findByRole("button", { name: /无法读取\.txt.*读取失败/ }));
  assert.equal(adopted.length, 1);
});

test("a pending AI revision can move to background and a server conflict starts a fresh versioned request", async () => {
  const base = `${root}/materials/${material.id}`;
  let releaseFirst;
  const delayedConflict = new Promise((resolve) => (releaseFirst = resolve));
  const attempts = [];
  const handlers = {
    [`GET ${root}/files`]: [],
    [`GET ${root}/materials`]: workspace,
    [`GET ${base}`]: () => ({ ...material, revision: attempts.length ? 8 : 7 }),
    [`POST ${base}/chat`]: async (request) => {
      const data = await request.json();
      attempts.push(data);
      handlers[`GET ${base}/suggestions/${data.request_id}`] = () =>
        Response.json({ detail: "未找到修订" }, { status: 404 });
      if (attempts.length === 1) return delayedConflict;
      return { id: data.request_id, status: "ready", response: "修订可用", blocks: [correctBlock] };
    },
  };
  mockApi(handlers);
  renderChat({
    reference: {
      materialId: material.id,
      title: material.title,
      text: textBlock.text,
      blockIds: [textBlock.id],
      intent: "revise",
    },
  });
  const user = userEvent.setup();
  fireEvent.change(await screen.findByPlaceholderText("描述需要修订的内容…"), {
    target: { value: "检查曝光说明" },
  });
  await click(user, "发送");
  await waitFor(() => assert.equal(attempts.length, 1));
  await click(user, "稍后查看");
  assert.ok(screen.getByText("正在后台处理，可以继续对话"));
  assert.equal(screen.getByRole("textbox").disabled, false);
  await act(async () => releaseFirst(Response.json({ detail: "资料版本已更新" }, { status: 409 })));
  assert.ok(await screen.findByText("修订暂未完成"));
  assert.match(screen.getByRole("alert").textContent, /资料版本已更新/);
  await click(user, "重试");
  assert.ok(await screen.findByRole("dialog", { name: "修订预览" }));
  assert.equal(attempts.length, 2);
  assert.notEqual(attempts[0].request_id, attempts[1].request_id);
  assert.deepEqual(
    attempts.map(({ revision, message }) => [revision, message]),
    [
      [7, "检查曝光说明"],
      [8, "检查曝光说明"],
    ],
  );
  await click(user, "暂不采用");
  assert.ok(screen.queryByLabelText("资料修订状态") === null);
  assert.ok(screen.queryByRole("dialog") === null);
});
