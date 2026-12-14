import api from "./api";

export type AttachmentScope = "guided" | "edit" | "card" | "dispute" | "lesson";
export type AttachmentStatus = "parsing" | "digesting" | "ready" | "failed" | "deleted";

export interface ChatAttachment {
  id: string;
  filename: string;
  source_url?: string | null;
  file_type: string;
  size_bytes: number;
  status: AttachmentStatus;
  error_message: string | null;
  digest_summary: string | null;
  user_note: string | null;
  char_count: number;
  truncated: boolean;
  created_at: string;
  read_only: boolean;
}

export interface AttachmentDetail extends ChatAttachment {
  digest: string | null;
  sections: { index: number; label: string }[];
}

export interface AttachmentReply {
  files: ChatAttachment[];
  conversation: unknown;
}

export const attachmentPath = (scope: AttachmentScope, owner: string) =>
  `chat-attachments/${scope}/${owner}`;

export const listAttachments = (path: string) => api.get(`${path}/files`).json<ChatAttachment[]>();
export const attachmentDetail = (path: string, id: string) =>
  api.get(`${path}/files/${id}`).json<AttachmentDetail>();
export const attachmentSection = (path: string, id: string, index: number) =>
  api
    .get(`${path}/files/${id}/sections/${index}`)
    .json<{ index: number; title: string; text: string }>();
export const uploadAttachment = (path: string, file: File) => {
  const body = new FormData();
  body.append("file", file);
  return api
    .post(`${path}/files`, { body, headers: { "Content-Type": undefined }, retry: 0 })
    .json<ChatAttachment>();
};
export const notifyAttachments = (
  path: string,
  batchId: string,
  ids: string[],
  positionSeconds?: number,
) =>
  api
    .post(`${path}/notify`, {
      json: { batch_id: batchId, file_ids: ids, position_seconds: positionSeconds },
      timeout: 300000,
      retry: 0,
    })
    .json<AttachmentReply>();
export const retryAttachment = (path: string, id: string) =>
  api.post(`${path}/files/${id}/retry`, { retry: 0 }).json<ChatAttachment>();
export const deleteAttachment = (path: string, id: string) =>
  api.delete(`${path}/files/${id}`, { retry: 0 }).json<ChatAttachment>();
export const saveAttachmentNote = (path: string, id: string, note: string) =>
  api.patch(`${path}/files/${id}/note`, { json: { note } }).json<AttachmentDetail>();
