import { API_BASE_URL } from "@/services/api";
import { useAuthStore } from "@/stores/auth";

/** One utterance owns its socket and microphone; cancel invalidates pending permission too. */
export class SpeechInputSession {
  private socket: WebSocket | null = null;
  private stream: MediaStream | null = null;
  private context: AudioContext | null = null;
  private processor: ScriptProcessorNode | null = null;
  private buffer: number[] = [];
  private closed = false;
  private ending = false;
  private audioBytes = 0;
  private finalTimer: ReturnType<typeof setTimeout> | undefined;
  private rejectReady: ((error: Error) => void) | undefined;
  private resolveText!: (text: string) => void;
  private rejectText!: (error: Error) => void;
  private readonly result = new Promise<string>((resolve, reject) => {
    this.resolveText = resolve;
    this.rejectText = reject;
  });
  latestText = "";
  private readonly onFailure: (error: Error) => void;

  constructor(onFailure: (error: Error) => void) {
    this.onFailure = onFailure;
    void this.result.catch(() => {});
  }

  async start(): Promise<void> {
    try {
      if (!navigator.mediaDevices?.getUserMedia) throw new Error("当前环境不支持录音");
      const context = new AudioContext({ sampleRate: 16000 });
      this.context = context;
      if (context.state === "suspended") await context.resume();
      if (this.closed) throw new Error("录音已取消");
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, channelCount: 1 },
      });
      if (this.closed) {
        stream.getTracks().forEach((track) => track.stop());
        throw new Error("录音已取消");
      }
      this.stream = stream;
      await this.connect(false);
      if (this.closed) throw new Error("录音已取消");
      const source = context.createMediaStreamSource(stream);
      const processor = context.createScriptProcessor(2048, 1, 1);
      this.processor = processor;
      processor.onaudioprocess = (event) => {
        event.outputBuffer.getChannelData(0).fill(0);
        if (this.closed || this.ending) return;
        const data = event.inputBuffer.getChannelData(0);
        const ratio = context.sampleRate / 16000;
        for (let i = 0; i < Math.floor(data.length / ratio); i++) {
          this.buffer.push(data[Math.floor(i * ratio)] ?? 0);
        }
        while (this.buffer.length >= 3200) this.sendPCM(this.buffer.splice(0, 3200));
      };
      source.connect(processor);
      processor.connect(context.destination);
    } catch (error) {
      const failure =
        error instanceof DOMException && error.name === "NotAllowedError"
          ? new Error("请在系统设置中允许麦克风权限")
          : error instanceof Error
            ? error
            : new Error("录音启动失败，请重试");
      this.cancel();
      throw failure;
    }
  }

  private connect(retried: boolean): Promise<void> {
    return new Promise((resolve, reject) => {
      this.rejectReady = reject;
      const base = API_BASE_URL || window.location.origin;
      const url = new URL(`${base.replace(/\/$/, "")}/api/v1/ws/speech-input`);
      url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
      url.searchParams.set("token", useAuthStore.getState().accessToken ?? "");
      const socket = new WebSocket(url);
      this.socket = socket;
      const timer = setTimeout(() => this.fail(new Error("语音连接超时，请重试")), 15000);
      const ready = () => {
        clearTimeout(timer);
        this.rejectReady = undefined;
        resolve();
      };
      socket.onmessage = (event) => {
        if (this.closed || this.socket !== socket) return;
        try {
          const message = JSON.parse(event.data);
          if (message.type === "ready") ready();
          else if (message.type === "partial" && typeof message.text === "string") {
            this.latestText = message.text;
          } else if (message.type === "final" && typeof message.text === "string") {
            if (!this.ending) throw new Error("语音识别意外结束，请重试");
            this.resolveText(message.text.trim());
            this.dispose();
          } else if (message.type === "error") {
            this.fail(new Error(message.message || "语音识别失败，请重试"));
          }
        } catch (error) {
          this.fail(error instanceof Error ? error : new Error("语音响应无效"));
        }
      };
      socket.onerror = () => {
        clearTimeout(timer);
        this.fail(new Error("语音连接失败，请检查网络"));
      };
      socket.onclose = (event) => {
        clearTimeout(timer);
        if (this.closed || this.socket !== socket) return;
        if (event.code === 4001 && !retried) {
          void useAuthStore
            .getState()
            .refreshAccessToken()
            .then((status) => {
              if (this.closed) return;
              if (status === "ok") void this.connect(true).then(resolve, reject);
              else this.fail(new Error(status === "auth" ? "请重新登录" : "连接失败，请重试"));
            });
        } else this.fail(new Error("语音连接已中断，请重试"));
      };
      // Cancel must clear the handshake timer even while getUserMedia/socket setup is pending.
      const originalReject = this.rejectReady;
      this.rejectReady = (error) => {
        clearTimeout(timer);
        originalReject?.(error);
      };
    });
  }

  private sendPCM(samples: number[]) {
    if (this.socket?.readyState !== WebSocket.OPEN) {
      this.fail(new Error("语音连接已中断"));
      return;
    }
    if (this.socket.bufferedAmount > 256000) {
      this.fail(new Error("网络较慢，请重试"));
      return;
    }
    const pcm = new DataView(new ArrayBuffer(samples.length * 2));
    samples.forEach((value, index) => {
      pcm.setInt16(index * 2, Math.max(-1, Math.min(1, value)) * 32767, true);
    });
    this.socket.send(pcm.buffer);
    this.audioBytes += pcm.byteLength;
  }

  finish(): Promise<string> {
    if (this.ending || this.closed) return this.result;
    this.ending = true;
    if (this.buffer.length) this.sendPCM(this.buffer.splice(0));
    this.stopMicrophone();
    if (!this.audioBytes || this.socket?.readyState !== WebSocket.OPEN) {
      this.fail(new Error("未录到语音，请按住重试"));
    } else {
      this.socket.send(JSON.stringify({ type: "end" }));
      this.finalTimer = setTimeout(() => this.fail(new Error("语音识别超时，请重试")), 15000);
    }
    return this.result;
  }

  cancel() {
    if (this.closed) return;
    this.rejectText(new Error("录音已取消"));
    this.rejectReady?.(new Error("录音已取消"));
    if (this.socket?.readyState === WebSocket.OPEN)
      this.socket.send(JSON.stringify({ type: "cancel" }));
    this.dispose();
  }

  private fail(error: Error) {
    if (this.closed) return;
    this.rejectReady?.(error);
    this.rejectText(error);
    this.dispose();
    this.onFailure(error);
  }

  private stopMicrophone() {
    if (this.processor) {
      this.processor.onaudioprocess = null;
      this.processor.disconnect();
      this.processor = null;
    }
    this.stream?.getTracks().forEach((track) => track.stop());
    this.stream = null;
    if (this.context && this.context.state !== "closed") void this.context.close().catch(() => {});
    this.context = null;
  }

  private dispose() {
    this.closed = true;
    clearTimeout(this.finalTimer);
    this.stopMicrophone();
    this.buffer = [];
    this.socket?.close();
    this.socket = null;
  }
}
