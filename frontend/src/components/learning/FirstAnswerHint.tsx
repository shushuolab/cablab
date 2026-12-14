import GuideHint from "@/components/onboarding/GuideHint";
interface Props {
  isLastQuestion: boolean;
  group: string;
  enabled: boolean;
}
export default function FirstAnswerHint({ isLastQuestion, group, enabled }: Props) {
  return (
    <GuideHint
      id="next"
      title={isLastQuestion ? "今日小结" : "下一题"}
      target='[data-guide="next"]'
      group={group}
      priority={1}
      enabled={enabled}
    >
      {isLastQuestion ? "左滑或点右侧按钮，查看今日小结。" : "左滑或点右侧按钮，进入下一题。"}
    </GuideHint>
  );
}
