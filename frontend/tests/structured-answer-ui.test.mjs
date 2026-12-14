import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { render, screen, userEvent, within } from "./helpers/browser.mjs";

const { default: InteractiveAnswer } =
  await import("../src/components/learning/InteractiveAnswer.tsx");
const { saveQuestionDraft } = await import("../src/utils/questionAnswers.ts");

const sequence = {
  question_id: "sequence",
  type: "sequence",
  content: {
    items: [
      { id: "gather", text: "收集资料" },
      { id: "sort", text: "整理资料" },
      { id: "report", text: "汇报结果" },
    ],
  },
};
const correction = {
  question_id: "correction",
  type: "locate_correct",
  content: {
    segments: [
      { id: "a", text: "两者相关" },
      { id: "b", text: "两者一定有因果关系" },
    ],
    corrections: [
      { id: "x", text: "还需验证因果" },
      { id: "y", text: "无需进一步验证" },
    ],
  },
};
const classification = {
  question_id: "classification",
  type: "classification",
  content: {
    items: [
      { id: "duration", text: "光照时长" },
      { id: "height", text: "植株高度" },
    ],
    categories: [
      { id: "input", text: "自变量" },
      { id: "output", text: "因变量" },
    ],
  },
};
const answerProps = { sessionId: "practice", userId: "learner", disabled: false };
const button = (name) => screen.getByRole("button", { name });

test("sequence keeps a partial draft on revisit and resets before submitting the final order", async () => {
  const submissions = [];
  const props = {
    ...answerProps,
    question: sequence,
    onSubmit: (answer) => submissions.push(answer),
  };
  const first = render(h(InteractiveAnswer, props));
  const user = userEvent.setup();
  assert.equal(button("提交答案").disabled, true);
  await user.click(button("整理资料"));
  await user.click(button("汇报结果"));
  first.unmount();
  const restored = render(h(InteractiveAnswer, props));
  assert.ok(button("移除整理资料"));
  assert.ok(button("移除汇报结果"));
  await user.click(button("移除整理资料"));
  assert.ok(screen.queryByRole("button", { name: "移除整理资料" }) === null);
  await user.click(button("重排"));
  await user.click(button("收集资料"));
  await user.click(button("整理资料"));
  await user.click(button("汇报结果"));
  await user.click(button("提交答案"));
  assert.deepEqual(submissions, [["gather", "sort", "report"]]);
  restored.unmount();
  render(h(InteractiveAnswer, { ...props, userId: "different-learner" }));
  assert.equal(button("提交答案").disabled, true);
  assert.ok(button("收集资料"));
});

test("corrections appear after locating a sentence and reset only when the sentence changes", async () => {
  const submissions = [];
  const props = {
    ...answerProps,
    question: correction,
    onSubmit: (answer) => submissions.push(answer),
  };
  const first = render(h(InteractiveAnswer, props));
  const user = userEvent.setup();
  assert.equal(screen.queryByRole("group", { name: "选择修正方式" }), null);
  assert.equal(screen.queryByText("如何修正这句话？"), null);
  for (const option of correction.content.corrections)
    assert.equal(screen.queryByText(option.text), null);
  assert.equal(button("提交答案").disabled, true);
  await user.click(button("两者相关"));
  assert.equal(button("还需验证因果").disabled, false);
  assert.equal(button("提交答案").disabled, true);
  await user.click(button("无需进一步验证"));
  await user.dblClick(button("两者相关"));
  first.unmount();
  const restored = render(h(InteractiveAnswer, props));
  assert.equal(button("两者相关").getAttribute("aria-pressed"), "true");
  assert.equal(button("无需进一步验证").getAttribute("aria-pressed"), "true");
  assert.equal(button("提交答案").disabled, false);
  await user.click(button("两者一定有因果关系"));
  restored.unmount();
  const view = render(h(InteractiveAnswer, props));
  assert.equal(button("两者一定有因果关系").getAttribute("aria-pressed"), "true");
  assert.equal(button("提交答案").disabled, true);
  assert.equal(button("无需进一步验证").getAttribute("aria-pressed"), "false");
  await user.click(button("还需验证因果"));
  await user.click(button("提交答案"));
  assert.deepEqual(submissions, [{ segment_id: "b", option_id: "x" }]);
  view.rerender(
    h(InteractiveAnswer, {
      ...props,
      reveal: {
        answer: { segment_id: "a", option_id: "y" },
        standard: { segment_id: "b", option_id: "x" },
      },
    }),
  );
  assert.equal(screen.queryByRole("button"), null);
  for (const [group, correct, wrong] of [
    ["问题原句", "两者一定有因果关系", "两者相关"],
    ["修正方式", "还需验证因果", "无需进一步验证"],
  ]) {
    const choices = within(screen.getByRole("region", { name: group }));
    assert.ok(
      choices.getByRole("img", { name: "正确答案" }).parentElement.textContent.includes(correct),
    );
    assert.ok(
      choices.getByRole("img", { name: "你的错选" }).parentElement.textContent.includes(wrong),
    );
  }
});

test("classification moves and removes entries before submitting every assignment", async () => {
  const submissions = [];
  render(
    h(InteractiveAnswer, {
      ...answerProps,
      question: classification,
      onSubmit: (answer) => submissions.push(answer),
    }),
  );
  const user = userEvent.setup();
  assert.equal(button("放入自变量").disabled, true);
  await user.click(button("光照时长"));
  await user.click(button("放入因变量"));
  await user.click(button("重新归类光照时长"));
  await user.click(button("放入自变量"));
  await user.click(button("植株高度"));
  await user.click(button("放入因变量"));
  assert.ok(screen.getByText("全部归类完成，可继续调整"));
  await user.click(button("移除植株高度"));
  assert.equal(button("提交答案").disabled, true);
  await user.click(button("植株高度"));
  await user.click(button("放入因变量"));
  await user.click(button("提交答案"));
  assert.deepEqual(submissions, [{ duration: "input", height: "output" }]);
});

for (const answer of [null, "", {}]) {
  test(`classification always reveals the correct groups after giving up (${JSON.stringify(answer)})`, async () => {
    saveQuestionDraft("learner", "practice", classification.question_id, {
      duration: "output",
      height: "input",
    });
    let submissions = 0;
    const { container } = render(
      h(InteractiveAnswer, {
        ...answerProps,
        question: classification,
        reveal: { answer, standard: { duration: "input", height: "output" } },
        onSubmit: () => submissions++,
      }),
    );
    assert.ok(screen.getByRole("heading", { name: "正确归类" }));
    assert.equal(screen.queryByText("不知道"), null);
    assert.equal(screen.queryByText("未作答"), null);
    for (const [name, label] of [
      ["自变量", "光照时长"],
      ["因变量", "植株高度"],
    ]) {
      const group = within(screen.getByRole("region", { name }));
      assert.ok(group.getByText(label));
      assert.ok(group.getByRole("img", { name: "正确答案" }));
    }
    assert.equal(screen.queryByRole("img", { name: "你的错选" }), null);
    assert.equal(screen.queryByText("未归类"), null);
    assert.equal(container.querySelector("button"), null);
    await userEvent.setup().click(screen.getByText("光照时长"));
    assert.equal(submissions, 0);
  });
}

test("wrong and partial classification answers show the correct groups alongside the original assignment", () => {
  const { container, rerender } = render(
    h(InteractiveAnswer, {
      ...answerProps,
      question: classification,
      reveal: { answer: { duration: "output" }, standard: { duration: "input", height: "output" } },
    }),
  );
  const group = (name) => within(screen.getByRole("region", { name }));
  assert.ok(group("自变量").getByText("光照时长"));
  assert.ok(group("自变量").getByText("你的归类：因变量"));
  assert.ok(group("自变量").getByRole("img", { name: "你的错选" }));
  assert.ok(group("因变量").getByText("未归类"));
  assert.equal(container.querySelectorAll("li").length, 2);
  rerender(
    h(InteractiveAnswer, {
      ...answerProps,
      question: classification,
      reveal: {
        answer: { duration: "deleted-category", height: "output" },
        standard: { duration: "input", height: "output" },
      },
    }),
  );
  assert.ok(group("自变量").getByText("未归类"));
  assert.ok(group("因变量").getByText("植株高度"));
  assert.equal(screen.queryByRole("img", { name: "你的错选" }), null);
});

test("a correct classification answer shows the correct groups and marks the original answer as correct", () => {
  const { container } = render(
    h(InteractiveAnswer, {
      ...answerProps,
      question: classification,
      reveal: {
        answer: { duration: "input", height: "output" },
        standard: { duration: "input", height: "output" },
      },
    }),
  );
  assert.equal(screen.getAllByRole("img", { name: "正确答案" }).length, 2);
  assert.equal(screen.queryByRole("img", { name: "你的错选" }), null);
  assert.equal(container.querySelector(".qi-review-missing,.qi-unassigned"), null);
});

test("giving up classification clears editing feedback when the correct groups are revealed", async () => {
  const props = { ...answerProps, question: classification };
  const { container, rerender } = render(h(InteractiveAnswer, props));
  await userEvent.setup().click(button("光照时长"));
  assert.equal(container.querySelectorAll(".qi-category.accepting").length, 2);
  rerender(
    h(InteractiveAnswer, {
      ...props,
      reveal: { answer: null, standard: { duration: "input", height: "output" } },
    }),
  );
  assert.equal(container.querySelector(".accepting,.selected,.qi-selection,button"), null);
  assert.equal(screen.getAllByRole("listitem").length, 2);
});

test("sequence review always follows the solution; only actual misplaced answers get error marks", () => {
  const standard = ["sort", "gather", "report"];
  const review = (answer) =>
    h(InteractiveAnswer, { ...answerProps, question: sequence, reveal: { standard, answer } });
  saveQuestionDraft("learner", "practice", sequence.question_id, ["report"]);
  const view = render(review(null));
  for (const answer of [null, "", [], standard, ["gather", "sort", "report"]]) {
    view.rerender(review(answer));
    assert.ok(screen.getByRole("heading", { name: "正确顺序" }));
    const rows = screen.getAllByRole("listitem");
    assert.deepEqual(
      rows.map(
        (row) => within(row).getByRole("img", { name: "正确答案" }).nextElementSibling.textContent,
      ),
      ["整理资料", "收集资料", "汇报结果"],
    );
    const mistakes = screen.queryAllByRole("img", { name: "你的错选" });
    if (Array.isArray(answer) && answer[0] === "gather") {
      assert.equal(mistakes.length, 2);
      assert.ok(within(rows[0]).getByText("你选了：收集资料"));
      assert.ok(within(rows[1]).getByText("你选了：整理资料"));
    } else {
      assert.equal(mistakes.length, 0);
    }
    assert.equal(screen.queryByText(/未作答|未排列/), null);
    assert.equal(screen.queryByRole("button"), null);
  }
});
