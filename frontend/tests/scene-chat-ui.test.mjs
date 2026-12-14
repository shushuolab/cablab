import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import {
  act,
  fireEvent,
  mockApi,
  render,
  screen,
  userEvent,
  waitFor,
  within,
} from "./helpers/browser.mjs";

const { default: SceneChat } = await import("../src/pages/SceneChat.tsx");
const { useAuthStore } = await import("../src/stores/auth.ts");
const { useToastStore } = await import("../src/stores/toast.ts");

globalThis.matchMedia = window.matchMedia;
window.HTMLElement.prototype.scrollTo = function ({ top }) {
  this.scrollTop = top;
};
window.Range.prototype.getBoundingClientRect = () => new window.DOMRect();

const connections = [];
const contexts = [];
const audioReplies = [];
globalThis.WebSocket = class {
  static OPEN = 1;
  constructor(address) {
    this.url = new URL(address);
    this.readyState = 0;
    this.messages = [];
    this.closed = false;
    connections.push(this);
  }
  open() {
    this.readyState = WebSocket.OPEN;
    this.onopen?.();
  }
  receive(type, data) {
    this.onmessage?.({ data: JSON.stringify({ type, data }) });
  }
  send(message) {
    this.messages.push(JSON.parse(message));
  }
  close() {
    this.readyState = 3;
    this.closed = true;
  }
  serverClose(code) {
    this.close();
    this.onclose?.({ code });
  }
};
globalThis.AudioContext = class {
  constructor() {
    this.state = "running";
    this.processor = { connect() {}, disconnect() {} };
    contexts.push(this);
  }
  createMediaStreamSource() {
    return { connect() {} };
  }
  createScriptProcessor() {
    return this.processor;
  }
  async close() {
    this.state = "closed";
  }
};
globalThis.Audio = class {
  constructor(url) {
    this.src = url;
    this.currentTime = 0;
    this.paused = true;
    audioReplies.push(this);
  }
  async play() {
    this.paused = false;
    this.onplaying?.();
  }
  pause() {
    this.paused = true;
    this.onpause?.();
  }
};

const weak = {
  outline_id: "photography",
  outline_domain: "摄影",
  kp_id: "aperture",
  kp_title: "光圈",
  kp_description: "影响曝光与景深",
};
const profile = { id: "learner", nickname: "学习者", username: "demo", level: 1 };

function apiFixtures(overrides) {
  return {
    "GET /api/v1/outlines/weak-kp": weak,
    ...overrides,
  };
}

function renderVoice() {
  render(
    h(
      MemoryRouter,
      { initialEntries: ["/scenes/flow/chat"] },
      h(
        Routes,
        null,
        h(Route, { path: "/scenes/flow/chat", element: h(SceneChat) }),
        h(Route, { path: "/scenes", element: h("h1", null, "场景列表") }),
      ),
    ),
  );
  return userEvent.setup();
}

async function start(user) {
  const button = await screen.findByRole("button", { name: "开始对话" });
  await waitFor(() => assert.equal(button.disabled, false));
  await user.click(button);
  await waitFor(() => assert.equal(connections.length, 1));
  await act(async () => connections[0].open());
  assert.equal(screen.getByRole("button", { name: "按住说话" }).disabled, false);
  return connections[0];
}

function mediaDevices(getUserMedia) {
  Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: { getUserMedia } });
}

function microphone() {
  const track = {
    stops: 0,
    stop() {
      this.stops++;
    },
  };
  return { track, stream: { getTracks: () => [track] } };
}

function recordPcm(context) {
  context.processor.onaudioprocess({
    inputBuffer: { getChannelData: () => new Float32Array([0.25, 0.5, -0.5]) },
    outputBuffer: { getChannelData: () => new Float32Array(3) },
  });
}

afterEach(() => {
  connections.length = 0;
  contexts.length = 0;
  audioReplies.length = 0;
  delete navigator.mediaDevices;
  useAuthStore.setState(useAuthStore.getInitialState());
  useToastStore.setState(useToastStore.getInitialState());
});

test("setup picks a topic and style without loading or sending a voice choice", async () => {
  useAuthStore.getState().login("voice-access", "voice-refresh", profile);
  localStorage.setItem("scene_chat_voice_type", "removed-voice");
  mockApi(
    apiFixtures({
      "GET /api/v1/outlines": {
        outlines: [
          { id: "photography", domain: "摄影", status: "active" },
          { id: "archived", domain: "旧课", status: "archived" },
        ],
      },
      "GET /api/v1/outlines/photography": {
        knowledge_points: [
          { id: "aperture", title: "光圈", mastery_tag: "mastered" },
          { id: "shutter", title: "快门速度", mastery_tag: "partial" },
        ],
      },
    }),
  );
  const user = renderVoice();
  assert.equal(screen.queryByRole("button", { name: "选择音色" }), null);
  await user.click(screen.getByRole("button", { name: "选择知识点" }));
  const topics = within(screen.getByRole("dialog", { name: "选择知识点" }));
  await user.click(await topics.findByRole("button", { name: "摄影" }));
  assert.ok(topics.queryByRole("button", { name: "旧课" }) === null);
  await user.click(topics.getByRole("button", { name: "快门速度" }));
  await user.click(screen.getByRole("button", { name: /深入追问/ }));
  const socket = await start(user);
  assert.equal(socket.url.pathname, "/api/v1/ws/voice-chat");
  assert.deepEqual(Object.fromEntries(socket.url.searchParams), {
    token: "voice-access",
    outline_id: "photography",
    kp_id: "shutter",
    style: "mentor",
  });
  assert.ok(screen.queryByRole("group", { name: "交流风格" }) === null);
  assert.ok(screen.queryByRole("button", { name: "选择知识点" }) === null);
  assert.deepEqual(socket.messages, []);
  assert.equal(connections.length, 1);
  await user.click(screen.getByRole("button", { name: "结束对话" }));
  assert.ok(screen.getByRole("heading", { name: "场景列表" }));
  assert.equal(socket.closed, true);
});

test("voice gestures cancel or send one audio turn and preserve the rendered transcript and replay", async () => {
  mockApi(apiFixtures());
  const mic = microphone();
  mediaDevices(async () => mic.stream);
  const user = renderVoice();
  const socket = await start(user);
  const voiceButton = screen.getByRole("button", { name: "按住说话" });
  fireEvent.touchStart(voiceButton, { touches: [{ clientY: 180 }] });
  await waitFor(() => assert.ok(contexts[0]?.processor.onaudioprocess));
  fireEvent.touchMove(voiceButton, { touches: [{ clientY: 80 }] });
  assert.ok(screen.getByRole("button", { name: "松开取消" }));
  fireEvent.touchEnd(voiceButton);
  assert.deepEqual(
    socket.messages.map(({ type }) => type),
    ["audio_cancel"],
  );
  fireEvent.keyDown(voiceButton, { key: " " });
  await waitFor(() => assert.ok(contexts[1]?.processor.onaudioprocess));
  recordPcm(contexts[1]);
  fireEvent.keyUp(voiceButton, { key: " " });
  fireEvent.keyUp(voiceButton, { key: " " });
  await waitFor(() =>
    assert.deepEqual(
      socket.messages.map(({ type }) => type),
      ["audio_cancel", "audio_chunk", "audio_end"],
    ),
  );
  assert.equal(mic.track.stops, 2);
  assert.equal(contexts[1].state, "closed");

  await act(async () => {
    socket.receive("asr_text", "光圈影响景深吗？");
    socket.receive("llm_text", "会影响。\n\n还要考虑拍摄距离。");
    socket.receive("subtitle", { text: "会影响。", start: 0, end: 2 });
    socket.receive("audio_chunk", btoa("fake mp3 bytes"));
    socket.receive("audio_end");
  });
  assert.equal(audioReplies.length, 1);
  assert.equal(voiceButton.disabled, true);
  await act(async () => audioReplies[0].onended());
  await user.click(screen.getByRole("button", { name: "查看文字" }));
  const transcript = within(screen.getByRole("dialog", { name: "对话文字" }));
  assert.ok(transcript.getByText("光圈影响景深吗？"));
  assert.ok(transcript.getByText("还要考虑拍摄距离。"));
  await user.click(transcript.getByRole("button", { name: "重新播放" }));
  assert.equal(audioReplies.length, 2);
  assert.ok(transcript.getByRole("button", { name: "停止播放" }));
  await user.click(transcript.getByRole("button", { name: "收起文字，继续对话" }));
  assert.equal(audioReplies[1].paused, true);
  assert.ok(screen.queryByRole("dialog") === null);
  assert.equal(voiceButton.disabled, false);
});

test("a cancelled pending microphone permission cannot send a late utterance", async () => {
  mockApi(apiFixtures());
  const mic = microphone();
  let permit;
  const permission = new Promise((resolve) => {
    permit = resolve;
  });
  mediaDevices(() => permission);
  const user = renderVoice();
  const socket = await start(user);
  const voiceButton = screen.getByRole("button", { name: "按住说话" });
  fireEvent.touchStart(voiceButton, { touches: [{ clientY: 180 }] });
  await waitFor(() => assert.equal(contexts.length, 1));
  fireEvent.touchCancel(voiceButton);
  await act(async () => permit(mic.stream));
  assert.equal(mic.track.stops, 1);
  assert.deepEqual(socket.messages, []);
  assert.equal(contexts[0].state, "closed");
  assert.equal(voiceButton.disabled, false);
});

function mediaSourceFixture(t, { failSource = false, failAppend = false } = {}) {
  const sources = [];
  const revoked = new Set();
  const createObjectURL = URL.createObjectURL.bind(URL);
  class MediaSourceFixture extends window.EventTarget {
    static isTypeSupported(type) {
      return type === "audio/mpeg";
    }
    readyState = "closed";
    data = [];
    ended = false;
    buffer = new window.EventTarget();
    constructor() {
      super();
      this.url = `blob:voice-stream-${sources.length}`;
      this.buffer.updating = false;
      this.buffer.appendBuffer = (data) => {
        if (failAppend) throw new Error("decoder cannot accept this segment");
        assert.equal(this.buffer.updating, false);
        this.buffer.updating = true;
        this.data.push([...data]);
      };
      sources.push(this);
    }
    addSourceBuffer(type) {
      assert.equal(type, "audio/mpeg");
      if (failSource) throw new Error("runtime codec unavailable");
      return this.buffer;
    }
    open() {
      this.readyState = "open";
      this.dispatchEvent(new Event("sourceopen"));
    }
    flush() {
      this.buffer.updating = false;
      this.buffer.dispatchEvent(new Event("updateend"));
    }
    endOfStream() {
      assert.equal(this.buffer.updating, false);
      this.ended = true;
      this.readyState = "ended";
    }
  }
  globalThis.MediaSource = MediaSourceFixture;
  t.after(() => delete globalThis.MediaSource);
  t.mock.method(URL, "createObjectURL", (source) =>
    source instanceof MediaSourceFixture ? source.url : createObjectURL(source),
  );
  const origRevoke = URL.revokeObjectURL.bind(URL);
  t.mock.method(URL, "revokeObjectURL", (url) => {
    revoked.add(url);
    origRevoke(url);
  });
  return { revoked, sources };
}

test("streamed speech appends one MP3 timeline in order and releases the previous audio on the next reply", async (t) => {
  const { revoked, sources } = mediaSourceFixture(t);
  mockApi(apiFixtures());
  const user = renderVoice();
  const socket = await start(user);
  await act(async () => {
    socket.receive("llm_text", "越接近被摄物，通常景深越浅。");
    socket.receive("audio_chunk", btoa("first"));
    socket.receive("audio_chunk", btoa("second"));
    socket.receive("audio_end");
  });
  const [stream] = sources;
  assert.equal(audioReplies.length, 1);
  assert.equal(audioReplies[0].paused, true);
  assert.deepEqual(stream.data, []);
  await act(async () => stream.open());
  assert.equal(audioReplies[0].paused, false);
  assert.deepEqual(stream.data, [[...Buffer.from("first")]]);
  assert.equal(stream.ended, false);
  await act(async () => stream.flush());
  assert.deepEqual(stream.data, [[...Buffer.from("first")], [...Buffer.from("second")]]);
  assert.equal(stream.ended, false);
  await act(async () => stream.flush());
  assert.equal(stream.ended, true);
  assert.equal(screen.getByRole("button", { name: "按住说话" }).disabled, true);

  await act(async () => socket.receive("llm_text", "我们继续看实际拍摄。"));
  assert.equal(audioReplies[0].paused, true);
  assert.equal(audioReplies[0].src, "");
  assert.ok(revoked.has(stream.url));
  await act(async () => socket.receive("audio_end"));
  await user.click(screen.getByRole("button", { name: "查看文字" }));
  const transcript = within(screen.getByRole("dialog", { name: "对话文字" }));
  assert.ok(transcript.getByText("越接近被摄物，通常景深越浅。"));
  assert.ok(transcript.getByText("我们继续看实际拍摄。"));
  await user.click(transcript.getByRole("button", { name: "重新播放" }));
  assert.equal(audioReplies.length, 2);
  const replayUrl = audioReplies[1].src;
  await user.click(transcript.getByRole("button", { name: "收起文字，继续对话" }));
  await user.click(screen.getByRole("button", { name: "结束对话" }));
  assert.ok(revoked.has(replayUrl));
  assert.ok(socket.closed);
});

test("a browser that rejects the streaming codec plays the completed MP3 once", async (t) => {
  const { revoked, sources } = mediaSourceFixture(t, { failSource: true });
  t.mock.method(console, "error", () => {});
  mockApi(apiFixtures());
  const user = renderVoice();
  const socket = await start(user);
  await act(async () => {
    socket.receive("llm_text", "景深由多个因素共同决定。");
    socket.receive("audio_chunk", btoa("complete"));
    socket.receive("audio_end");
  });
  const [stream] = sources;
  await act(async () => stream.open());
  assert.ok(revoked.has(stream.url));
  assert.equal(audioReplies[0].paused, true);
  assert.equal(audioReplies.length, 2);
  assert.equal(audioReplies[1].paused, false);
  await act(async () => audioReplies[1].onerror(new Event("error")));
  assert.equal(useToastStore.getState().message, "语音播放失败，可在文字面板重新播放");
  await user.click(screen.getByRole("button", { name: "查看文字" }));
  await user.click(screen.getByRole("button", { name: "重新播放" }));
  assert.equal(audioReplies.length, 3);
  assert.equal(audioReplies[2].src, audioReplies[1].src);
});

test("a rejected streamed audio segment keeps the recorded reply available for replay", async (t) => {
  const { revoked, sources } = mediaSourceFixture(t, { failAppend: true });
  mockApi(apiFixtures());
  const user = renderVoice();
  const socket = await start(user);
  await act(async () => {
    socket.receive("llm_text", "收小光圈通常会扩大景深。");
    socket.receive("audio_chunk", btoa("recording"));
    sources[0].open();
    socket.receive("audio_end");
  });
  assert.ok(revoked.has(sources[0].url));
  assert.equal(audioReplies[0].paused, true);
  assert.equal(useToastStore.getState().message, "语音播放失败，可在文字面板重新播放");
  assert.equal(screen.getByRole("button", { name: "按住说话" }).disabled, false);
  await user.click(screen.getByRole("button", { name: "查看文字" }));
  await user.click(screen.getByRole("button", { name: "重新播放" }));
  assert.equal(audioReplies.length, 2);
  assert.equal(audioReplies[1].paused, false);
});

test("timed-out voice turns stop capture and require leaving before a new conversation", async (t) => {
  let expire;
  const setTimeout = window.setTimeout.bind(window);
  const clearTimeout = window.clearTimeout.bind(window);
  t.mock.method(window, "setTimeout", (callback, delay, ...args) => {
    if (delay !== 45000) return setTimeout(callback, delay, ...args);
    expire = callback;
    return -1;
  });
  t.mock.method(window, "clearTimeout", (id) => {
    if (id === -1) expire = null;
    else clearTimeout(id);
  });
  mockApi(apiFixtures());
  const mic = microphone();
  mediaDevices(async () => mic.stream);
  const user = renderVoice();
  const socket = await start(user);
  const talk = screen.getByRole("button", { name: "按住说话" });
  fireEvent.mouseDown(talk, { button: 0, clientY: 180 });
  await waitFor(() => assert.ok(contexts[0]?.processor.onaudioprocess));
  recordPcm(contexts[0]);
  fireEvent.mouseUp(talk);
  await waitFor(() =>
    assert.deepEqual(
      socket.messages.map(({ type }) => type),
      ["audio_chunk", "audio_end"],
    ),
  );
  assert.equal(mic.track.stops, 1);
  await act(async () => expire());
  const disconnected = within(screen.getByRole("alertdialog", { name: "连接已断开" }));
  assert.equal(talk.disabled, true);
  await user.click(disconnected.getByRole("button", { name: "返回场景" }));
  assert.ok(screen.getByRole("heading", { name: "场景列表" }));
  assert.ok(socket.closed);
  assert.equal(connections.length, 1);
});

test("a rejected socket token refreshes once, then denial exits without a reconnect loop", async (t) => {
  t.mock.method(console, "error", () => {});
  useAuthStore.getState().login("old-token", "voice-refresh", profile);
  let refreshes = 0;
  mockApi(
    apiFixtures({
      "POST /api/v1/auth/refresh": async (request) => {
        refreshes++;
        assert.deepEqual(await request.json(), { refresh_token: "voice-refresh" });
        return { access_token: "renewed-token", refresh_token: "renewed-refresh" };
      },
    }),
  );
  const user = renderVoice();
  const first = await start(user);
  await act(async () => first.serverClose(4001));
  await waitFor(() => assert.equal(connections.length, 2));
  const next = connections[1];
  assert.equal(next.url.searchParams.get("token"), "renewed-token");
  assert.equal(localStorage.getItem("refresh_token"), "renewed-refresh");
  await act(async () => next.serverClose(4003));
  const dialog = within(screen.getByRole("alertdialog", { name: "连接已断开" }));
  await user.click(dialog.getByRole("button", { name: "返回场景" }));
  assert.ok(screen.getByRole("heading", { name: "场景列表" }));
  assert.equal(refreshes, 1);
  assert.equal(connections.length, 2);
});

test("mic denial and silent input clear the active turn without leaking capture", async (t) => {
  t.mock.method(console, "error", () => {});
  mockApi(apiFixtures());
  const mic = microphone();
  const user = renderVoice();
  const socket = await start(user);
  const talk = screen.getByRole("button", { name: "按住说话" });
  mediaDevices(async () => {
    throw new Error("permission denied");
  });
  fireEvent.touchStart(talk, { touches: [{ clientY: 180 }] });
  await waitFor(() =>
    assert.equal(useToastStore.getState().message, "录音启动失败，请检查麦克风权限"),
  );
  fireEvent.touchEnd(talk);
  assert.equal(contexts[0].state, "closed");
  assert.deepEqual(socket.messages, []);

  mediaDevices(async () => mic.stream);
  fireEvent.touchStart(talk, { touches: [{ clientY: 180 }] });
  await waitFor(() => assert.ok(contexts[1]?.processor.onaudioprocess));
  fireEvent.touchEnd(talk);
  await waitFor(() => assert.equal(useToastStore.getState().message, "未听清，请按住后再说一次"));
  assert.equal(mic.track.stops, 1);
  assert.equal(talk.disabled, false);

  fireEvent.touchStart(talk, { touches: [{ clientY: 180 }] });
  await waitFor(() => assert.ok(contexts[2]?.processor.onaudioprocess));
  recordPcm(contexts[2]);
  fireEvent.touchEnd(talk);
  await waitFor(() => assert.equal(socket.messages.at(-1)?.type, "audio_end"));
});

test("a failed suggested topic can be recovered by selecting an active goal and opening its untried point", async () => {
  let lists = 0;
  mockApi(
    apiFixtures({
      "GET /api/v1/outlines/weak-kp": () => new Response(null, { status: 404 }),
      "GET /api/v1/outlines": () => {
        lists++;
        if (lists === 1) return new Response(null, { status: 503 });
        if (lists === 2) return { outlines: [] };
        return { outlines: [{ id: "photography", domain: "摄影", status: "active" }] };
      },
      "GET /api/v1/outlines/photography": {
        knowledge_points: [{ id: "shutter", title: "快门速度", mastery_tag: "new" }],
      },
    }),
  );
  const user = renderVoice();
  assert.ok(await screen.findByText("重新选择知识点"));
  assert.equal(screen.getByRole("button", { name: "开始对话" }).disabled, true);
  const select = screen.getByRole("button", { name: "选择知识点" });
  for (const message of ["知识点加载失败，请关闭后重试", "暂无活跃目标"]) {
    await user.click(select);
    assert.ok(await screen.findByText(message));
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "关闭" }));
  }
  await user.click(select);
  const goal = await screen.findByRole("button", { name: "摄影" });
  await user.click(goal);
  assert.equal(goal.getAttribute("aria-expanded"), "true");
  await user.click(goal);
  assert.equal(goal.getAttribute("aria-expanded"), "false");
  await user.click(goal);
  await user.click(screen.getByRole("button", { name: "快门速度" }));
  const socket = await start(user);
  assert.equal(socket.url.searchParams.get("kp_id"), "shutter");
  assert.equal(socket.url.searchParams.get("outline_id"), "photography");
});
