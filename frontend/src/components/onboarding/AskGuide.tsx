import GuideHint from "./GuideHint";
export default function AskGuide({
  ready,
  entered,
  group,
}: {
  ready: boolean;
  entered: boolean;
  group?: string;
}) {
  return (
    <>
      <GuideHint
        id="ask"
        title="问一问"
        target='[data-guide="ask"]'
        enabled={ready && !entered}
        group={group}
        priority={30}
        spotlight
      >
        对答案、解析或判分有疑问，可以在这里继续追问。
      </GuideHint>
      <GuideHint id="ask-requirements" title="出题要求" enabled={ready && entered}>
        你提出的出题要求，会整理后用于这个知识点的后续出题。
      </GuideHint>
    </>
  );
}
