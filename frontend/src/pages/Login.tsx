import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { fetchMe, getAuthOptions, loginByPassword, registerAccount } from "@/services/auth";
import { useAuthStore } from "@/stores/auth";
import PressButton from "@/components/ui/PressButton";
import MascotArt from "@/components/home/MascotArt";
import { DEFAULT_MASCOT } from "@/types/mascot";
import { nativeInstance, instanceUrl, saveInstance } from "@/services/instance";
import UIIcon from "@/components/ui/UIIcon";

export default function Login() {
  const navigate = useNavigate();
  const login = useAuthStore((s) => s.login);
  const [canRegister, setCanRegister] = useState(false);
  const [register, setRegister] = useState(false);
  const [connecting, setConnecting] = useState(nativeInstance && !instanceUrl);
  const [server, setServer] = useState(instanceUrl);
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const submitting = useRef(false);

  useEffect(() => {
    if (nativeInstance && !instanceUrl) return;
    let active = true;
    void getAuthOptions()
      .then((options) => {
        if (active) setCanRegister(options.registration_enabled);
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, []);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (submitting.current) return;
    submitting.current = true;
    setBusy(true);
    setError("");
    try {
      const authenticate = register ? registerAccount : loginByPassword;
      const result = await authenticate(username.trim(), password);
      const user = await fetchMe(result.access_token);
      login(result.access_token, result.refresh_token, user);
      navigate("/", { replace: true });
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "操作失败，请重试");
    } finally {
      submitting.current = false;
      setBusy(false);
    }
  }

  return (
    <div className={connecting ? "login-screen login-screen--instance" : "login-screen"}>
      <header className="login-hero">
        <div className="login-brand">
          <h1 className="login-app-name">CabLab</h1>
        </div>
        <div className="login-intro">
          <p className="login-headline">让知识，沉淀下来。</p>
          <p className="login-tagline">AI 出题 · 科学复习</p>
        </div>
        <div className="login-art" aria-hidden="true">
          <span className="login-companion">
            <MascotArt variant={DEFAULT_MASCOT} />
          </span>
          <span className="login-study-tile login-study-tile--understand">
            <UIIcon name="book" />
            理解
          </span>
          <span className="login-study-tile login-study-tile--remember">
            <UIIcon name="check" />
            记住
          </span>
        </div>
      </header>

      <main className="login-card">
        <div className="login-card-heading">
          <h2>{connecting ? "连接学习实例" : register ? "创建账号" : "账号登录"}</h2>
        </div>
        {connecting ? (
          <form
            className="login-form"
            onSubmit={(event) => {
              event.preventDefault();
              try {
                saveInstance(server);
              } catch (failure) {
                setError(failure instanceof Error ? failure.message : "保存失败");
              }
            }}
          >
            <div className="form-group">
              <label htmlFor="server">学习端地址</label>
              <input
                id="server"
                className="wizard-input"
                type="url"
                autoCapitalize="none"
                spellCheck={false}
                placeholder="https://learn.example.org"
                required
                value={server}
                onChange={(event) => setServer(event.target.value)}
              />
            </div>
            {error && (
              <p className="login-field-error" role="alert">
                {error}
              </p>
            )}
            <PressButton type="submit" className="btn-primary login-submit">
              保存并继续
            </PressButton>
          </form>
        ) : (
          <form className="login-form" onSubmit={submit}>
            <div className="form-group">
              <label htmlFor="username">用户名</label>
              <input
                id="username"
                className="wizard-input"
                autoComplete="username"
                autoCapitalize="none"
                required
                maxLength={64}
                minLength={register ? 2 : undefined}
                value={username}
                onChange={(e) => setUsername(e.target.value)}
              />
            </div>
            <div className="form-group">
              <label htmlFor="password">密码</label>
              <input
                id="password"
                className="wizard-input"
                type="password"
                autoComplete={register ? "new-password" : "current-password"}
                required
                minLength={register ? 8 : undefined}
                maxLength={128}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
              />
            </div>
            {error && (
              <p className="login-field-error" role="alert">
                {error}
              </p>
            )}
            <PressButton className="btn-primary login-submit" type="submit" disabled={busy}>
              {busy ? "提交中…" : register ? "注册并登录" : "登录"}
            </PressButton>
          </form>
        )}
        {nativeInstance && (!connecting || instanceUrl) && (
          <PressButton
            className="login-mode-switch"
            disabled={busy}
            onClick={() => {
              setError("");
              setConnecting(!connecting);
            }}
          >
            {connecting ? "返回登录" : "更换学习实例"}
          </PressButton>
        )}
        {!connecting && canRegister && (
          <PressButton
            className="login-mode-switch"
            disabled={busy}
            onClick={() => {
              setRegister(!register);
              setError("");
            }}
          >
            {register ? "返回登录" : "创建账号"}
          </PressButton>
        )}
      </main>
    </div>
  );
}
