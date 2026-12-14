import { completeGuide } from "@/stores/onboarding";
import { useEffect, useRef, useState } from "react";
import type { FC } from "react";
import { useParams } from "react-router-dom";

import type { DialogueMessage, Dispute } from "@/types/grading";
import {
  getDisputeByResponse,
  createDispute,
  chatDispute,
  generateGreeting,
} from "@/services/grading";
import { ChatAttachmentProvider } from "@/components/common/ChatAttachments";
import DisputePanel from "@/components/learning/DisputePanel";

import PageLoading from "@/components/PageLoading";
import PageHeader from "@/components/PageHeader";
import PressButton from "@/components/ui/PressButton";
import StateView from "@/components/ui/StateView";

const HistoryAsk: FC = () => {
  // Route param is the response id (same as /history/:id)
  const { id } = useParams<{ id: string }>();

  const [dispute, setDispute] = useState<Dispute | null>(null);
  const [loading, setLoading] = useState(true);
  const [chatLoading, setChatLoading] = useState(false);
  const [loadAttempt, setLoadAttempt] = useState(0);
  const greetingPendingRef = useRef(false);

  useEffect(() => {
    if (!id) return;
    let cancelled = false;

    async function load() {
      if (!id) return;
      try {
        let d = await getDisputeByResponse(id);
        if (!d) {
          d = await createDispute(id);
        }
        if (cancelled) return;
        if (d.dialogue.some((m) => m.role === "user")) {
          completeGuide("ask");
          completeGuide("ask-requirements");
        }
        setDispute(d);
        setLoading(false);

        // If dispute has no dialogue and greeting is not already in progress, generate one
        if (d.dialogue.length === 0 && !greetingPendingRef.current) {
          greetingPendingRef.current = true;
          const disputeId = d.id;
          setChatLoading(true);
          try {
            const updated = await generateGreeting(disputeId);
            if (!cancelled) {
              setDispute(updated);
            }
          } catch {
            // Ignore greeting generation failure
          } finally {
            setChatLoading(false);
            greetingPendingRef.current = false;
          }
        }
      } catch {
        if (!cancelled) {
          setLoading(false);
        }
      }
    }

    void load();
    return () => {
      cancelled = true;
    };
  }, [id, loadAttempt]);

  const handleSendMessage = async (message: string) => {
    if (!dispute) return;
    // Optimistically append user message so it appears immediately
    const userMsg: DialogueMessage = {
      role: "user",
      content: message,
      timestamp: new Date().toISOString(),
    };
    setDispute((prev) => (prev ? { ...prev, dialogue: [...prev.dialogue, userMsg] } : prev));
    setChatLoading(true);
    try {
      const d = await chatDispute(dispute.id, message);
      completeGuide("ask");
      completeGuide("ask-requirements");
      setDispute(d);
    } catch (e) {
      setDispute((prev) =>
        prev ? { ...prev, dialogue: prev.dialogue.filter((item) => item !== userMsg) } : prev,
      );
      throw e;
    } finally {
      setChatLoading(false);
    }
  };

  return (
    <div className="page history history-ask">
      <PageHeader title="问一问" />

      {loading ? (
        <PageLoading />
      ) : !dispute ? (
        <StateView
          error
          title="题目答疑加载失败"
          action={
            <PressButton
              className="btn-secondary"
              onClick={() => {
                setLoading(true);
                setLoadAttempt((attempt) => attempt + 1);
              }}
            >
              重新加载
            </PressButton>
          }
        />
      ) : (
        <ChatAttachmentProvider
          scope="dispute"
          ownerId={dispute.id}
          disabled={chatLoading}
          onBusyChange={setChatLoading}
          onConversation={(reply) => setDispute(reply as Dispute)}
          onRefresh={async () => {
            if (id) {
              const next = await getDisputeByResponse(id);
              if (next) setDispute(next);
            }
          }}
        >
          <DisputePanel dispute={dispute} loading={chatLoading} onSend={handleSendMessage} />
        </ChatAttachmentProvider>
      )}
    </div>
  );
};

export default HistoryAsk;
