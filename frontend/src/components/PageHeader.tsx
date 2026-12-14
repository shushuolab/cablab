/**
 * PageHeader — 子页面统一头部组件（返回按钮 + 标题）。
 *
 * 所有带"返回 + 标题"的子页面都应使用该组件，样式集中在
 * common.css 的 `.page-header` / `.btn-back` / `.page-title`，
 * 后续调整只需改这一处。
 *
 * 用法:
 *   <PageHeader title="答题历史" />                      // 返回上一页 (navigate(-1))
 *   <PageHeader title="轻松一课" onBack={() => navigate("/scenes")} />
 *   <PageHeader title={outline.domain} extra={<StatusBadge />} />  // extra 靠右展示
 */

import type { FC, ReactNode } from "react";
import { useNavigate } from "react-router-dom";
import UIIcon from "@/components/ui/UIIcon";

interface PageHeaderProps {
  /** 页面标题文案 */
  title: ReactNode;
  /** 自定义返回行为，默认返回上一页 (navigate(-1)) */
  onBack?: () => void;
  /** 标题右侧的附加内容（如状态徽章），靠右对齐 */
  extra?: ReactNode;
}

const PageHeader: FC<PageHeaderProps> = ({ title, onBack, extra }) => {
  const navigate = useNavigate();

  return (
    <div className="page-header">
      <button
        type="button"
        className="btn-back"
        aria-label="返回"
        onClick={onBack ?? (() => navigate(-1))}
      >
        <UIIcon name="back" />
      </button>
      <h1 className="page-title">{title}</h1>
      {extra != null && <div className="page-header-extra">{extra}</div>}
    </div>
  );
};

export default PageHeader;
