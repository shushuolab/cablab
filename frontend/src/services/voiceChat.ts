/**
 * 语音对话 WebSocket 客户端。
 *
 * 负责：
 * - WebSocket 连接管理（含 JWT 鉴权）
 * - Web Audio API PCM 录音（16kHz / 16bit / mono）
 * - 音频流式发送与结果接收
 */

import type { TimedSentence } from "@/utils/speechTimeline";

import { API_BASE_URL } from "@/services/api";
import { useAuthStore } from "@/stores/auth";

export type VoiceChatMessage =
  | { type: "subtitle"; data: TimedSentence }
  | {
      type:
        | "audio_chunk"
        | "audio_end"
        | "audio_cancel"
        | "asr_text"
        | "llm_text"
        | "status"
        | "no_audio"
        | "error";
      data: string;
    };

export interface VoiceChatConnectParams {
  outlineId: string;
  kpId: string;
  style?: string;
}

class VoiceChatClient {
  private ws: WebSocket | null = null;
  private mediaStream: MediaStream | null = null;
  private audioContext: AudioContext | null = null;
  private processor: ScriptProcessorNode | null = null;
  private pcmBuffer: number[] = [];

  private readonly sampleRate = 16000;
  private readonly chunkDurationMs = 200;
  private readonly samplesPerChunk: number;

  /** 记录 startRecording 的 Promise，stop 时等待它完成。 */
  private _startPromise: Promise<void> | null = null;
  private recordingGeneration = 0;

  /** 录音会话激活标志：防止 stop/cancel 重复调用（重复发送 audio_end/audio_cancel）。 */
  private _sessionActive = false;

  /** 4001 重连标记，防止无限重试。 */
  private _retriedAuth = false;

  constructor() {
    this.samplesPerChunk = (this.sampleRate * this.chunkDurationMs) / 1000;
  }

  async connect(
    onMessage: (msg: VoiceChatMessage) => void,
    onError: (err: Error) => void,
    params?: VoiceChatConnectParams,
    onOpen?: () => void,
    onClose?: () => void,
  ) {
    this._retriedAuth = false;
    this._doConnect(onMessage, onError, params, onOpen, onClose);
  }

  private _buildWsUrl(params?: VoiceChatConnectParams) {
    // Capacitor serves https://localhost even when the configured API is plain HTTP.
    const apiProtocol = API_BASE_URL ? new URL(API_BASE_URL).protocol : window.location.protocol;
    const wsProtocol = apiProtocol === "https:" ? "wss" : "ws";
    const wsHost = API_BASE_URL
      ? API_BASE_URL.replace(/^https?:\/\//, "").replace(/\/$/, "")
      : window.location.host;

    const searchParams = new URLSearchParams();
    const token = useAuthStore.getState().accessToken;
    if (token) searchParams.set("token", token);
    if (params) {
      searchParams.set("outline_id", params.outlineId);
      searchParams.set("kp_id", params.kpId);
      if (params.style) searchParams.set("style", params.style);
    }

    return `${wsProtocol}://${wsHost}/api/v1/ws/voice-chat?${searchParams.toString()}`;
  }

  private _doConnect(
    onMessage: (msg: VoiceChatMessage) => void,
    onError: (err: Error) => void,
    params?: VoiceChatConnectParams,
    onOpen?: () => void,
    onClose?: () => void,
  ) {
    const wsUrl = this._buildWsUrl(params);
    this.ws = new WebSocket(wsUrl);

    this.ws.onopen = () => {
      console.log("Voice chat WebSocket connected");
      this._retriedAuth = false;
      onOpen?.();
    };

    this.ws.onmessage = (event) => {
      const raw = JSON.parse(event.data);
      const msg = raw as VoiceChatMessage;
      onMessage(msg);
    };

    this.ws.onerror = () => onError(new Error("WebSocket 连接错误"));
    this.ws.onclose = (event) => {
      console.log("Voice chat WebSocket closed (code=%d)", event.code);

      if (event.code === 4001 && !this._retriedAuth) {
        // JWT 过期或无效，尝试刷新 token 后重连一次
        this._retriedAuth = true;
        useAuthStore
          .getState()
          .refreshAccessToken()
          .then((result) => {
            if (result === "ok") {
              console.log("Token refreshed, reconnecting voice chat WebSocket");
              this._doConnect(onMessage, onError, params, onOpen, onClose);
              return;
            }
            if (result === "auth") {
              // refreshAccessToken 已清会话并跳转 /login，这里只需告知页面
              onError(new Error("登录已过期，请重新登录"));
              return;
            }
            // 网络抖动时保留会话，由页面显示连接状态。
          });
        return;
      }

      if (event.code === 4003) {
        onError(new Error("无权访问该知识点"));
        return;
      }

      onClose?.();
    };
  }

  async startRecording() {
    if (!navigator.mediaDevices?.getUserMedia) {
      throw new Error("浏览器不支持录音，请使用 HTTPS 或 localhost 访问");
    }

    // AudioContext 必须在用户交互的同步上下文中创建（iOS Safari 要求）
    this.audioContext = new AudioContext({ sampleRate: this.sampleRate });
    this._sessionActive = false; // 新会话；待 _initAudio 完成采集链路后才置为激活

    // 把耗时的异步操作包成 Promise，stopRecording 可以 await 它
    this._startPromise = this._initAudio(this.audioContext, ++this.recordingGeneration);
    await this._startPromise;
  }

  private async _initAudio(context: AudioContext, generation: number) {
    try {
      if (context.state === "suspended") await context.resume();
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      // Permission can resolve after cancel, navigation, or a newer recording.
      if (generation !== this.recordingGeneration) {
        stream.getTracks().forEach((track) => track.stop());
        if (context.state !== "closed") void context.close();
        return;
      }
      this.mediaStream = stream;
      const source = context.createMediaStreamSource(this.mediaStream!);
      this.processor = context.createScriptProcessor(4096, 1, 1);

      this.pcmBuffer = [];
      this._sentCount = 0;

      this.processor.onaudioprocess = (e) => {
        const inputData = e.inputBuffer.getChannelData(0);
        const outputData = e.outputBuffer.getChannelData(0);

        for (let i = 0; i < outputData.length; i++) {
          outputData[i] = 0;
        }

        for (let i = 0; i < inputData.length; i++) {
          this.pcmBuffer.push(inputData[i]!);
        }

        while (this.pcmBuffer.length >= this.samplesPerChunk) {
          const chunk = this.pcmBuffer.splice(0, this.samplesPerChunk);
          this._sendPCMChunk(chunk);
        }
      };

      source.connect(this.processor);
      this.processor.connect(context.destination);

      // 采集链路就绪，会话正式激活（与 ensureReady 等待同一 Promise，无竞态）
      this._sessionActive = true;
    } catch (error) {
      if (generation === this.recordingGeneration) this.cancelRecording();
      throw error;
    }
  }

  /** 等 startRecording 真正完成（包括 getUserMedia 授权），超时 5 秒。 */
  async ensureReady() {
    if (!this._startPromise) return;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const timeout = new Promise<never>((_, reject) => {
      timer = setTimeout(() => reject(new Error("录音初始化超时（5秒）")), 5000);
    });
    try {
      await Promise.race([this._startPromise, timeout]);
    } finally {
      clearTimeout(timer);
    }
  }

  private _sendPCMChunk(floatData: number[]) {
    if (!this.ws || this.ws.readyState !== WebSocket.OPEN) return;

    const int16Data = new Int16Array(floatData.length);
    for (let i = 0; i < floatData.length; i++) {
      int16Data[i] = Math.max(-1, Math.min(1, floatData[i]!)) * 0x7fff;
    }

    const bytes = new Uint8Array(int16Data.buffer);
    let binary = "";
    for (let i = 0; i < bytes.byteLength; i++) {
      binary += String.fromCharCode(bytes[i]!);
    }
    const base64 = btoa(binary);

    this.ws.send(JSON.stringify({ type: "audio_chunk", data: base64 }));
    this._sentCount++;
  }

  /** 停止录音并发送结束标记。返回本次录音是否实际发送过音频数据。 */
  stopRecording(): boolean {
    // 未激活（未开始/已停止）：直接返回，避免重复发送 audio_end
    if (!this._sessionActive) return false;
    this._sessionActive = false;

    // 发送剩余缓冲
    if (this.pcmBuffer.length > 0) {
      this._sendPCMChunk(this.pcmBuffer);
      this.pcmBuffer = [];
    }

    const hasAudio = this._sentCount > 0;

    // 发送结束标记
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify({ type: "audio_end" }));
    }

    // 清理录音资源
    if (this.processor) {
      this.processor.disconnect();
      this.processor = null;
    }
    if (this.mediaStream) {
      this.mediaStream.getTracks().forEach((t) => t.stop());
      this.mediaStream = null;
    }
    if (this.audioContext) {
      this.audioContext.close();
      this.audioContext = null;
    }

    this._startPromise = null;
    return hasAudio;
  }

  cancelRecording() {
    const wasActive = this._sessionActive;
    this._sessionActive = false;
    this.recordingGeneration += 1;

    // Pending initialization must be canceled too; only active turns send a marker.
    if (wasActive && this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify({ type: "audio_cancel" }));
    }

    this.pcmBuffer = [];

    if (this.processor) {
      this.processor.disconnect();
      this.processor = null;
    }
    if (this.mediaStream) {
      this.mediaStream.getTracks().forEach((t) => t.stop());
      this.mediaStream = null;
    }
    if (this.audioContext) {
      this.audioContext.close();
      this.audioContext = null;
    }

    this._startPromise = null;
  }

  disconnect() {
    this.cancelRecording();
    if (this.ws) {
      // Clear handlers before closing to prevent stale onClose/onError callbacks
      // from firing (e.g. when switching KPs triggers a reconnect).
      this.ws.onclose = null;
      this.ws.onerror = null;
      this.ws.onmessage = null;
      this.ws.close();
      this.ws = null;
    }
  }

  /** 调试信息，用于排查移动端录音问题。 */
  getDebugInfo() {
    const ctx = this.audioContext;
    const sentChunks = this._sentCount;
    return {
      hasData: sentChunks > 0,
      info: JSON.stringify({
        audioCtxState: ctx?.state ?? "null",
        audioCtxSampleRate: ctx?.sampleRate ?? "null",
        processorExists: !!this.processor,
        streamActive: this.mediaStream?.active ?? false,
        streamTracks: this.mediaStream?.getTracks().length ?? 0,
        pcmBufferLen: this.pcmBuffer.length,
        sentChunks,
      }),
    };
  }
  private _sentCount = 0;
}

export const voiceChatClient = new VoiceChatClient();
