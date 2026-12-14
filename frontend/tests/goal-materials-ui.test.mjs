import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import {
  fireEvent,
  mockApi,
  render,
  screen,
  userEvent,
  waitFor,
  within,
} from "./helpers/browser.mjs";

const { default: GoalMaterials } = await import("../src/pages/GoalMaterials.tsx");
const { useAuthStore } = await import("../src/stores/auth.ts");
const { useToastStore } = await import("../src/stores/toast.ts");

const root = "/api/v1/chat-attachments/edit/photography";
const block = {
  id: "aperture",
  kind: "text",
  title: "光圈与景深",
  text: "拍摄距离和焦距相同时，收小光圈通常会增加景深。",
  cells: [],
  formulas: {},
  origin: "第 1 页",
  kp_ids: ["depth-of-field"],
  target_names: [],
  status: "ready",
  issue: null,
  provenance: "source",
  source_ids: ["aperture"],
};
const attachment = {
  id: "handbook",
  filename: "摄影手册.pdf",
  file_type: "pdf",
  status: "ready",
  size_bytes: 1400,
  created_at: "2026-11-01T00:00:00Z",
  read_only: false,
  truncated: false,
};
const material = {
  id: "material-handbook",
  title: attachment.filename,
  attachment_id: attachment.id,
  file_type: "pdf",
  page_count: 1,
  revision: 2,
  published_revision: 2,
  published_selected: true,
  role: "primary",
  published_role: "primary",
  selected: true,
  status: "review",
  stage: "review",
  completed_units: 1,
  total_units: 1,
  block_count: 1,
  issue_count: 0,
  proposals: [],
  bindings: [block],
  blocks: [block],
  sources: [block],
};
const workspace = {
  id: "workspace",
  outline_id: "photography",
  title: "摄影入门",
  revision: 3,
  mode: "topic",
  published_mode: "topic",
  dirty: false,
  reviewed: true,
  materials: [material],
  knowledge_points: [
    { id: "depth-of-field", title: "景深", chapter_number: 1, targets: ["适用条件"] },
  ],
};

function login() {
  useAuthStore.getState().login("testing-token", "testing-refresh", {
    id: "learner",
    username: "learner",
    nickname: "学习者",
    level: 1,
  });
}

function AdjustmentDestination() {
  const { state } = useLocation();
  const reference = state?.materialReference;
  return h("main", null, h("h1", null, "调整目标"), reference && h("p", null, reference.text));
}

function renderMaterials() {
  render(
    h(
      MemoryRouter,
      { initialEntries: ["/outlines/photography/materials"] },
      h(
        Routes,
        null,
        h(Route, { path: "/outlines/:id/materials", element: h(GoalMaterials) }),
        h(Route, { path: "/outlines/:id", element: h("h1", null, "目标知识点") }),
        h(Route, { path: "/outlines/:id/knowledge-points", element: h(AdjustmentDestination) }),
      ),
    ),
  );
  return userEvent.setup();
}

function materialRoutes() {
  return {
    [`GET ${root}/files`]: [attachment],
    [`GET ${root}/materials`]: workspace,
    [`GET ${root}/materials/${material.id}`]: material,
  };
}

async function clickReady(user, name, scope = screen) {
  const button = await scope.findByRole("button", { name });
  await waitFor(() => assert.equal(button.disabled, false));
  await user.click(button);
}

afterEach(() => {
  useAuthStore.setState(useAuthStore.getInitialState());
  useToastStore.setState(useToastStore.getInitialState());
});

test("goal materials list the published file and reference an active block from the reader", async () => {
  login();
  mockApi(materialRoutes());
  const user = renderMaterials();
  assert.ok(await screen.findByRole("heading", { name: "摄影入门" }));
  assert.ok(await screen.findByText("1 份资料用于后续学习"));
  await clickReady(user, /摄影手册\.pdf/);
  assert.ok(screen.getByRole("dialog"));
  await clickReady(user, "阅读资料", within(screen.getByRole("dialog")));
  assert.ok(await screen.findByText(block.text));
  await clickReady(user, "引用这段提问", within(screen.getByRole("dialog")));
  assert.ok(await screen.findByRole("heading", { name: "调整目标" }));
  assert.ok(screen.getByText(`${block.origin} ${block.text}`));
  assert.ok(screen.queryByRole("dialog") === null);
});

test("switching content scope stages the change with the current revision and leaves it unpublished", async () => {
  login();
  let saved = workspace;
  let writes = 0;
  mockApi({
    ...materialRoutes(),
    [`GET ${root}/materials`]: () => saved,
    [`PATCH ${root}/materials/mode`]: async (request) => {
      writes++;
      assert.deepEqual(await request.json(), { revision: 3, mode: "materials" });
      saved = { ...saved, revision: 4, mode: "materials", dirty: true, reviewed: false };
      return saved;
    },
  });
  const user = renderMaterials();
  await clickReady(user, /内容范围/);
  const chooser = within(screen.getByRole("dialog", { name: "内容范围" }));
  assert.equal(
    chooser.getByRole("button", { name: "以资料为主，可补充解释" }).getAttribute("aria-pressed"),
    "true",
  );
  await clickReady(user, "仅限资料", chooser);
  assert.ok(await screen.findByRole("button", { name: /内容范围.*仅限资料/ }));
  assert.ok(screen.queryByRole("dialog", { name: "内容范围" }) === null);
  assert.ok(screen.getByText("有待应用的修改"));
  assert.equal(saved.published_mode, "topic");
  assert.equal(writes, 1);
});

test("adding a webpage retries a failed import and adopts the new document into the draft", async () => {
  login();
  const url = "https://example.org/photography";
  const webAttachment = {
    ...attachment,
    id: "exposure-link",
    filename: "曝光教程",
    file_type: "web",
    source_url: url,
  };
  const webMaterial = {
    ...material,
    id: "material-link",
    title: webAttachment.filename,
    attachment_id: webAttachment.id,
    file_type: "web",
    published_selected: false,
    published_revision: null,
  };
  let saved = workspace;
  let files = [attachment];
  let imports = 0;
  let adoptions = 0;
  mockApi({
    ...materialRoutes(),
    [`GET ${root}/files`]: () => files,
    [`GET ${root}/materials`]: () => saved,
    [`POST ${root}/links`]: async (request) => {
      imports++;
      assert.deepEqual(await request.json(), { url });
      if (imports === 1) return Response.json({ detail: "暂时未能读取网页" }, { status: 422 });
      files = [...files, webAttachment];
      return webAttachment;
    },
    [`POST ${root}/materials/adopt`]: async (request) => {
      adoptions++;
      assert.deepEqual(await request.json(), {
        revision: 3,
        mode: "topic",
        sources: [{ attachment_id: webAttachment.id, role: "reference" }],
      });
      saved = { ...saved, revision: 4, dirty: true, materials: [...saved.materials, webMaterial] };
      return saved;
    },
  });
  const user = renderMaterials();
  await clickReady(user, "添加资料");
  await clickReady(user, /添加网页/, within(screen.getByRole("dialog", { name: "添加资料" })));
  fireEvent.change(screen.getByLabelText("网页链接"), { target: { value: url } });
  const dialog = within(screen.getByRole("dialog", { name: "添加网页" }));
  await clickReady(user, /读取/, dialog);
  assert.ok(await dialog.findByText("暂时未能读取网页"));
  assert.equal(screen.getByLabelText("网页链接").value, url);
  assert.equal(adoptions, 0);
  await clickReady(user, /读取/, dialog);
  assert.ok(await screen.findByRole("button", { name: /曝光教程.*待确认/ }));
  assert.equal(imports, 2);
  assert.equal(adoptions, 1);
});

function materialDraft(current, onPatch) {
  let saved = current;
  let currentWorkspace = {
    ...workspace,
    materials: [saved],
    knowledge_points: [
      ...workspace.knowledge_points,
      { id: "exposure", title: "曝光", chapter_number: 1, targets: ["曝光三要素"] },
    ],
  };
  const detail = `${root}/materials/${material.id}`;
  mockApi({
    ...materialRoutes(),
    [`GET ${detail}`]: () => saved,
    [`GET ${root}/materials`]: () => currentWorkspace,
    [`PATCH ${detail}`]: async (request) => {
      const { revision, ...patch } = await request.json();
      assert.equal(revision, saved.revision);
      const failure = onPatch(patch);
      if (failure) return failure;
      saved = { ...saved, ...patch, revision: revision + 1 };
      currentWorkspace = {
        ...currentWorkspace,
        dirty: true,
        reviewed: false,
        revision: currentWorkspace.revision + 1,
        materials: [saved],
      };
      return saved;
    },
  });
  login();
  return renderMaterials();
}

async function openSettings(user, name = /摄影手册\.pdf/) {
  await clickReady(user, name);
  await clickReady(user, "使用设置");
}

function inDialog(name) {
  return within(screen.getByRole("dialog", { name }));
}

test("manual revision preserves text on a failed save and supports keeping or discarding later changes", async () => {
  const submitted = "收小光圈会增加景深。";
  let attempts = 0;
  const user = materialDraft(material, (patch) => {
    attempts++;
    assert.deepEqual(patch, { blocks: [{ ...block, text: submitted }] });
    if (attempts === 1) return Response.json({ detail: "修改暂未保存，请重试" }, { status: 409 });
  });
  await openSettings(user);
  await clickReady(user, "手动修订当前段落");
  await clickReady(user, "原文对照");
  assert.ok(screen.getByText(block.text));
  await clickReady(user, "返回", inDialog("原文"));
  const editor = screen.getByRole("textbox", { name: "正文" });
  await user.clear(editor);
  await user.type(editor, submitted);
  await clickReady(user, "加入调整方案");
  assert.match((await screen.findByRole("alert")).textContent, /修改暂未保存/);
  assert.equal(screen.getByRole("textbox", { name: "正文" }).value, submitted);
  await clickReady(user, "加入调整方案");
  assert.ok(await screen.findByRole("dialog", { name: "使用设置" }));
  assert.equal(attempts, 2);

  await clickReady(user, "手动修订当前段落");
  assert.equal(screen.getByRole("textbox", { name: "正文" }).value, submitted);
  fireEvent.change(screen.getByRole("textbox", { name: "标题" }), {
    target: { value: `${block.title}（修订中）` },
  });
  await clickReady(user, "返回", inDialog("修订内容"));
  let confirm = within(screen.getByRole("alertdialog", { name: "放弃这次修订？" }));
  await clickReady(user, "继续编辑", confirm);
  assert.equal(screen.getByRole("textbox", { name: "标题" }).value, `${block.title}（修订中）`);
  await clickReady(user, "撤销修改");
  assert.equal(screen.getByRole("textbox", { name: "标题" }).value, block.title);
  fireEvent.change(screen.getByRole("textbox", { name: "标题" }), {
    target: { value: `${block.title}（未保存）` },
  });
  await clickReady(user, "返回", inDialog("修订内容"));
  confirm = within(screen.getByRole("alertdialog", { name: "放弃这次修订？" }));
  await clickReady(user, "放弃修订", confirm);
  assert.ok(screen.getByRole("dialog", { name: "使用设置" }));
  assert.equal(attempts, 2);
});

test("spreadsheet revision edits selected numeric cells by keyboard and saves the intended table", async () => {
  const spreadsheet = {
    ...block,
    id: "table",
    kind: "table",
    title: "光圈曝光表",
    cells: [
      ["光圈", "曝光值"],
      ["2.0", "4"],
    ],
    formulas: { B2: "=A2*2" },
  };
  let writes = 0;
  const user = materialDraft({ ...material, blocks: [spreadsheet] }, (patch) => {
    writes++;
    assert.deepEqual(patch, {
      blocks: [
        {
          ...spreadsheet,
          cells: [
            ["光圈", "曝光值", "说明"],
            ["2.8", "4", ""],
          ],
        },
      ],
    });
  });
  await openSettings(user);
  await clickReady(user, "手动修订当前段落");
  assert.ok(screen.getByText("表格含公式，修改后请核对计算结果。"));
  await waitFor(() =>
    assert.equal(screen.getByRole("textbox", { name: "第 1 行第 1 列" }).disabled, false),
  );
  await user.click(screen.getByRole("textbox", { name: "第 1 行第 1 列" }));
  await user.keyboard("{ArrowDown}");
  const selected = screen.getByRole("textbox", { name: "第 2 行第 1 列" });
  assert.ok(document.activeElement === selected, "ArrowDown focuses the cell below");
  const formulaBar = screen.getByRole("textbox", { name: "当前单元格内容" });
  assert.equal(formulaBar.value, "2.0");
  assert.equal(formulaBar.inputMode, "decimal");
  await user.clear(formulaBar);
  await user.type(formulaBar, "2.8");
  assert.equal(selected.value, "2.8");
  await clickReady(user, "新增列");
  await user.type(screen.getByRole("textbox", { name: "第 1 行第 3 列" }), "说明");
  await clickReady(user, "新增行");
  await user.click(screen.getByRole("textbox", { name: "第 3 行第 3 列" }));
  await clickReady(user, "删除第 3 行");
  assert.ok(screen.queryByRole("textbox", { name: "第 3 行第 3 列" }) === null);
  await clickReady(user, "加入调整方案");
  assert.ok(await screen.findByRole("dialog", { name: "使用设置" }));
  assert.equal(writes, 1);
});

test("changing the scope and role respects published settings until the plan is applied", async () => {
  const writes = [];
  const user = materialDraft(material, (patch) => {
    writes.push(patch);
  });
  await openSettings(user);
  await clickReady(user, /适用知识点/);
  const scope = within(screen.getByRole("dialog", { name: "适用知识点" }));
  assert.equal(scope.getByRole("checkbox", { name: "景深" }).getAttribute("aria-checked"), "true");
  const exposure = scope.getByRole("checkbox", { name: "曝光" });
  await waitFor(() => assert.equal(exposure.disabled, false));
  await user.click(exposure);
  await clickReady(user, "曝光的考点", scope);
  assert.ok(scope.queryByRole("checkbox", { name: "曝光三要素" }) === null);
  await clickReady(user, "曝光的考点", scope);
  await user.click(scope.getByRole("checkbox", { name: "曝光三要素" }));
  await clickReady(user, "加入调整方案", scope);
  assert.deepEqual(writes, [
    {
      blocks: [{ ...block, kp_ids: ["depth-of-field", "exposure"], target_names: ["曝光三要素"] }],
    },
  ]);
  await clickReady(user, /资料用途/);
  const role = within(screen.getByRole("dialog", { name: "资料用途" }));
  assert.equal(role.getByRole("button", { name: "主要依据" }).getAttribute("aria-pressed"), "true");
  await clickReady(user, "补充参考", role);
  assert.ok(await screen.findByRole("button", { name: /资料用途.*补充参考/ }));
  await clickReady(user, "停止用于本目标");
  const stop = within(screen.getByRole("alertdialog", { name: "停止用于本目标？" }));
  await clickReady(user, "加入方案", stop);
  assert.ok(await screen.findByRole("button", { name: /摄影手册\.pdf.*将停止使用/ }));
  assert.deepEqual(writes.slice(1), [{ role: "reference" }, { selected: false }]);
});

test("flagged blocks show their reader context and can be excluded without dropping other content", async () => {
  const questionable = {
    ...block,
    id: "unclear",
    origin: "第 2 页",
    title: "需要核对的公式",
    text: "原文无法辨识的公式。",
    status: "needs_input",
    issue: "光圈计算的因子未能辨识",
  };
  let writes = 0;
  const user = materialDraft({ ...material, blocks: [block, questionable] }, (patch) => {
    writes++;
    assert.deepEqual(patch, { blocks: [block, { ...questionable, status: "excluded" }] });
  });
  await clickReady(user, /摄影手册\.pdf/);
  await clickReady(user, /1\s*处资料问题待处理/);
  await clickReady(user, "展开说明");
  assert.ok(screen.getByText(questionable.issue));
  await clickReady(user, "收起说明");
  await clickReady(user, "查看上下文");
  assert.ok(screen.getByText("此段内容待核对"));
  assert.ok(screen.getByRole("heading", { name: questionable.title }));
  await clickReady(user, "上一段");
  assert.ok(screen.getByRole("heading", { name: block.title }));
  await clickReady(user, "下一段");
  assert.ok(screen.getByRole("heading", { name: questionable.title }));
  assert.equal(screen.getByRole("button", { name: "下一段" }).disabled, true);
  await clickReady(user, "返回", inDialog("摄影手册"));
  await clickReady(user, "暂不采用这段");
  assert.ok(await screen.findByText("资料问题已处理"));
  assert.ok(screen.getByText("已暂不采用"));
  assert.equal(writes, 1);
  await clickReady(user, "完成处理");
  assert.ok(screen.getByRole("dialog", { name: "资料操作" }));
});

test("temporary attachments can read numbered sections, save a note, and require deletion confirmation", async () => {
  login();
  let files = [attachment];
  const temporary = {
    ...attachment,
    user_note: "原说明",
    sections: [
      { index: 2, label: "准备" },
      { index: 5, label: "练习" },
    ],
  };
  const path = `${root}/files/${attachment.id}`;
  let noteWrites = 0;
  let deletions = 0;
  mockApi({
    [`GET ${root}/files`]: () => files,
    [`GET ${root}/materials`]: { ...workspace, materials: [] },
    [`GET ${path}`]: () => temporary,
    [`GET ${path}/sections/2`]: { index: 2, title: "准备", text: "先检查镜头。" },
    [`GET ${path}/sections/5`]: { index: 5, title: "练习", text: "再改变焦距。" },
    [`PATCH ${path}/note`]: async (request) => {
      noteWrites++;
      assert.deepEqual(await request.json(), { note: "更新后的说明" });
      temporary.user_note = "更新后的说明";
      return temporary;
    },
    [`DELETE ${path}`]: () => {
      deletions++;
      files = [];
      return { ...temporary, status: "deleted" };
    },
  });
  const user = renderMaterials();
  await clickReady(user, /摄影手册\.pdf/);
  await clickReady(user, "阅读资料");
  assert.ok(await screen.findByText("先检查镜头。"));
  await clickReady(user, "下一段");
  assert.ok(await screen.findByText("再改变焦距。"));
  await clickReady(user, "返回", inDialog("摄影手册"));
  await clickReady(user, "使用设置");
  const note = screen.getByRole("textbox", { name: "补充说明" });
  assert.equal(note.value, "原说明");
  await user.clear(note);
  await user.type(note, " 更新后的说明 ");
  await clickReady(user, "保存说明");
  assert.equal(noteWrites, 1);
  await clickReady(user, "删除附件");
  let confirmation = within(screen.getByRole("alertdialog", { name: "删除附件？" }));
  await clickReady(user, "取消", confirmation);
  assert.equal(deletions, 0);
  await clickReady(user, "删除附件");
  confirmation = within(screen.getByRole("alertdialog", { name: "删除附件？" }));
  await clickReady(user, "删除", confirmation);
  await waitFor(() => assert.ok(screen.queryByRole("dialog", { name: "使用设置" }) === null));
  assert.equal(deletions, 1);
  assert.ok(screen.queryByRole("button", { name: /摄影手册\.pdf/ }) === null);
});

test("failed material processing can be retried and paused against the updated revision", async () => {
  login();
  let current = {
    ...material,
    published_revision: null,
    published_selected: false,
    status: "failed",
    error_message: "导入任务暂时不可用",
  };
  let retries = 0;
  let pauses = 0;
  const path = `${root}/materials/${material.id}`;
  mockApi({
    ...materialRoutes(),
    [`GET ${root}/materials`]: () => ({ ...workspace, materials: [current] }),
    [`GET ${path}`]: () => current,
    [`POST ${path}/retry`]: async (request) => {
      retries++;
      assert.deepEqual(await request.json(), { revision: 2 });
      current = { ...current, status: "processing", error_message: null, revision: 3 };
      return current;
    },
    [`POST ${path}/cancel`]: async (request) => {
      pauses++;
      assert.deepEqual(await request.json(), { revision: 3 });
      current = { ...current, status: "cancelled", revision: 4 };
      return current;
    },
  });
  const user = renderMaterials();
  assert.ok(await screen.findByText("导入任务暂时不可用"));
  await clickReady(user, "重新处理");
  assert.ok(await screen.findByRole("button", { name: /摄影手册\.pdf.*正在准备学习内容/ }));
  await clickReady(user, "暂停处理");
  assert.ok(await screen.findByText("处理已中断，已完成内容保留"));
  assert.ok(screen.getByRole("button", { name: "重新处理" }));
  assert.equal(retries, 1);
  assert.equal(pauses, 1);
});

test("an unreadable conversation attachment supports re-reading and offers adoption after success", async () => {
  login();
  let temporary = {
    ...attachment,
    status: "failed",
    error_message: "文件读取中断",
    sections: [],
  };
  let current = { ...workspace, materials: [] };
  let retries = 0;
  let adopted = 0;
  const path = `${root}/files/${attachment.id}`;
  mockApi({
    [`GET ${root}/files`]: () => [temporary],
    [`GET ${root}/materials`]: () => current,
    [`GET ${path}`]: () => temporary,
    [`POST ${path}/retry`]: () => {
      retries++;
      temporary = {
        ...temporary,
        status: "ready",
        error_message: null,
        digest: "焦距影响取景范围。",
      };
      return temporary;
    },
    [`POST ${root}/materials/adopt`]: async (request) => {
      adopted++;
      assert.deepEqual(await request.json(), {
        revision: 3,
        mode: "topic",
        sources: [{ attachment_id: attachment.id, role: "reference" }],
      });
      current = { ...current, revision: 4, dirty: true, materials: [material] };
      return current;
    },
  });
  const user = renderMaterials();
  await clickReady(user, /摄影手册\.pdf.*读取失败/);
  await clickReady(user, "阅读资料");
  assert.ok(screen.getByText("文件读取中断"));
  await clickReady(user, "重新读取");
  assert.ok(await screen.findByText("焦距影响取景范围。"));
  await clickReady(user, "返回", inDialog("摄影手册"));
  await clickReady(user, "使用设置");
  await clickReady(user, "用于目标学习");
  assert.ok(await screen.findByRole("heading", { name: "调整目标" }));
  assert.equal(retries, 1);
  assert.equal(adopted, 1);
});
