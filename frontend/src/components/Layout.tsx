/**
 * Root layout component.
 *
 * Provides the bottom tab bar and main content area.
 * All page routes render inside this layout.
 */

import { Outlet, NavLink, useNavigate, useLocation } from "react-router-dom";
import type { ComponentProps, ReactNode } from "react";
import UIIcon from "@/components/ui/UIIcon";
import { Capacitor } from "@capacitor/core";
import { useEdgeSwipe } from "@/hooks/useSwipe";
import LessonPlayerCapsule from "@/components/LessonPlayerCapsule";
import { useLessonPlayerCapsule } from "@/hooks/useLessonPlayerCapsule";
import { usePressFeedback } from "@/hooks/usePressFeedback";

const tabs: {
  to: string;
  label: string;
  icon: ComponentProps<typeof UIIcon>["name"];
  end?: boolean;
}[] = [
  { to: "/", label: "首页", icon: "home", end: true },
  { to: "/mastery", label: "掌握", icon: "bars" },
  { to: "/resources", label: "发现", icon: "compass" },
  { to: "/scenes", label: "场景", icon: "grid" },
  { to: "/settings", label: "我的", icon: "user" },
];

function TabLink({ tab }: { tab: (typeof tabs)[number] }) {
  const { pathname } = useLocation();
  const press = usePressFeedback<HTMLAnchorElement>();
  return (
    <NavLink
      {...press.props}
      to={tab.to}
      end={tab.end}
      replace
      className={({ isActive }) =>
        `tab-item${tab.to === "/resources" ? " tab-discover" : ""}${isActive ? " active" : ""}`
      }
      onClick={(event) => {
        const isOnTab = tab.end ? pathname === tab.to : pathname.startsWith(tab.to);
        if (press.shouldCancel(event) || isOnTab) event.preventDefault();
      }}
    >
      <span className="tab-icon">
        <UIIcon name={tab.icon} />
      </span>
      <span className="tab-label">{tab.label}</span>
    </NavLink>
  );
}

export default function Layout(): ReactNode {
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const playerVisible = useLessonPlayerCapsule();
  // 学习会话与结算页是全屏沉浸流: 不渲染底部 tab 栏 (练习中途露着"首页/场景"
  // 入口既破坏专注又在邀请离开)。退出通道: 会话页左上角 ✕ + 系统返回手势;
  // 结算页有自己的 PageHeader 返回钮。
  const isImmersive =
    /^\/outlines\/(?:new\/guided|[^/]+\/(?:knowledge-points|guided|materials))\/?$/.test(
      pathname,
    ) ||
    pathname === "/learn" ||
    pathname.startsWith("/learn/") ||
    pathname === "/scenes/flow/chat" ||
    pathname.startsWith("/scenes/debate");
  // On native, the Android system back gesture already covers edge swipes
  // (see AndroidBackHandler in App.tsx). Handling them here too would pop
  // the history twice per gesture.
  useEdgeSwipe(() => {
    if (!Capacitor.isNativePlatform()) navigate(-1);
  });

  return (
    <div
      className={`app-layout${pathname === "/scenes/lessons" ? " lesson-overview" : ""}${isImmersive ? " immersive" : ""}${pathname.startsWith("/scenes/debate") ? " debate-layout" : ""}${pathname.startsWith("/learn/summary/") ? " summary-layout" : ""}${pathname === "/scenes/flow/chat" ? " voice-session" : ""}${playerVisible ? " has-lesson-capsule" : ""}`}
    >
      <main className="app-content">
        <Outlet />
      </main>
      {!isImmersive && (
        <nav className="tab-bar">
          {tabs.map((tab) => (
            <TabLink key={tab.to} tab={tab} />
          ))}
        </nav>
      )}
      <LessonPlayerCapsule />
    </div>
  );
}
