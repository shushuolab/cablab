import { createContext, useContext } from "react";
import type { ChatAttachment } from "@/services/chatAttachments";
import type { MaterialWorkspace } from "@/services/learningMaterials";
import type { MaterialRevisionJob } from "@/hooks/useMaterialRevision";

export interface MaterialReference {
  materialId: string;
  title: string;
  text: string;
  blockIds: string[];
  intent: "discuss" | "revise";
}
export type MaterialEntry = "purpose" | "web" | "reader" | "settings" | "issues";

export interface AttachmentController {
  files: ChatAttachment[];
  busy: boolean;
  revision?: MaterialRevisionJob | null;
  backgroundRevision?: () => void;
  openRevision?: () => Promise<void>;
  retryRevision?: () => Promise<void>;
  clearRevision?: () => void;
  pendingIds: string[];
  loading: boolean;
  materialCount: number;
  intendedFileIds: string[];
  workspace: MaterialWorkspace | null;
  awaitingMaterials: boolean;
  path: string | null;
  reference: MaterialReference | null;
  planRequest?: number;
  finishPlanRequest?: () => void;
  setReference: (reference: MaterialReference | null) => void;
  refreshMaterials: () => Promise<void>;
  refreshFiles: () => Promise<void>;
  prepareMaterials: (revision: number) => Promise<void>;
  sendReference: (message: string) => Promise<boolean>;
  adoptFile: (id: string) => Promise<void>;
  acceptProposals: (materialId: string, ids: string[]) => Promise<void>;
  upload: (files: File[], forGoal?: boolean, replaceMaterialId?: string) => Promise<void>;
  addMaterials: (forGoal?: boolean) => void;
  setMaterialMode: (mode: MaterialWorkspace["mode"]) => Promise<void>;
  open: (id?: string) => void;
  openMaterials: (view?: MaterialEntry, materialId?: string, onDiscuss?: () => void) => void;
}

export const ChatAttachmentContext = createContext<AttachmentController | null>(null);
export const useChatAttachments = () => useContext(ChatAttachmentContext);
