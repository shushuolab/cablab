import { useState, type FC } from "react";
import { useAuthStore } from "@/stores/auth";
import { useToastStore } from "@/stores/toast";
import { changePassword, deleteAccount } from "@/services/auth";
import AlertDialog from "@/components/AlertDialog";
import PressButton from "@/components/ui/PressButton";
import PageHeader from "@/components/PageHeader";

const Account: FC = () => {
  const logout = useAuthStore((s) => s.logout);
  const showToast = useToastStore((s) => s.showToast);

  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [saving, setSaving] = useState(false);

  async function updatePassword(event: React.FormEvent) {
    event.preventDefault();
    if (saving) return;
    setSaving(true);
    try {
      await changePassword(current, next);
      showToast("密码已修改，请重新登录");
      await logout();
    } catch (failure) {
      showToast(failure instanceof Error ? failure.message : "修改密码失败");
    } finally {
      setSaving(false);
    }
  }

  const [confirmOpen, setConfirmOpen] = useState(false);
  const [deleting, setDeleting] = useState(false);

  const handleDelete = async () => {
    if (deleting) return;
    setDeleting(true);
    try {
      await deleteAccount();
      setConfirmOpen(false);
      showToast("账号已注销，期待与您再会");
      // Clears tokens + local caches and redirects to /login
      await logout();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "注销失败，请稍后重试");
    } finally {
      setDeleting(false);
    }
  };

  return (
    <div className="page account">
      <PageHeader title="账号与安全" />

      <form className="settings-section login-form" onSubmit={updatePassword}>
        <div className="form-group">
          <label htmlFor="current-password">当前密码</label>
          <input
            className="wizard-input"
            id="current-password"
            type="password"
            autoComplete="current-password"
            required
            value={current}
            onChange={(e) => setCurrent(e.target.value)}
          />
        </div>
        <div className="form-group">
          <label htmlFor="next-password">新密码</label>
          <input
            className="wizard-input"
            id="next-password"
            type="password"
            autoComplete="new-password"
            required
            minLength={8}
            maxLength={128}
            placeholder="至少 8 个字符"
            value={next}
            onChange={(e) => setNext(e.target.value)}
          />
        </div>
        <PressButton className="btn-primary" type="submit" disabled={saving}>
          {saving ? "保存中…" : "修改密码"}
        </PressButton>
      </form>
      <section className="settings-section">
        <button
          className="btn-danger btn-block account-delete-btn"
          disabled={deleting}
          onClick={() => setConfirmOpen(true)}
        >
          {deleting ? "注销中..." : "注销账号"}
        </button>
        <p className="settings-hint account-delete-hint">
          注销后，该账号及全部数据（学习记录、学习目标、学习资料等）将被永久删除且无法恢复。
        </p>
      </section>

      <AlertDialog
        open={confirmOpen}
        title="确认注销账号？"
        description="注销后，您的账号及全部数据（学习记录、学习目标、学习资料等）将被永久删除，且无法恢复。请谨慎操作。"
        confirmText={deleting ? "注销中..." : "确认注销"}
        cancelText="再想想"
        variant="danger"
        onConfirm={handleDelete}
        onCancel={() => setConfirmOpen(false)}
      />
    </div>
  );
};

export default Account;
