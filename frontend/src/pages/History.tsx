import type { FC } from "react";
import { useSearchParams } from "react-router-dom";
import HistoryList from "@/components/HistoryList";

const History: FC = () => {
  const [searchParams] = useSearchParams();
  const sessionId = searchParams.get("session_id") || undefined;
  return <HistoryList title="答题历史" emptyText="暂无答题记录" sessionId={sessionId} />;
};

export default History;
