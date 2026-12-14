import "@/styles/ai-generated-notice.css";

/** Keep the provenance notice consistent wherever generated content is displayed. */
export default function AIGeneratedNotice({ className = "" }: { className?: string }) {
  return (
    <span className={`ai-generated-notice ${className}`.trim()} role="note">
      内容由AI生成
    </span>
  );
}
