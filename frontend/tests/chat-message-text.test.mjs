import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { render } from "./helpers/browser.mjs";

const { default: MarkdownText } = await import("../src/components/MarkdownText.tsx");

for (const content of [
  ">>>的意思是？",
  "> 第一个条件\n\n# 第二个条件\n  保留缩进和换行",
  "*乘号*、_下划线_、`代码` 和 $变量$ 都是我输入的原文",
  "<script>alert('hello')</script> & <img src=x onerror=alert(1)>",
]) {
  test(`user text preserves the literal message: ${content}`, () => {
    const { container } = render(h(MarkdownText, { content, plainText: true }));
    const text = container.querySelector(".md-content-plain");
    assert.equal(text.textContent, content);
    assert.equal(text.children.length, 1);
    assert.equal(text.firstElementChild.tagName, "P");
    assert.equal(text.querySelector("blockquote,h1,code,em,strong,script,img,.katex"), null);
  });
}

test("AI text retains Markdown headings, quotes, code and emphasis", () => {
  const { container } = render(
    h(MarkdownText, { content: "# 运算符\n\n> 引用说明\n\n**右移**使用 `>>>`。" }),
  );
  assert.equal(container.querySelector("h1").textContent, "运算符");
  assert.equal(container.querySelector("blockquote").textContent.trim(), "引用说明");
  assert.equal(container.querySelector("strong").textContent, "右移");
  assert.equal(container.querySelector("code").textContent, ">>>");
  assert.equal(container.querySelector(".md-content-plain"), null);
});
