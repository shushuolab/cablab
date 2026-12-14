import GuideHint from "@/components/onboarding/GuideHint";
import LearningSources from "@/components/materials/LearningSources";
import { ChatMaterialsButton } from "@/components/common/ChatAttachments";
import { completeGuide } from "@/stores/onboarding";
/**
 * KnowledgeCardFace — 翻转卡背面: 知识卡 + KP 维度持久 AI 家教对话, 融合为单滚文档。
 *
 * 信息架构 (拍板设计): 一份连续文档, 零 tab 切换 ——
 *   卡体 (可折叠讲义: one_liner + chips + sections, 头部箭头收起/展开)
 *   → 分隔线「关于本知识点的对话」
 *   → 对话气泡流 (空态 = 静态提示气泡; 思考气泡同问一问配方)
 * 输入框常驻面底; "清空对话"入口在翻转卡统一底栏右槽 (QuestionFlipCard)。
 * 对话围绕这张卡发生: 卡是对话的上下文与起点, 读到哪里问到哪里。
 *
 * 数据全部来自 knowledgeCard store (按 kp_id 缓存) — 同 KP 不同题目翻卡
 * 看到同一张卡与同一条对话。本组件不感知题目 (结构性隔离: 卡片对话是
 * KP 作用域, 后端上下文里没有当前题目)。
 */

import { useEffect, useRef, useState } from "react";
import type { FC } from "react";
import CardSupplement from "./CardSupplement";
import KnowledgeDiagram from "./KnowledgeDiagram";
import MarkdownText from "@/components/MarkdownText";
import AIChatAvatar from "@/components/common/AIChatAvatar";
import {
  AttachmentBatch,
  ChatAttachmentProvider,
  PendingAttachmentMessage,
} from "@/components/common/ChatAttachments";
import type { KnowledgeCardBundle } from "@/types/knowledgeCard";
import ChatInput from "@/components/common/ChatInput";
import { useAgentActivityText } from "@/hooks/useAgentActivity";
import { useKnowledgeCardStore } from "@/stores/knowledgeCard";
import { getCardChatActivity } from "@/services/knowledgeCard";
import PressButton from "@/components/ui/PressButton";

interface Props {
  kpId: string;
  kpTitle: string;
  /** 当前是否正朝上展示 (翻面时驱动滚动锚点) */
  active: boolean;
}

const DEFAULT_GENERATION_COPY: [string, string] = ["正在准备知识卡", "提炼核心内容，组织讲解思路"];
const GENERATION_COPY: Record<string, [string, string]> = {
  web_search: ["正在查阅资料", "核对关键内容，寻找可靠依据"],
  web_fetch: ["正在阅读资料", "提取与这个知识点相关的内容"],
  card_writing: ["正在梳理要点", "整理知识脉络，让重点更清晰"],
  card_planning: ["正在准备知识卡", "提炼核心内容，组织讲解思路"],
};

const CardSkeleton: FC<{ title: string; activity?: string | null }> = ({ title, activity }) => {
  const [heading, caption] =
    GENERATION_COPY[activity ?? "card_planning"] ?? DEFAULT_GENERATION_COPY;
  return (
    <div className="kc-card kc-generating" role="region" aria-label="知识卡准备中">
      <div className="kc-generation-heading">
        <span>知识卡</span>
        <h3>{title}</h3>
      </div>
      <div className="kc-generation-preview" aria-hidden="true">
        <div className="kc-skel kc-skel-oneliner" />
        <div className="kc-skel-row">
          <div className="kc-skel kc-skel-chip" />
          <div className="kc-skel kc-skel-chip" />
        </div>
        <div className="kc-generation-map">
          {[0, 1, 2].map((i) => (
            <div className="kc-generation-node" key={i}>
              <div className="kc-skel kc-generation-dot" />
              <div className="kc-generation-lines">
                <div className="kc-skel kc-skel-line" />
                <div className="kc-skel kc-skel-line short" />
              </div>
            </div>
          ))}
        </div>
      </div>
      <div className="kc-generation-status" role="status" aria-live="polite" aria-atomic="true">
        <span className="kc-generation-pulse" aria-hidden="true">
          <i />
          <i />
          <i />
        </span>
        <div>
          <p>{heading}</p>
          <span>{caption}</span>
        </div>
      </div>
    </div>
  );
};

const KnowledgeCardFace: FC<Props> = ({ kpId, kpTitle, active }) => {
  const entry = useKnowledgeCardStore((s) => s.byKp[kpId]);
  const prefetch = useKnowledgeCardStore((s) => s.prefetch);
  const retryGenerate = useKnowledgeCardStore((s) => s.retryGenerate);
  const sendChat = useKnowledgeCardStore((s) => s.sendChat);

  const [collapsed, setCollapsed] = useState(false);
  const bodyRef = useRef<HTMLDivElement>(null);
  const anchored = useRef(false);

  // 卡面自动出现（先学后练）时也只读取；新的生成必须由用户明确操作。
  useEffect(() => {
    if (active) void prefetch(kpId);
  }, [active, kpId, prefetch]);

  const bundle = entry?.bundle ?? null;
  const chatLoading = entry?.chatLoading ?? false;
  const messages = bundle?.conversation?.messages ?? [];
  const lastMessageState = useRef({ count: messages.length, loading: chatLoading });

  // 回合进行中轮询 web 工具活动 → 三点气泡旁文案 (mock 模式恒 null)
  const activityText = useAgentActivityText(
    chatLoading ? () => getCardChatActivity(kpId) : null,
    chatLoading,
  );

  // 进入卡面的滚动锚点: 有对话 → 落到最新一条; 纯读讲义 → 顶部
  useEffect(() => {
    if (!active || anchored.current) return;
    const el = bodyRef.current;
    if (!el) return;
    anchored.current = true;
    el.scrollTop = messages.length > 0 ? el.scrollHeight : 0;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active]);

  // 新消息 / 思考气泡出现 → 滚到最新 (空对话不抢滚动位, 保持读讲义的锚点)
  useEffect(() => {
    if (!active) return;
    const changed =
      lastMessageState.current.count !== messages.length ||
      lastMessageState.current.loading !== chatLoading;
    lastMessageState.current = { count: messages.length, loading: chatLoading };
    if (!changed) return;
    if (messages.length === 0 && !chatLoading) return;
    const el = bodyRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [active, messages.length, chatLoading]);

  const generating =
    !entry?.error &&
    (!bundle || entry?.loading || bundle.status === "pending" || bundle.status === "generating");
  const notGenerated = bundle?.status === "not_generated";
  const failed =
    !generating && (bundle?.status === "failed" || !!entry?.pollTimedOut || !!entry?.error);

  const handleRetry = () => {
    if (entry?.error && !bundle) void prefetch(kpId);
    else void retryGenerate(kpId);
  };

  return (
    <ChatAttachmentProvider
      scope="card"
      ownerId={kpId}
      resetKey={bundle?.conversation?.cleared_upto_seq}
      disabled={!active || !!chatLoading}
      onBusyChange={(busy) =>
        useKnowledgeCardStore.setState((state) => {
          const current = state.byKp[kpId];
          return current
            ? { byKp: { ...state.byKp, [kpId]: { ...current, chatLoading: busy } } }
            : state;
        })
      }
      onConversation={(reply) =>
        useKnowledgeCardStore.setState((state) => {
          const current = state.byKp[kpId];
          return current
            ? {
                byKp: {
                  ...state.byKp,
                  [kpId]: { ...current, bundle: reply as KnowledgeCardBundle },
                },
              }
            : state;
        })
      }
      onRefresh={async () => {
        await prefetch(kpId);
      }}
    >
      <div className="kc-face" data-guide-busy={active && (generating || failed || chatLoading)}>
        <div className="kc-body" ref={bodyRef}>
          {generating ? (
            <CardSkeleton title={kpTitle} activity={bundle?.generation_activity} />
          ) : failed ? (
            <div className="kc-failed">
              <p>{bundle?.error_message || entry?.error || "知识卡生成超时"}</p>
              <PressButton type="button" className="btn-primary" onClick={handleRetry}>
                重试
              </PressButton>
            </div>
          ) : notGenerated ? (
            <div className="kc-card kc-create-prompt">
              <h3>{kpTitle}</h3>
              <p>整理核心概念，结合图解理解这个知识点。</p>
              <PressButton className="btn-primary" onClick={() => void retryGenerate(kpId)}>
                生成知识卡
              </PressButton>
            </div>
          ) : (
            bundle?.card && (
              <div className="kc-card">
                <button
                  type="button"
                  className="kc-collapse-head"
                  aria-expanded={!collapsed}
                  onClick={() => setCollapsed((c) => !c)}
                >
                  <svg
                    className={`kc-chevron${collapsed ? " closed" : ""}`}
                    width="14"
                    height="14"
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="2.5"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    aria-hidden="true"
                  >
                    <polyline points="6 9 12 15 18 9" />
                  </svg>
                  <span className="kc-one-liner">{bundle.card.one_liner}</span>
                </button>
                {!collapsed && (
                  <>
                    {bundle.card.key_terms.length > 0 && (
                      <div className="kc-terms">
                        {bundle.card.key_terms.map((t) => (
                          <span className="kc-term" key={t}>
                            {t}
                          </span>
                        ))}
                      </div>
                    )}
                    {!bundle.card.diagram &&
                      bundle.card.sections.map((sec, i) => (
                        <div className="kc-section" key={`${sec.heading}-${i}`}>
                          <div className="kc-section-heading">{sec.heading}</div>
                          <MarkdownText content={sec.body_markdown} />
                        </div>
                      ))}
                    {bundle.card.diagram && (
                      <KnowledgeDiagram
                        key={`${kpId}-${bundle.revision}`}
                        diagram={bundle.card.diagram}
                      />
                    )}
                    {bundle.card.diagram && bundle.card.sections.length > 0 && (
                      <CardSupplement
                        key={`supplement-${kpId}-${bundle.revision}`}
                        sections={bundle.card.sections}
                      />
                    )}
                    {bundle.card.key_reminder && (
                      <div className="kc-reminder">
                        <span>关键提醒</span>
                        <p>{bundle.card.key_reminder}</p>
                      </div>
                    )}
                    <LearningSources sources={bundle.sources ?? []} />
                  </>
                )}
              </div>
            )
          )}

          <div className="mf-local-chat-heading">
            <span>知识点答疑</span>
            <ChatMaterialsButton />
          </div>
          <GuideHint
            id="card-chat"
            title="知识点对话"
            enabled={active && !generating && !failed && !chatLoading}
          >
            这里讨论知识点；同一知识点下，对话会保留。当前题目或判分问题，可在答题后使用“问一问”。
          </GuideHint>

          {messages.length === 0 && !chatLoading && (
            <div className="kc-chat-msg ai ai-chat-row">
              <AIChatAvatar />
              <div className="kc-chat-bubble">关于「{kpTitle}」, 有什么想问的?</div>
            </div>
          )}
          {messages.map((m) => (
            <div
              key={m.seq}
              className={`kc-chat-msg ${m.role}${m.role === "ai" ? " ai-chat-row" : ""}`}
            >
              {m.role === "ai" && <AIChatAvatar />}
              <div className="kc-chat-bubble">
                <MarkdownText content={m.content} plainText={m.role === "user"} />
              </div>
              <AttachmentBatch ids={m.attachment_ids} />
            </div>
          ))}
          <PendingAttachmentMessage
            sentIds={messages.flatMap((message) => message.attachment_ids ?? [])}
          />
          {chatLoading && (
            <div className="kc-chat-msg ai ai-chat-row">
              <AIChatAvatar />
              <div className="kc-chat-bubble thinking" aria-label="思考中">
                <span />
                <span />
                <span />
                {activityText && (
                  <em className="thinking-text" role="status" aria-live="polite">
                    {activityText}
                  </em>
                )}
              </div>
            </div>
          )}
        </div>

        <ChatInput
          onStartTyping={() => completeGuide("card-chat")}
          onSend={(msg) => sendChat(kpId, msg)}
          disabled={chatLoading}
          hideNotice
          placeholder="想问点什么…"
        />
      </div>
    </ChatAttachmentProvider>
  );
};

export default KnowledgeCardFace;
