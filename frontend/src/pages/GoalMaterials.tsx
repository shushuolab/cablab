import { useNavigate, useParams } from "react-router-dom";
import PageHeader from "@/components/PageHeader";
import PressButton from "@/components/ui/PressButton";
import UIIcon from "@/components/ui/UIIcon";
import LearningMaterials from "@/components/common/LearningMaterials";
import { ChatAttachmentProvider } from "@/components/common/ChatAttachments";
import { useChatAttachments } from "@/components/common/chatAttachmentContext";
import "@/styles/material-flow.css";

function GoalMaterialContent({ id }: { id: string }) {
  const controller = useChatAttachments()!;
  const navigate = useNavigate();
  return (
    <div className="page mf-goal-page">
      <PageHeader
        title={controller.workspace?.title || "学习资料"}
        extra={
          <PressButton
            className="mf-header-action"
            aria-label="调整目标"
            onClick={() => navigate(`/outlines/${id}/knowledge-points`)}
          >
            <UIIcon name="chat" />
          </PressButton>
        }
      />
      <nav className="mf-goal-tabs" aria-label="目标内容">
        <PressButton onClick={() => navigate(`/outlines/${id}`)}>知识点</PressButton>
        <PressButton aria-current="page">资料</PressButton>
      </nav>
      <LearningMaterials
        path={`chat-attachments/edit/${id}`}
        files={controller.files}
        intendedFileIds={controller.intendedFileIds}
        workspaceRevision={controller.workspace?.revision}
        embedded
        onClose={() => navigate(`/outlines/${id}/knowledge-points`)}
        onFilesChange={controller.refreshFiles}
        onUpload={controller.upload}
        onAdd={() => controller.addMaterials(true)}
        onCommitted={() => void controller.refreshMaterials()}
        onPlan={() => navigate(`/outlines/${id}/knowledge-points`)}
        onDiscuss={(reference) =>
          navigate(`/outlines/${id}/knowledge-points`, { state: { materialReference: reference } })
        }
      />
    </div>
  );
}
export default function GoalMaterials() {
  const { id } = useParams();

  if (!id) return null;
  return (
    <ChatAttachmentProvider scope="edit" ownerId={id}>
      <GoalMaterialContent id={id} />
    </ChatAttachmentProvider>
  );
}
