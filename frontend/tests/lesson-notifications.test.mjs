import assert from "node:assert/strict";
import { test } from "node:test";
import { compileTestModule } from "./helpers/vm-module.mjs";

function loadModule(path, dependencies, globals = {}) {
  const context = {
    exports: {},
    require: (name) => {
      assert.ok(name in dependencies, `Missing mock: ${name}`);
      return dependencies[name];
    },
    Date,
    setTimeout,
    clearTimeout,
    AbortController,
    ...globals,
  };
  compileTestModule(new URL(path, import.meta.url)).runInNewContext(context);
  return context.exports;
}

function notificationFixture() {
  const markers = new Set();
  const pending = new Map();
  const delivered = new Map();
  const schedules = [];
  const state = {
    reservations: [],
    rules: [],
    offline: false,
    beforeSchedule: null,
    exact: "granted",
    settingsOpened: 0,
  };
  const dependencies = {
    "@capacitor/core": {
      Capacitor: { isNativePlatform: () => true, getPlatform: () => "android" },
    },
    "./lessonSchedule": { listLessonSchedules: async () => state.rules },
    "./lessonReservation": {
      listReservations: async () => {
        if (state.offline) throw new Error("offline");
        return state.reservations;
      },
    },
    "@/utils/firstRun": {
      isFirstRun: (key) => !markers.has(key),
      markRun: (key) => markers.add(key),
      pruneRunsBefore: () => {},
    },
    "@capacitor/local-notifications": {
      LocalNotifications: {
        checkPermissions: async () => ({ display: "granted" }),
        checkExactNotificationSetting: async () => ({ exact_alarm: state.exact }),
        changeExactNotificationSetting: async () => {
          state.settingsOpened++;
          return { exact_alarm: state.exact };
        },
        schedule: async ({ notifications }) => {
          if (state.beforeSchedule) await state.beforeSchedule();
          for (const n of notifications) {
            schedules.push(n);
            pending.set(n.id, n);
          }
        },
        getPending: async () => ({ notifications: [...pending.values()] }),
        cancel: async ({ notifications }) => notifications.forEach((n) => pending.delete(n.id)),
        getDeliveredNotifications: async () => ({ notifications: [...delivered.values()] }),
        removeDeliveredNotifications: async ({ notifications }) =>
          notifications.forEach((n) => delivered.delete(n.id)),
      },
    },
  };
  const reload = () => loadModule("../src/services/notifications.ts", dependencies);
  return { service: reload(), reload, state, pending, delivered, schedules };
}

const reservation = (overrides = {}) => ({
  id: "reservation-a",
  kp_title: "测试课堂",
  scheduled_at: new Date(Date.now() + 3600_000).toISOString(),
  status: "ready",
  lesson_id: "lesson-a",
  ...overrides,
});

test("已就绪未播放仍排提醒, 重复同步不会重复排程", async () => {
  const f = notificationFixture();
  f.state.reservations = [reservation()];
  await f.service.syncReservationNotifications();
  await f.service.syncReservationNotifications();
  assert.equal(f.pending.size, 1);
  assert.equal(f.schedules.length, 1);
});

test("播放取消对应提醒和通知栏消息, 保留其他课堂", async () => {
  const f = notificationFixture();
  f.state.reservations = [
    reservation(),
    reservation({ id: "reservation-b", lesson_id: "lesson-b" }),
  ];
  await f.service.syncReservationNotifications();
  for (const [id, n] of f.pending) f.delivered.set(id, n);
  await f.service.cancelLessonNotification("lesson-a");
  assert.equal(f.pending.size, 1);
  assert.equal(f.delivered.size, 1);
  assert.equal([...f.pending.values()][0].extra.lessonId, "lesson-b");
  await f.service.syncReservationNotifications();
  await f.reload().syncReservationNotifications();
  assert.equal(f.schedules.length, 2, "刷新或重启后不重新排回已播放提醒");
});

test("旧通知缺少课堂映射时通过预约接口取消", async () => {
  const f = notificationFixture();
  await f.service.scheduleReservationNotification(reservation({ lesson_id: null }));
  f.state.reservations = [reservation()];
  await f.service.cancelLessonNotification("lesson-a");
  assert.equal(f.pending.size, 0);
});

test("已有本机课堂映射时离线播放也取消提醒", async () => {
  const f = notificationFixture();
  await f.service.scheduleReservationNotification(reservation());
  f.state.offline = true;
  await f.service.cancelLessonNotification("lesson-a");
  assert.equal(f.pending.size, 0);
});

test("已经过点但系统尚未投递的提醒保留至播放再取消", async () => {
  const f = notificationFixture();
  await f.service.scheduleReservationNotification(reservation());
  f.state.reservations = [
    reservation({ scheduled_at: new Date(Date.now() - 60_000).toISOString() }),
  ];
  await f.service.syncReservationNotifications();
  assert.equal(f.pending.size, 1);
  assert.equal(f.schedules.length, 1);
  await f.service.cancelLessonNotification("lesson-a");
  assert.equal(f.pending.size, 0);
});

test("播放与正在执行的排程竞争时最终取消, 不影响后续队列", async () => {
  const f = notificationFixture();
  let release;
  let entered;
  const scheduled = new Promise((resolve) => (entered = resolve));
  const gate = new Promise((resolve) => (release = resolve));
  f.state.beforeSchedule = async () => {
    entered();
    await gate;
  };
  f.state.reservations = [reservation()];
  const sync = f.service.syncReservationNotifications();
  await scheduled;
  const cancel = f.service.cancelLessonNotification("lesson-a");
  release();
  await Promise.all([sync, cancel]);
  await f.service.syncReservationNotifications();
  assert.equal(f.pending.size, 0);
});

test("失败预约清除提醒, 列表缺席不误删其他提醒", async () => {
  const f = notificationFixture();
  await f.service.scheduleReservationNotification(reservation());
  await f.service.syncReservationNotifications();
  assert.equal(f.pending.size, 1);
  f.state.reservations = [reservation({ status: "failed" })];
  await f.service.syncReservationNotifications();
  assert.equal(f.pending.size, 0);
});

test("播放器真正开始播放时才取消, 缓冲或播放失败不取消", async () => {
  const cancelled = [];
  const audios = [];
  class FakeAudio {
    listeners = {};
    paused = true;
    duration = 60;
    currentTime = 0;
    constructor() {
      audios.push(this);
    }
    addEventListener(name, callback) {
      this.listeners[name] = callback;
    }
    play() {
      return Promise.reject(new Error("blocked"));
    }
    pause() {}
    removeAttribute() {}
    load() {}
  }
  const dependencies = {
    zustand: {
      create: (init) => {
        let state;
        const store = { getState: () => state, setState: (next) => Object.assign(state, next) };
        state = init(store.setState, store.getState);
        return store;
      },
    },
    "@capacitor/app": { App: { addListener: async () => {} } },
    "@/services/api": {},
    "@/services/easyLesson": { markPlaybackStarted: async () => {} },
    "@/services/notifications": { cancelLessonNotification: (id) => cancelled.push(id) },
    "@/stores/toast": {},
    "@/utils/audioCache": {
      getCachedAudio: async () => new Blob(),
      getCachedTimeline: async () => [],
    },
    "@/utils/listenCoverage": { loadCoverage: () => ({ reported: true }) },
  };
  const { useLessonPlayerStore } = loadModule("../src/stores/lessonPlayer.ts", dependencies, {
    Audio: FakeAudio,
    Blob,
    URL,
  });
  useLessonPlayerStore.getState().playLesson("lesson-a", { lesson_date: "2026-10-26" });
  await new Promise((resolve) => setImmediate(resolve));
  const audio = audios[0];
  assert.ok(audio);
  audio.listeners.loadedmetadata();
  await Promise.resolve();
  assert.equal(cancelled.length, 0);
  audio.listeners.playing();
  audio.listeners.playing();
  assert.deepEqual(cancelled, ["lesson-a"], "首次真正播放时取消一次");
});

test("精确提醒未授权时后台同步不排程、不弹设置页", async () => {
  const f = notificationFixture();
  f.state.exact = "denied";
  f.state.reservations = [reservation()];
  await f.service.syncReservationNotifications();
  assert.equal(f.pending.size, 0);
  assert.equal(f.state.settingsOpened, 0);
  assert.equal(await f.service.ensureExactNotificationPermission(), false);
  assert.equal(f.state.settingsOpened, 1);
});

test("旧非精确提醒升级为精确闹钟, 授权后只补排一次", async () => {
  const f = notificationFixture();
  await f.service.scheduleReservationNotification(reservation());
  const existing = [...f.pending.values()][0];
  delete existing.extra.exactReminder;
  existing.isExactNotification = false;
  f.state.reservations = [reservation()];
  await f.service.syncReservationNotifications();
  await f.service.syncReservationNotifications();
  assert.equal(f.schedules.length, 2);
  const notification = [...f.pending.values()][0];
  assert.equal(notification.isExactNotification, true);
  assert.equal(notification.isExactMandatory, true);
  assert.equal(notification.schedule.allowWhileIdle, true);
});

test("每日预约使用独立重复提醒，关闭规则会清除提醒", async () => {
  const f = notificationFixture();
  f.state.rules = [
    {
      id: "rule-a",
      outline_id: "outline-a",
      domain: "日常英语",
      enabled: true,
      target_active: true,
      next_scheduled_at: new Date(Date.now() + 3600000).toISOString(),
    },
  ];
  await f.service.syncDailyLessonNotifications();
  assert.equal(f.pending.size, 1);
  const notice = [...f.pending.values()][0];
  assert.equal(notice.schedule.repeats, true);
  assert.equal(notice.title, "到收听时间了");
  f.state.rules[0].enabled = false;
  await f.service.syncDailyLessonNotifications();
  assert.equal(f.pending.size, 0);
});
