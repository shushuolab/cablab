import assert from "node:assert/strict";
import { test } from "node:test";
import { compileTestModule } from "./helpers/vm-module.mjs";

const deferred = () => {
  let resolve, reject;
  const promise = new Promise((yes, no) => {
    resolve = yes;
    reject = no;
  });
  return { promise, resolve, reject };
};

// Exercise the real hook with deterministic effects, timers and delayed sessions.
function fixture() {
  const slots = [],
    effects = [],
    sessions = [],
    results = [],
    recovered = [],
    timers = new Map();
  let cursor = 0,
    timerId = 0,
    clock = 0,
    unmounted = false;
  const ref = (initial) => (slots[cursor++] ??= { current: initial });
  const state = (initial) => {
    const index = cursor++;
    if (!(index in slots)) slots[index] = initial;
    return [
      slots[index],
      (value) => {
        assert.equal(unmounted, false, "no state updates after unmount");
        slots[index] = typeof value === "function" ? value(slots[index]) : value;
      },
    ];
  };
  const effect = (callback, deps) => {
    const index = cursor++,
      previous = slots[index];
    if (
      previous &&
      deps &&
      deps.length === previous.deps?.length &&
      deps.every((dep, i) => Object.is(dep, previous.deps[i]))
    )
      return;
    effects.push(() => {
      previous?.cleanup?.();
      slots[index] = { deps, cleanup: callback() };
    });
  };
  const eventTarget = () => {
    const listeners = new Map();
    return {
      hidden: false,
      addEventListener(name, callback) {
        if (!listeners.has(name)) listeners.set(name, new Set());
        listeners.get(name).add(callback);
      },
      removeEventListener(name, callback) {
        listeners.get(name)?.delete(callback);
      },
      emit(name) {
        for (const callback of listeners.get(name) ?? []) callback();
      },
    };
  };
  const document = eventTarget(),
    window = eventTarget();
  class SpeechInputSession {
    ready = deferred();
    result = deferred();
    latestText = "";
    finishes = 0;
    cancels = 0;
    constructor(onFailure) {
      this.fail = onFailure;
      sessions.push(this);
    }
    start() {
      return this.ready.promise;
    }
    finish() {
      this.finishes++;
      return this.result.promise;
    }
    cancel() {
      this.cancels++;
    }
  }
  const dependencies = {
    react: { useRef: ref, useState: state, useEffect: effect, useLayoutEffect: effect },
    "@/services/speechInput": { SpeechInputSession },
    "@/utils/haptics": { haptics: { light() {} } },
  };
  const context = {
    exports: {},
    require: (name) => {
      assert.ok(dependencies[name], name);
      return dependencies[name];
    },
    document,
    window,
    Error,
    setTimeout: (callback, delay) => {
      const id = ++timerId;
      timers.set(id, { at: clock + delay, callback });
      return id;
    },
    clearTimeout: (id) => timers.delete(id),
  };
  compileTestModule(new URL("../src/hooks/useSpeechInput.ts", import.meta.url)).runInNewContext(
    context,
  );
  let options = {
    disabled: false,
    contextKey: "original",
    onResult: (text) => results.push(text),
    onRecover: (text) => recovered.push(text),
  };
  const render = (next = {}) => {
    options = { ...options, ...next };
    cursor = 0;
    const hook = context.exports.useSpeechInput(options);
    while (effects.length) effects.shift()();
    return hook;
  };
  const advance = (ms) => {
    const end = clock + ms;
    for (;;) {
      const next = [...timers]
        .filter(([, timer]) => timer.at <= end)
        .sort((a, b) => a[1].at - b[1].at)[0];
      if (!next) break;
      const [id, timer] = next;
      clock = timer.at;
      timers.delete(id);
      timer.callback();
    }
    clock = end;
  };
  const unmount = () => {
    for (const slot of slots) slot?.cleanup?.();
    unmounted = true;
  };
  const recording = async () => {
    const hook = render(),
      starting = hook.start(),
      session = sessions.at(-1);
    session.ready.resolve();
    await starting;
    return { hook: render(), session };
  };
  return {
    render,
    sessions,
    results,
    recovered,
    advance,
    unmount,
    document,
    window,
    recording,
  };
}

test("release before the next render cancels preparing and rejects a late permission result", async () => {
  const f = fixture(),
    hook = f.render(),
    starting = hook.start(),
    session = f.sessions[0];
  await hook.finish();
  session.ready.resolve();
  await starting;
  assert.equal(f.render().phase, "idle");
  assert.equal(session.cancels, 1);
  assert.equal(session.finishes, 0);
  assert.deepEqual(f.results, []);
  f.unmount();
});

test("final corrected text is returned once, even if release is reported twice", async () => {
  const f = fixture(),
    { hook, session } = await f.recording();
  const finishing = hook.finish();
  await hook.finish();
  session.result.resolve("最终纠正后的文字");
  await finishing;
  assert.equal(session.finishes, 1);
  assert.deepEqual(f.results, ["最终纠正后的文字"]);
  assert.deepEqual(f.recovered, []);
  assert.equal(f.render().phase, "idle");
  f.unmount();
});

test("cancelled final cannot replace a newer recording or call its callback", async () => {
  const f = fixture(),
    { hook, session } = await f.recording(),
    oldFinal = hook.finish();
  hook.cancel();
  const newer = await f.recording();
  session.result.resolve("旧录音");
  await oldFinal;
  assert.deepEqual(f.results, []);
  assert.equal(f.render().phase, "recording");
  const final = newer.hook.finish();
  newer.session.result.resolve("新录音");
  await final;
  assert.deepEqual(f.results, ["新录音"]);
  f.unmount();
});

test("provider failure recovers partial text once without reporting it as a final result", async () => {
  const f = fixture(),
    { session } = await f.recording();
  session.latestText = "已识别的部分";
  session.fail(new Error("连接中断"));
  session.fail(new Error("重复错误"));
  assert.deepEqual(f.recovered, ["已识别的部分"]);
  assert.deepEqual(f.results, []);
  assert.equal(f.render().phase, "error");
  assert.doesNotMatch(f.render().error, /右滑|发送成功/);
  f.unmount();
});

for (const change of [{ disabled: true }, { contextKey: "another-material-revision" }]) {
  test(`changed options cancel and discard pending final: ${JSON.stringify(change)}`, async () => {
    const f = fixture(),
      { hook, session } = await f.recording(),
      finishing = hook.finish();
    f.render(change);
    f.advance(0);
    session.result.resolve("不能交给新资料的文字");
    await finishing;
    assert.equal(session.cancels, 1);
    assert.deepEqual(f.results, []);
    assert.deepEqual(f.recovered, []);
    assert.equal(f.render().phase, "idle");
    f.unmount();
  });
}

for (const event of ["blur", "pagehide", "visibilitychange", "unmount"]) {
  test(`${event} stops capture and invalidates late results`, async () => {
    const f = fixture(),
      { hook, session } = await f.recording(),
      finishing = hook.finish();
    if (event === "unmount") f.unmount();
    else if (event === "visibilitychange") {
      f.document.hidden = true;
      f.document.emit(event);
    } else f.window.emit(event);
    session.result.resolve("迟到文字");
    await finishing;
    assert.equal(session.cancels, 1);
    assert.deepEqual(f.results, []);
    if (event !== "unmount") f.unmount();
  });
}

test("60 seconds stops the microphone once but waits for release to return text", async () => {
  const f = fixture(),
    { hook, session } = await f.recording();
  f.advance(60000);
  assert.equal(session.finishes, 1);
  session.result.resolve("一分钟的草稿");
  await Promise.resolve();
  assert.deepEqual(f.results, []);
  assert.equal(f.render().limited, true);
  await hook.finish();
  assert.equal(session.finishes, 1);
  assert.deepEqual(f.results, ["一分钟的草稿"]);
  f.unmount();
});
