import api from "./api";
import type { KnowledgeGraph } from "@/types/knowledge-graph";

export async function getKnowledgeGraph(outlineId: string): Promise<KnowledgeGraph> {
  return api.get(`outlines/${outlineId}/graph`).json<KnowledgeGraph>();
}
