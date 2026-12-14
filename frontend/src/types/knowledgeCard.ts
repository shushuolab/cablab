/**
 * 知识卡片 (Knowledge Card) — KP 维度的知识卡 + 持久 AI 家教对话。
 *
 * 契约与后端 schemas/knowledge_card.py 一一对应 (snake_case 原样透传):
 * - 卡片内容 = 结构化 sections (heading + body_markdown), body 走 MarkdownText 渲染;
 * - 对话 = KP 维度单条持久会话, 消息带会话内单调 seq (清空走墓碑水位, 见 cleared_upto_seq);
 */

export interface CardSection {
  heading: string;
  body_markdown: string;
}

export interface DiagramItem {
  label: string;
  summary: string;
  detail: string;
}

export type CardDiagram =
  | { kind: "steps"; title: string; steps: DiagramItem[] }
  | {
      kind: "groups";
      title: string;
      groups: { label: string; items: DiagramItem[] }[];
    }
  | {
      kind: "comparison";
      title: string;
      dimensions: string[];
      objects: {
        label: string;
        values: { summary: string; detail: string }[];
      }[];
    };

export interface CardContent {
  version: number;
  diagram?: CardDiagram | null;
  key_reminder?: string;
  one_liner: string;
  key_terms: string[];
  sections: CardSection[];
}

/** not_generated = 尚未生成，用户主动打开后才触发生成。 */
export type CardStatus = "not_generated" | "pending" | "generating" | "ready" | "failed";

export interface CardChatMessage {
  attachment_ids?: string[] | null;
  seq: number;
  role: "user" | "ai";
  content: string;
  created_at: string;
}

export interface CardConversation {
  /** 仅含可见消息 (seq > cleared_upto_seq, 服务端已过滤) */
  messages: CardChatMessage[];
  cleared_upto_seq: number;
}

export interface KnowledgeCardBundle {
  sources?: LearningSource[];
  revision: number;
  kp_id: string;
  status: CardStatus;
  card: CardContent | null;
  error_message: string | null;
  generated_at: string | null;
  generation_activity?: string | null;
  /** 从未聊过的 KP 为 null (对话行首聊才建) */
  conversation: CardConversation | null;
}

export interface LearningSource {
  reference: string;
  material_id: string;
  title: string;
  origin: string;
  text: string;
  cells: string[][];
}

export interface CardChatTurnResult {
  sources?: LearningSource[];
  card: CardContent | null;
  revision: number;
  /** 回合后的全部可见消息 (服务端权威, 前端整体替换) */
  messages: CardChatMessage[];
  cleared_upto_seq: number;
}

export interface CardChatClearResult {
  cleared_upto_seq: number;
}
