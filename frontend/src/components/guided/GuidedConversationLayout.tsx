import type { ReactNode } from "react";
import PageHeader from "@/components/PageHeader";
import PageLoading from "@/components/PageLoading";
import { ChatMaterialsButton } from "@/components/common/ChatAttachments";
import "@/styles/guided-outline.css";

interface Props {
  title: string;
  onBack: () => void;
  headerAction?: ReactNode;
  busy: boolean;
  error?: ReactNode;
  notice?: string | null;
  loading?: boolean;
  children?: ReactNode;
  footer?: ReactNode;
  overlays?: ReactNode;
}

/** 创建与创建后的续聊共用同一个聊天页面骨架。 */
export default function GuidedConversationLayout({
  title,
  onBack,
  headerAction,
  busy,
  error,
  notice,
  loading,
  children,
  footer,
  overlays,
}: Props) {
  return (
    <div className="page go-page mf-goal-conversation" data-guide-busy={busy || !!error}>
      <PageHeader
        title={title}
        onBack={onBack}
        extra={
          <div className="mf-header-actions">
            <ChatMaterialsButton />
            {headerAction}
          </div>
        }
      />
      {loading ? (
        <PageLoading message="正在打开对话…" tall />
      ) : (
        <>
          {error && (
            <div className="error-banner" role="alert">
              {error}
            </div>
          )}
          {notice && <div className="go-soft-notice">{notice}</div>}
          <div className="go-body">{children}</div>
          {footer}
        </>
      )}
      {overlays}
    </div>
  );
}
