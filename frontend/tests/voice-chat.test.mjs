import assert from "node:assert/strict";
import { test } from "node:test";
import { compileTestModule } from "./helpers/vm-module.mjs";

function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => {
    resolve = yes;
    reject = no;
  });
  return { promise, resolve, reject };
}

function fixture() {
  const permissions = [],
    contexts = [],
    sent = [];
  class AudioContext {
    constructor() {
      this.state = "running";
      this.destination = {};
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
      this.processor = { connect() {}, disconnect() {} };
      return this.processor;
    }
  }
  const dependencies = {
    "@/services/api": { API_BASE_URL: "http://localhost:8000" },
    "@/stores/auth": { useAuthStore: { getState: () => ({ accessToken: "fixture" }) } },
  };
  const context = {
    exports: {},
    require: (name) => {
      assert.ok(name in dependencies);
      return dependencies[name];
    },
    navigator: {
      mediaDevices: {
        getUserMedia: () => {
          const pending = deferred();
          permissions.push(pending);
          return pending.promise;
        },
      },
    },
    AudioContext,
    WebSocket: { OPEN: 1 },
    setTimeout,
    clearTimeout,
    Uint8Array,
    Int16Array,
    btoa: (value) => Buffer.from(value, "binary").toString("base64"),
  };
  compileTestModule(new URL("../src/services/voiceChat.ts", import.meta.url)).runInNewContext(
    context,
  );
  const client = context.exports.voiceChatClient;
  client.ws = { readyState: 1, send: (value) => sent.push(JSON.parse(value)), close() {} };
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
      inputBuffer: { getChannelData: () => new Float32Array(4096) },
      outputBuffer: { getChannelData: () => new Float32Array(4096) },
    });
  return { client, permissions, contexts, sent, stream, capture };
}

test("cancel while permission is pending releases late microphone stream without activating recording", async () => {
  const f = fixture();
  const pending = f.client.startRecording();
  f.client.cancelRecording();
  const stream = f.stream();
  f.permissions[0].resolve(stream);
  await pending;
  assert.equal(stream.track.stopped, 1);
  assert.equal(f.contexts[0].state, "closed");
  assert.equal(f.contexts[0].processor, undefined);
  assert.equal(f.client.stopRecording(), false);
  assert.deepEqual(f.sent, []);
});

test("a late permission response cannot replace a newer recording", async () => {
  const f = fixture();
  const first = f.client.startRecording();
  f.client.cancelRecording();
  const second = f.client.startRecording();
  const oldStream = f.stream(),
    newStream = f.stream();
  f.permissions[1].resolve(newStream);
  await second;
  f.permissions[0].resolve(oldStream);
  await first;
  assert.equal(oldStream.track.stopped, 1);
  assert.equal(newStream.track.stopped, 0);
  f.capture();
  assert.equal(f.client.stopRecording(), true);
  assert.equal(newStream.track.stopped, 1);
});

test("automatic send followed by release sends a single end marker", async () => {
  const f = fixture(),
    stream = f.stream();
  const pending = f.client.startRecording();
  f.permissions[0].resolve(stream);
  await pending;
  f.capture();
  assert.equal(f.client.stopRecording(), true);
  assert.equal(f.client.stopRecording(), false);
  assert.equal(f.sent.filter((item) => item.type === "audio_end").length, 1);
  assert.equal(stream.track.stopped, 1);
});

test("disconnect cancels an active utterance instead of submitting it", async () => {
  const f = fixture(),
    stream = f.stream();
  const pending = f.client.startRecording();
  f.permissions[0].resolve(stream);
  await pending;
  f.capture();
  f.client.disconnect();
  f.client.disconnect();
  assert.equal(f.sent.filter((item) => item.type === "audio_cancel").length, 1);
  assert.equal(f.sent.filter((item) => item.type === "audio_end").length, 0);
  assert.equal(stream.track.stopped, 1);
});

test("denied permission closes the audio context and allows a subsequent attempt", async () => {
  const f = fixture();
  const pending = f.client.startRecording();
  f.permissions[0].reject(new Error("denied"));
  await assert.rejects(pending, /denied/);
  assert.equal(f.contexts[0].state, "closed");
  const retry = f.client.startRecording(),
    stream = f.stream();
  f.permissions[1].resolve(stream);
  await retry;
  f.client.cancelRecording();
  assert.equal(stream.track.stopped, 1);
});
