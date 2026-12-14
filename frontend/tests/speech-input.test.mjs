import assert from "node:assert/strict";
import { test } from "node:test";
import { compileTestModule } from "./helpers/vm-module.mjs";

const deferred = () => {
  let resolve;
  const promise = new Promise((done) => {
    resolve = done;
  });
  return { promise, resolve };
};

function fixture() {
  const permissions = [],
    contexts = [],
    sockets = [],
    failures = [];
  let refreshes = 0;
  class AudioContext {
    state = "running";
    sampleRate = 16000;
    destination = {};
    constructor() {
      contexts.push(this);
    }
    close() {
      this.state = "closed";
      return Promise.resolve();
    }
    createMediaStreamSource() {
      return { connect() {} };
    }
    createScriptProcessor() {
      return (this.processor = { connect() {}, disconnect() {}, onaudioprocess: null });
    }
  }
  class WebSocket {
    static OPEN = 1;
    readyState = 1;
    bufferedAmount = 0;
    sent = [];
    constructor(url) {
      this.url = String(url);
      sockets.push(this);
      queueMicrotask(() => this.message({ type: "ready" }));
    }
    message(message) {
      this.onmessage?.({ data: JSON.stringify(message) });
    }
    send(data) {
      this.sent.push(typeof data === "string" ? JSON.parse(data) : data);
    }
    close() {
      this.readyState = 3;
      this.onclose?.({ code: 1000 });
    }
  }
  const dependencies = {
    "@/services/api": { API_BASE_URL: "https://api.example.test" },
    "@/stores/auth": {
      useAuthStore: {
        getState: () => ({
          accessToken: "test",
          refreshAccessToken: async () => {
            refreshes++;
            return "ok";
          },
        }),
      },
    },
  };
  const context = {
    exports: {},
    require: (name) => dependencies[name],
    AudioContext,
    WebSocket,
    URL,
    DOMException,
    setTimeout,
    clearTimeout,
    DataView,
    ArrayBuffer,
    Promise,
    navigator: {
      mediaDevices: {
        getUserMedia: () => {
          const permission = deferred();
          permissions.push(permission);
          return permission.promise;
        },
      },
    },
  };
  compileTestModule(new URL("../src/services/speechInput.ts", import.meta.url)).runInNewContext(
    context,
  );
  const create = () =>
    new context.exports.SpeechInputSession((error) => failures.push(error.message));
  const stream = () => {
    const track = {
      stopped: 0,
      stop() {
        this.stopped++;
      },
    };
    return { track, getTracks: () => [track] };
  };
  const capture = () =>
    contexts.at(-1).processor.onaudioprocess({
      inputBuffer: { getChannelData: () => new Float32Array(4096).fill(0.5) },
      outputBuffer: { getChannelData: () => new Float32Array(4096) },
    });
  return {
    create,
    permissions,
    contexts,
    sockets,
    failures,
    stream,
    capture,
    refreshes: () => refreshes,
  };
}

test("release during permission prompt stops a late microphone and never opens a socket", async () => {
  const f = fixture(),
    session = f.create(),
    stream = f.stream();
  const start = session.start();
  session.cancel();
  f.permissions[0].resolve(stream);
  await assert.rejects(start, /取消/);
  assert.equal(stream.track.stopped, 1);
  assert.equal(f.contexts[0].state, "closed");
  assert.equal(f.sockets.length, 0);
  assert.deepEqual(f.failures, []);
});

test("finish flushes PCM once, waits for final corrected text, and releases capture immediately", async () => {
  const f = fixture(),
    session = f.create(),
    stream = f.stream();
  const start = session.start();
  f.permissions[0].resolve(stream);
  await start;
  f.capture();
  const socket = f.sockets[0];
  socket.message({ type: "partial", text: "分母是A" });
  socket.message({ type: "partial", text: "分母是B" });
  const final = session.finish();
  assert.equal(session.finish(), final);
  assert.equal(stream.track.stopped, 1);
  assert.equal(socket.sent.filter((item) => item.type === "end").length, 1);
  const pcm = new DataView(socket.sent[0]);
  assert.equal(pcm.getInt16(0, true), 16383);
  socket.message({ type: "final", text: " 分母是B。 " });
  assert.equal(await final, "分母是B。");
  assert.equal(socket.readyState, 3);
  assert.deepEqual(f.failures, []);
});

test("cancel sends no end marker and cannot affect a separate newer session", async () => {
  const f = fixture(),
    first = f.create(),
    oldStream = f.stream();
  let start = first.start();
  f.permissions[0].resolve(oldStream);
  await start;
  f.capture();
  first.cancel();
  first.cancel();
  assert.equal(f.sockets[0].sent.filter((item) => item.type === "cancel").length, 1);
  assert.equal(f.sockets[0].sent.filter((item) => item.type === "end").length, 0);
  const second = f.create(),
    newStream = f.stream();
  start = second.start();
  f.permissions[1].resolve(newStream);
  await start;
  assert.equal(newStream.track.stopped, 0);
  second.cancel();
});

test("provider error rejects final and retains latest text for recovery", async () => {
  const f = fixture(),
    session = f.create(),
    stream = f.stream();
  const start = session.start();
  f.permissions[0].resolve(stream);
  await start;
  f.capture();
  f.sockets[0].message({ type: "partial", text: "尚未完成的内容" });
  const final = session.finish();
  f.sockets[0].message({ type: "error", message: "识别中断" });
  await assert.rejects(final, /识别中断/);
  assert.equal(session.latestText, "尚未完成的内容");
  assert.deepEqual(f.failures, ["识别中断"]);
  assert.equal(stream.track.stopped, 1);
});

test("an unexpected final before release is never accepted", async () => {
  const f = fixture(),
    session = f.create(),
    stream = f.stream();
  const start = session.start();
  f.permissions[0].resolve(stream);
  await start;
  f.sockets[0].message({ type: "final", text: "不应发送" });
  await assert.rejects(session.finish(), /意外结束/);
  assert.equal(stream.track.stopped, 1);
});

test("empty capture cannot send an end marker or successful transcription", async () => {
  const f = fixture(),
    session = f.create(),
    stream = f.stream();
  const start = session.start();
  f.permissions[0].resolve(stream);
  await start;
  await assert.rejects(session.finish(), /未录到语音/);
  assert.equal(
    f.sockets[0].sent.some((item) => item.type === "end"),
    false,
  );
  assert.equal(stream.track.stopped, 1);
});
