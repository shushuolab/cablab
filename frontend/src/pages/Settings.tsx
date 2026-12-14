/**
 * Settings page: profile card and feature menu.
 */

import { useEffect, useState, type FC } from "react";
import { useNavigate } from "react-router-dom";
import { useAuthStore } from "@/stores/auth";
import PressButton from "@/components/ui/PressButton";
import { TabBrandRow, TabPageHeading } from "@/components/TabPageHeader";
import AlertDialog from "@/components/AlertDialog";
import MascotArt from "@/components/home/MascotArt";
import { useMascotStore } from "@/stores/mascot";
import { MASCOTS } from "@/types/mascot";

/* ---------- Icons (24x24 stroke-based, matching lucide style) ---------- */

const iconCls = "settings-row-icon";

function HistoryIcon() {
  return (
    <svg
      className={iconCls}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={2}
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8" />
      <path d="M3 3v5h5" />
      <path d="M12 7v5l4 2" />
    </svg>
  );
}

function BookmarkIcon() {
  return (
    <svg
      className={iconCls}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={2}
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <path d="m19 21-7-4-7 4V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2v16z" />
    </svg>
  );
}

function UserIcon() {
  return (
    <svg
      className={iconCls}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={2}
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <path d="M19 21v-2a4 4 0 0 0-4-4H9a4 4 0 0 0-4 4v2" />
      <circle cx="12" cy="7" r="4" />
    </svg>
  );
}

function InfoIcon() {
  return (
    <svg
      className={iconCls}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={2}
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <circle cx="12" cy="12" r="10" />
      <path d="M12 16v-4" />
      <path d="M12 8h.01" />
    </svg>
  );
}

/* ---------- Component ---------- */

const Settings: FC = () => {
  const navigate = useNavigate();
  const user = useAuthStore((s) => s.user);
  const logout = useAuthStore((s) => s.logout);
  const loadUser = useAuthStore((s) => s.loadUser);
  const [logoutOpen, setLogoutOpen] = useState(false);
  const mascot = useMascotStore((state) => state.selected);
  const mascotName = MASCOTS.find((item) => item.id === mascot)!.name;

  useEffect(() => {
    void loadUser();
  }, [loadUser]);

  const initial = user?.nickname?.charAt(0) ?? "?";

  return (
    <div className="page tab-page settings">
      <TabBrandRow />
      <TabPageHeading className="me-heading" title="我的" />

      <section className="me-profile" aria-label="个人信息">
        <div className="me-identity">
          <div className="me-avatar" aria-hidden="true">
            {initial}
          </div>
          <div className="me-user">
            <div className="me-name-row">
              <span className="me-name">{user?.nickname ?? "未登录"}</span>
            </div>
            {user?.username && <span className="me-username">@{user.username}</span>}
          </div>
        </div>
      </section>

      <section className="me-menu" aria-label="学习与偏好">
        <PressButton className="me-row" onClick={() => navigate("/history")}>
          <span className="me-icon-well">
            <HistoryIcon />
          </span>
          <span className="me-row-title">答题历史</span>
          <span className="me-chevron" aria-hidden="true">
            ›
          </span>
        </PressButton>
        <PressButton className="me-row" onClick={() => navigate("/bookmarks")}>
          <span className="me-icon-well">
            <BookmarkIcon />
          </span>
          <span className="me-row-title">我的收藏</span>
          <span className="me-chevron" aria-hidden="true">
            ›
          </span>
        </PressButton>
        <PressButton className="me-row" onClick={() => navigate("/settings/mascot")}>
          <span className="me-icon-well" aria-hidden="true">
            <span className="settings-mascot-icon">
              <MascotArt />
            </span>
          </span>
          <span className="me-row-title">虚拟形象</span>
          <span className="me-row-extra">{mascotName}</span>
          <span className="me-chevron" aria-hidden="true">
            ›
          </span>
        </PressButton>
      </section>

      <section className="me-menu" aria-label="账号与关于">
        <PressButton className="me-row" onClick={() => navigate("/account")}>
          <span className="me-icon-well" aria-hidden="true">
            <UserIcon />
          </span>
          <span className="me-row-title">账号与安全</span>
          <span className="me-chevron" aria-hidden="true">
            ›
          </span>
        </PressButton>
        <PressButton className="me-row" onClick={() => navigate("/about")}>
          <span className="me-icon-well" aria-hidden="true">
            <InfoIcon />
          </span>
          <span className="me-row-title">关于</span>
          <span className="me-chevron" aria-hidden="true">
            ›
          </span>
        </PressButton>
      </section>

      <PressButton className="me-logout" onClick={() => setLogoutOpen(true)}>
        退出登录
      </PressButton>

      <AlertDialog
        open={logoutOpen}
        title="退出当前账号？"
        description="退出后需要重新登录才能继续使用。"
        confirmText="退出登录"
        cancelText="取消"
        variant="danger"
        onConfirm={() => {
          setLogoutOpen(false);
          logout();
        }}
        onCancel={() => setLogoutOpen(false)}
      />
    </div>
  );
};

export default Settings;
