import api from "./api";

export type MaterialMode = "topic" | "materials";
export type MaterialRole = "primary" | "reference";
export interface MaterialBlock {
  id: string;
  kind: "text" | "table";
  title: string;
  text: string;
  cells: string[][];
  formulas: Record<string, string>;
  source_ids: string[];
  origin: string;
  kp_ids: string[];
  target_names: string[];
  status: "ready" | "needs_input" | "excluded" | "pending";
  issue: string | null;
  provenance: "source" | "user";
}
export interface MaterialProposal {
  id: string;
  title: string;
  description: string;
  core_concepts: string[];
  chapter_number: number;
  block_ids: string[];
  accepted: boolean;
}
export interface LearningMaterial {
  id: string;
  attachment_id: string | null;
  title: string;
  file_type: string;
  page_count?: number | null;
  source_url: string | null;
  revision: number;
  published_revision: number | null;
  published_selected?: boolean;
  published_role?: MaterialRole | null;
  role: MaterialRole;
  selected: boolean;
  status: "queued" | "processing" | "review" | "failed" | "cancelled";
  stage: string;
  completed_units: number;
  total_units: number;
  error_message: string | null;
  block_count: number;
  issue_count: number;
  proposals: MaterialProposal[];
  bindings: Pick<MaterialBlock, "id" | "title" | "kp_ids" | "status">[];
}
export interface MaterialTurn {
  id: string;
  message: string;
  response: string | null;
  status: "generating" | "ready" | "accepted" | "failed";
  base_revision: number | null;
  blocks?: MaterialBlock[] | null;
}
export interface MaterialDetail extends LearningMaterial {
  viewing_version?: number;
  blocks: MaterialBlock[];
  sources: {
    id: string;
    origin: string;
    text: string;
    cells: string[][];
    formulas: Record<string, string>;
  }[];
  conversation?: MaterialTurn[];
}
export interface MaterialWorkspace {
  outline_id?: string | null;
  title?: string;
  id: string;
  revision: number;
  mode: MaterialMode;
  published_mode: MaterialMode;
  dirty: boolean;
  reviewed: boolean;
  runtime_issues?: { kp_id: string; kp_title: string; target: string; message: string }[];
  materials: LearningMaterial[];
  knowledge_points: { id: string; title: string; chapter_number: number; targets: string[] }[];
}
const base = (path: string) => `${path}/materials`;
export const workspace = (path: string) => api.get(base(path)).json<MaterialWorkspace>();
export const detail = (path: string, id: string, version?: number) =>
  api
    .get(`${base(path)}/${id}`, { searchParams: version === undefined ? {} : { version } })
    .json<MaterialDetail>();
export const adopt = (
  path: string,
  revision: number,
  mode: MaterialMode,
  sources: { attachment_id: string; role: MaterialRole }[],
  replaceMaterialId?: string,
) =>
  api
    .post(`${base(path)}/adopt`, {
      json: { revision, mode, sources, replace_material_id: replaceMaterialId },
      retry: 0,
    })
    .json<MaterialWorkspace>();
export const setMode = (path: string, revision: number, mode: MaterialMode) =>
  api.patch(`${base(path)}/mode`, { json: { revision, mode }, retry: 0 }).json<MaterialWorkspace>();
export const update = (
  path: string,
  material: LearningMaterial,
  patch: Partial<Pick<MaterialDetail, "title" | "role" | "selected" | "blocks">>,
) =>
  api
    .patch(`${base(path)}/${material.id}`, {
      json: { revision: material.revision, ...patch },
      retry: 0,
    })
    .json<MaterialDetail>();
export const review = (path: string, revision: number) =>
  api
    .post(`${base(path)}/review`, { json: { revision }, retry: 0, timeout: 300000 })
    .json<{ workspace: MaterialWorkspace; conversation: unknown; published: boolean }>();
export const retry = (path: string, material: LearningMaterial) =>
  api
    .post(`${base(path)}/${material.id}/retry`, { json: { revision: material.revision }, retry: 0 })
    .json<LearningMaterial>();
export const cancel = (path: string, material: LearningMaterial) =>
  api
    .post(`${base(path)}/${material.id}/cancel`, {
      json: { revision: material.revision },
      retry: 0,
    })
    .json<LearningMaterial>();
export const acceptProposals = (path: string, material: LearningMaterial, ids: string[]) =>
  api
    .post(`${base(path)}/${material.id}/proposals/accept`, {
      json: { revision: material.revision, proposal_ids: ids },
      retry: 0,
    })
    .json<MaterialWorkspace>();
export const chat = (
  path: string,
  material: LearningMaterial,
  message: string,
  blockIds: string[],
  requestId?: string,
) =>
  api
    .post(`${base(path)}/${material.id}/chat`, {
      json: { revision: material.revision, message, block_ids: blockIds, request_id: requestId },
      retry: 0,
      timeout: 300000,
    })
    .json<MaterialTurn>();
export const suggestion = (path: string, id: string, turnId: string) =>
  api.get(`${base(path)}/${id}/suggestions/${turnId}`).json<MaterialTurn>();
export const acceptSuggestion = (path: string, material: LearningMaterial, turnId: string) =>
  api
    .post(`${base(path)}/${material.id}/suggestions/${turnId}/accept`, {
      json: { revision: material.revision },
      retry: 0,
    })
    .json<MaterialDetail>();
export const importLink = (path: string, url: string) =>
  api
    .post(`${path}/links`, { json: { url }, retry: 0, timeout: 60000 })
    .json<import("./chatAttachments").ChatAttachment>();

export async function errorMessage(error: unknown): Promise<string> {
  const appError = error as { detail?: string; status?: number };
  if (appError.detail && /[\u4e00-\u9fff]/.test(appError.detail)) return appError.detail;
  if (appError.status === 422) return "请检查资料内容、关联范围和必填信息后重试。";
  const response = (error as { response?: Response })?.response;
  if (response) {
    try {
      const body = (await response.clone().json()) as { detail?: string | { message?: string } };
      if (typeof body.detail === "string") return body.detail;
      if (body.detail && typeof body.detail === "object" && body.detail.message)
        return body.detail.message;
    } catch {
      /* Keep a short local message for network and malformed responses. */
    }
  }
  return "这次处理未完成，资料和修改已保留，请重试。";
}
