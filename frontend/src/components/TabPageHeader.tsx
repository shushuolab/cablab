import type { ReactNode } from "react";

/** 一级页面沿用首页的品牌行与标题层级；操作入口由各页面提供。 */
export function TabBrandRow({
  actions,
  className = "",
}: {
  actions?: ReactNode;
  className?: string;
}) {
  return (
    <header className={`tab-brand ${className}`}>
      <span>
        CabLab 社区版
        <i aria-hidden="true" />
      </span>
      {actions}
    </header>
  );
}

export function TabPageHeading({
  title,
  subtitle,
  className = "",
}: {
  title: string;
  subtitle?: string;
  className?: string;
}) {
  return (
    <div className={`tab-heading ${className}`}>
      <h1>{title}</h1>
      {subtitle !== undefined && <p>{subtitle}</p>}
    </div>
  );
}
