import { memo, type FC } from "react";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";
import rehypeKatex from "rehype-katex";
import "katex/dist/katex.min.css";

interface Props {
  content: string;
  className?: string;
  plainText?: boolean;
}

const MarkdownText: FC<Props> = ({ content, className, plainText = false }) => {
  return (
    <div
      className={`md-content${plainText ? " md-content-plain" : ""}${className ? ` ${className}` : ""}`}
    >
      {plainText ? (
        <p>{content}</p>
      ) : (
        <Markdown remarkPlugins={[remarkGfm, remarkMath]} rehypePlugins={[rehypeKatex]}>
          {content}
        </Markdown>
      )}
    </div>
  );
};

export default memo(MarkdownText);
