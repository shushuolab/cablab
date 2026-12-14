import { getDailyLessonResult } from "./services/lessonSchedule";
import OnboardingCoordinator from "@/components/onboarding/OnboardingCoordinator";
/**
 * Root application component.
 *
 * Sets up React Router with the Layout shell and all page routes.
 * Wrapped in an error boundary for unhandled errors.
 */

import { Component, useEffect, useLayoutEffect, useRef, type ReactNode } from "react";
import {
  BrowserRouter,
  Routes,
  Route,
  Navigate,
  Outlet,
  useLocation,
  useNavigationType,
  useNavigate,
} from "react-router-dom";
import { Capacitor } from "@capacitor/core";
import { App as CapApp } from "@capacitor/app";
import { LocalNotifications } from "@capacitor/local-notifications";
import Layout from "./components/Layout";
import Home from "./pages/Home";
import Resources from "./pages/Resources";
import Login from "./pages/Login";
import NotFound from "./pages/NotFound";
import CreateOutlineGuided from "./pages/CreateOutlineGuided";
import CreateOutlineDone from "./pages/CreateOutlineDone";
import OutlineDetail from "./pages/OutlineDetail";
import GoalMaterials from "./pages/GoalMaterials";
import LearningSession from "./pages/LearningSession";
import SessionSummaryPage from "./pages/SessionSummaryPage";
import Settings from "./pages/Settings";
import MascotSettings from "./pages/MascotSettings";
import About from "./pages/About";
import OpenSource from "./pages/OpenSource";
import Mastery from "./pages/Mastery";
import History from "./pages/History";
import HistoryDetail from "./pages/HistoryDetail";
import HistoryAsk from "./pages/HistoryAsk";
import Bookmarks from "./pages/Bookmarks";
import Account from "./pages/Account";
import KnowledgeGraphPage from "./pages/KnowledgeGraph";
import SceneHub from "./pages/SceneHub";
import Debate from "./pages/Debate";
import DebateLibrary from "./pages/DebateLibrary";
import SceneChat from "./pages/SceneChat";
import LessonPanelPage from "./pages/LessonPanelPage";
import EasyLessonPlayer from "./pages/EasyLessonPlayer";
import ListenedLessons from "./pages/ListenedLessons";
import Toast from "./components/Toast";
import { initLessonNotifications } from "./services/notifications";
import { useToastStore } from "./stores/toast";
import { dispatchBackInterceptors } from "./utils/backIntercept";
import { useAuthStore } from "@/stores/auth";
import { useGuidedOutlineStore } from "@/stores/guidedOutline";

interface ErrorBoundaryState {
  hasError: boolean;
  error: Error | null;
}

class ErrorBoundary extends Component<{ children: ReactNode }, ErrorBoundaryState> {
  state: ErrorBoundaryState = { hasError: false, error: null };

  static getDerivedStateFromError(error: Error): ErrorBoundaryState {
    return { hasError: true, error };
  }

  handleRetry = () => {
    this.setState({ hasError: false, error: null });
  };

  render() {
    if (this.state.hasError) {
      return (
        <div className="error-boundary">
          <div className="error-boundary-icon">&#9888;</div>
          <p className="error-boundary-msg">{this.state.error?.message || "出错了"}</p>
          <button type="button" className="btn-primary" onClick={this.handleRetry}>
            重试
          </button>
        </div>
      );
    }
    return this.props.children;
  }
}

/**
 * Intercepts the Android system back button / gesture in Capacitor.
 *
 * Without this handler, the back gesture calls Activity.finish() and
 * exits the app. The rule is deterministic: on a root tab page, the first
 * back only shows a toast hint — a second back within a short window exits
 * the app (guards against accidentally quitting with a stray swipe);
 * anywhere else, back pops one entry off the router history.
 * (Tab switches use replace, so the history below a root tab is shallow.)
 */
const ROOT_TAB_PATHS = new Set(["/", "/mastery", "/resources", "/scenes", "/settings"]);

/** Window in which two consecutive backs on a root tab exit the app. */
const EXIT_CONFIRM_WINDOW_MS = 2000;

/**
 * Route guard: unauthenticated users can only ever see the login page.
 *
 * `isAuthenticated` is initialized synchronously from localStorage, so a
 * first launch (or a cleared session) lands on /login before any app UI
 * renders. If the session later dies with an auth failure, the auth store
 * redirects to /login itself; the guard covers the initial render.
 */
function RequireAuth() {
  const isAuthenticated = useAuthStore((s) => s.isAuthenticated);
  return isAuthenticated ? <Outlet /> : <Navigate to="/login" replace />;
}

/** Keeps a ref in sync with a value so event-listener callbacks never go stale. */
function useSyncRef<T>(value: T) {
  const ref = useRef(value);
  useLayoutEffect(() => {
    ref.current = value;
  }, [value]);
  return ref;
}

function AndroidBackHandler() {
  const navigate = useNavigate();
  const pathname = useLocation().pathname;
  const pathnameRef = useSyncRef(pathname);
  // Timestamp of the last back press on a root tab; 0 when not pending.
  const lastRootBackAtRef = useRef(0);

  useEffect(() => {
    if (!Capacitor.isNativePlatform()) return;

    const handler = CapApp.addListener("backButton", () => {
      const path = pathnameRef.current;
      // 优先处理当前页面的弹窗。
      if (dispatchBackInterceptors()) return;
      // On the login screen the history stack is always fresh (logouts and
      // first launches land there via full-page navigation), so back exits.
      if (path === "/login") {
        CapApp.exitApp();
        return;
      }
      // Open overlays (pickers, sheets, dialogs) register interceptors and
      // consume the gesture first — back closes the topmost overlay instead
      // of navigating away from the page underneath it.
      if (path && ROOT_TAB_PATHS.has(path)) {
        // Root tab: first back only warns, a second back within the window
        // exits — prevents quitting the app with a stray swipe.
        const now = Date.now();
        if (now - lastRootBackAtRef.current <= EXIT_CONFIRM_WINDOW_MS) {
          CapApp.exitApp();
        } else {
          lastRootBackAtRef.current = now;
          useToastStore.getState().showToast("再按一次返回退出应用");
        }
      } else {
        lastRootBackAtRef.current = 0;
        if (path?.startsWith("/learn/summary/")) {
          navigate("/", { replace: true });
        } else if (path?.startsWith("/outlines/new")) {
          // 创建流程中（点击"确认创建"前）返回一律直接回首页。
          // reset() 轮换 flowId：仍在途的旧请求返回后会被识别为过期流程，
          // 不再写 store、不再跳转（避免用户离开后突然被拽进下一步）。
          // 服务端草稿保留，重进自动续聊。
          useGuidedOutlineStore.getState().reset();
          navigate("/", { replace: true });
        } else if (path?.startsWith("/scenes/lesson/") && (window.history.state?.idx ?? 0) === 0) {
          // 课堂播放器在无应用内历史时（如冷启动直达），兜底回轻松一课列表
          navigate("/scenes/lessons");
        } else {
          window.history.back();
        }
      }
    });

    return () => {
      handler.then((h) => h.remove());
    };
  }, [navigate, pathnameRef]);

  return null;
}

/**
 * Resets the window scroll position on route changes and restores the parent
 * pages of the learning growth flow when the user goes back.
 *
 * Long pages scroll the document (not an inner container), so without this
 * the scroll position leaks across tabs: scroll down on one page, switch to
 * another, and it renders pre-scrolled.
 */
function RouteScroll() {
  const { pathname, key } = useLocation();
  const navigationType = useNavigationType();
  const previousPath = useRef<string | null>(null);
  const positions = useRef(new Map<string, number>());

  useEffect(() => {
    const trackPosition = pathname === "/settings";
    if (previousPath.current !== pathname) {
      const restored = trackPosition && navigationType === "POP" ? positions.current.get(key) : 0;
      window.scrollTo(0, restored ?? 0);
      previousPath.current = pathname;
    }
    if (!trackPosition) return;

    function savePosition() {
      positions.current.set(key, window.scrollY);
    }
    window.addEventListener("scroll", savePosition, { passive: true });
    return () => window.removeEventListener("scroll", savePosition);
  }, [key, navigationType, pathname]);

  return null;
}

/**
 * 预约课堂通知点击 → 直达轻松一课页。
 * 冷启动点击时插件会把 action 缓存到首个 listener 注册, 挂在 BrowserRouter
 * 下即可拿到 navigate; 未登录时 RequireAuth 会自然拦到登录页。
 */
function NotificationTapHandler() {
  const navigate = useNavigate();

  useEffect(() => {
    if (!Capacitor.isNativePlatform()) return;
    const handler = LocalNotifications.addListener("localNotificationActionPerformed", (action) => {
      const extra = action.notification.extra;
      if (extra?.dailyScheduleId && extra?.outlineId) {
        void getDailyLessonResult(String(extra.outlineId))
          .then((result) => {
            if (result.status === "ready" && result.lesson_id)
              navigate(`/scenes/lesson/${result.lesson_id}`);
            else {
              navigate("/scenes/lessons");
              if (result.message) useToastStore.getState().showToast(result.message);
            }
          })
          .catch(() => navigate("/scenes/lessons"));
      } else if (extra?.reservationId) navigate("/scenes/lessons");
    });
    return () => {
      handler.then((h) => h.remove());
    };
  }, [navigate]);

  return null;
}

export default function App() {
  return <AppShell />;
}

function AppShell() {
  const loadUser = useAuthStore((s) => s.loadUser);

  // Restore the current profile if this device already has a session.
  useEffect(() => {
    loadUser();
  }, [loadUser]);

  // Re-sync the user profile when the app returns from
  // background — they may have changed server-side while the app was away,
  // and tab switching alone never re-fetches them.
  useEffect(() => {
    const listenerPromise = CapApp.addListener("resume", () => {
      if (useAuthStore.getState().isAuthenticated) {
        void loadUser();
      }
    });
    return () => {
      void listenerPromise.then((listener) => listener.remove());
    };
  }, [loadUser]);

  // 本地通知渠道 (预约课堂到点提醒): 启动即建, 幂等
  useEffect(() => {
    void initLessonNotifications();
  }, []);

  return (
    <ErrorBoundary>
      <BrowserRouter>
        <AndroidBackHandler />
        <OnboardingCoordinator />
        <NotificationTapHandler />
        <RouteScroll />
        <Routes>
          <Route path="login" element={<Login />} />
          <Route path="open-source" element={<OpenSource />} />
          <Route element={<RequireAuth />}>
            <Route element={<Layout />}>
              <Route index element={<Home />} />
              <Route path="outlines" element={<Home allGoals />} />
              {/* AI 引导式创建是唯一创建入口: /outlines/new 直接重定向到引导页 */}
              <Route path="outlines/new" element={<Navigate to="/outlines/new/guided" replace />} />
              <Route path="outlines/new/guided" element={<CreateOutlineGuided />} />
              <Route path="outlines/new/done" element={<CreateOutlineDone />} />
              <Route path="outlines/:id/knowledge-points" element={<CreateOutlineGuided />} />
              <Route path="outlines/:id/guided" element={<CreateOutlineGuided />} />
              <Route path="outlines/:id" element={<OutlineDetail />} />
              <Route path="outlines/:id/materials" element={<GoalMaterials />} />
              <Route path="outlines/:id/graph" element={<KnowledgeGraphPage />} />
              <Route path="learn/summary/:sessionId" element={<SessionSummaryPage />} />
              <Route path="learn" element={<LearningSession />} />
              <Route path="scenes" element={<SceneHub />} />
              <Route path="scenes/debate" element={<Debate />} />
              <Route path="scenes/debate/library" element={<DebateLibrary />} />
              <Route path="scenes/debate/:debateId" element={<Debate />} />
              <Route path="scenes/lessons" element={<LessonPanelPage />} />
              <Route
                path="scenes/lessons/listened"
                element={<Navigate to="/scenes/lessons/library" replace />}
              />
              <Route path="scenes/lessons/library" element={<ListenedLessons />} />
              <Route path="scenes/flow/chat" element={<SceneChat />} />
              <Route path="scenes/lesson/:lessonId" element={<EasyLessonPlayer />} />
              <Route path="mastery" element={<Mastery />} />
              <Route path="resources" element={<Resources />} />
              <Route path="progress" element={<Navigate to="/mastery" replace />} />
              <Route path="history" element={<History />} />
              <Route path="history/:id" element={<HistoryDetail />} />
              <Route path="history/:id/ask" element={<HistoryAsk />} />
              <Route path="bookmarks" element={<Bookmarks />} />
              <Route path="account" element={<Account />} />
              <Route path="settings" element={<Settings />} />
              <Route path="settings/guide" element={<Navigate to="/settings" replace />} />
              <Route path="settings/mascot" element={<MascotSettings />} />
              <Route path="about" element={<About />} />
              <Route path="*" element={<NotFound />} />
            </Route>
          </Route>
        </Routes>
        <Toast />
      </BrowserRouter>
    </ErrorBoundary>
  );
}
