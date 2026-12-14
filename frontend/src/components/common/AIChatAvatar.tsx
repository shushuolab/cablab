import type { FC } from "react";
import MascotArt from "@/components/home/MascotArt";

/** 聊天中使用当前形象的静态小尺寸头像，不占用消息正文空间。 */
const AIChatAvatar: FC = () => (
  <span className="ai-chat-avatar" aria-hidden="true">
    <MascotArt />
  </span>
);

export default AIChatAvatar;
