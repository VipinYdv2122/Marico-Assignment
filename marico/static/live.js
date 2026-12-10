const OUTPUT_RATE = 24000;

export class LiveCall {
  constructor(hooks, muted) {
    this.hooks = hooks;
    this.muted = muted;
    this.closed = false;
    this.ready = false;
    this.generating = false;
    this.sources = new Set();
    this.nextStart = 0;
    this.noiseFloor = 0.004;
    this.voicedFrames = 0;
    this.micRequest = 0;
  }

  start(callId, openingAudio) {
    this.context = new AudioContext({latencyHint: "interactive"});
    this.output = this.context.createGain();
    this.output.gain.value = this.muted ? 0 : 1;
    this.output.connect(this.context.destination);
    void this.context.resume().catch(error => this.hooks.error(error));
    const url = new URL("/api/calls/" + callId + "/live", location.href);
    url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
    if (openingAudio) url.searchParams.set("opening", "local");
    this.socket = new WebSocket(url);
    this.socket.binaryType = "arraybuffer";
    this.socket.onmessage = event => this.receive(event.data);
    this.socket.onclose = () => {
      if (!this.closed) this.close("Live call disconnected. Start a new call to reconnect.");
    };
    void this.setMicrophone(true);
    if (openingAudio && !this.muted) void this.playOpening(openingAudio);
  }

  async playOpening(path) {
    this.openingPending = true;
    try {
      const response = await fetch(path);
      if (!response.ok) return;
      const bytes = await response.arrayBuffer();
      if (this.closed || !this.openingPending) return;
      const audio = await this.context.decodeAudioData(bytes);
      if (!this.closed && this.openingPending && !this.muted) this.scheduleAudio(audio);
    } catch {
      // The opening text remains visible if the local speech voice is unavailable.
    } finally {
      this.openingPending = false;
    }
  }

  receive(data) {
    if (this.closed) return;
    if (data instanceof ArrayBuffer) {
      this.openingPending = false;
      this.generating = true;
      if (!this.discardAudio) this.play(data);
      return;
    }
    const event = JSON.parse(data);
    switch (event.type) {
      case "ready":
        this.ready = true;
        this.hooks.changed();
        break;
      case "transcript":
        if (event.speaker !== "assistant" || !this.discardAudio) this.hooks.transcript(event);
        break;
      case "store_state":
        this.hooks.state(event.call);
        break;
      case "interrupted":
        this.generating = false;
        this.discardAudio = false;
        this.reviewId = null;
        this.stopOutput();
        this.hooks.interrupted();
        break;
      case "turn_complete":
        this.generating = false;
        this.discardAudio = false;
        this.reviewId = event.review_id;
        this.hooks.turnComplete();
        this.acknowledgeReview();
        if (!this.sources.size) this.hooks.playbackComplete?.();
        break;
      case "ending":
        this.hooks.error("Gemini is about to close this live connection. Start a new call to continue.");
        break;
      case "error":
        this.close(event.text);
        break;
    }
  }

  async setMicrophone(enabled) {
    const request = ++this.micRequest;
    this.wantsMic = enabled;
    if (!enabled) {
      this.releaseMicrophone();
      if (this.ready && this.socket.readyState === WebSocket.OPEN) {
        this.socket.send(JSON.stringify({type: "mic_paused"}));
      }
      this.hooks.changed();
      return;
    }
    let stream;
    try {
      if (!navigator.mediaDevices?.getUserMedia || !this.context.audioWorklet) {
        throw new Error("Microphone access needs a supported browser on localhost or HTTPS. You can still type a reply.");
      }
      stream = await navigator.mediaDevices.getUserMedia({
        audio: {channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true},
      });
      if (this.closed || request !== this.micRequest) return;
      this.worklet ??= this.context.audioWorklet.addModule("/static/mic-worklet.js");
      await this.worklet;
      if (this.closed || request !== this.micRequest) return;
      this.source = this.context.createMediaStreamSource(stream);
      this.processor = new AudioWorkletNode(this.context, "live-microphone");
      this.processor.port.onmessage = event => this.microphoneFrame(event.data);
      this.source.connect(this.processor).connect(this.context.destination);
      this.stream = stream;
    } catch (error) {
      if (!this.closed && request === this.micRequest) {
        this.wantsMic = false;
        this.hooks.error(error.name === "NotAllowedError" ? "Microphone permission was declined. You can still type a reply." : error);
      }
    } finally {
      if (this.stream !== stream) stream?.getTracks().forEach(track => track.stop());
      if (!this.closed && request === this.micRequest) this.hooks.changed();
    }
  }

  releaseMicrophone() {
    if (this.processor) {
      this.processor.port.onmessage = null;
      this.processor.port.close();
      this.processor.disconnect();
    }
    this.source?.disconnect();
    this.stream?.getTracks().forEach(track => track.stop());
    this.processor = this.source = this.stream = null;
    this.voicedFrames = 0;
  }

  microphoneFrame({buffer, rms}) {
    if (!this.ready || this.socket.readyState !== WebSocket.OPEN) return;
    // Drop stale audio during network stalls so a reply cannot arrive seconds late.
    if (this.socket.bufferedAmount < 9600) this.socket.send(buffer);
    const loud = rms > Math.max(0.018, this.noiseFloor * 3);
    if (!loud) this.noiseFloor = this.noiseFloor * 0.98 + rms * 0.02;
    this.voicedFrames = loud ? this.voicedFrames + 1 : 0;
    if (this.voicedFrames !== 3 || !this.sources.size) return;
    if (!this.generating) {
      this.interruptOutput();
      return;
    }
    // Silence playback locally while Google's speech detector confirms the interruption.
    this.applyVolume(0);
    clearTimeout(this.duckTimer);
    this.duckTimer = setTimeout(() => {
      this.duckTimer = null;
      this.applyVolume(this.muted ? 0 : 1);
    }, 450);
  }

  sendText(text) {
    if (!this.ready || this.socket.readyState !== WebSocket.OPEN) return false;
    this.discardAudio = this.generating;
    this.interruptOutput();
    this.hooks.interrupted();
    this.socket.send(JSON.stringify({type: "text", text}));
    return true;
  }

  play(data) {
    if (this.muted || data.byteLength < 2) return;
    const pcm = new DataView(data);
    const buffer = this.context.createBuffer(1, Math.floor(data.byteLength / 2), OUTPUT_RATE);
    const channel = buffer.getChannelData(0);
    for (let i = 0; i < channel.length; i++) channel[i] = pcm.getInt16(i * 2, true) / 32768;
    this.scheduleAudio(buffer);
  }

  scheduleAudio(buffer) {
    const source = this.context.createBufferSource();
    source.buffer = buffer;
    source.connect(this.output);
    const first = !this.sources.size;
    this.sources.add(source);
    source.onended = () => {
      source.disconnect();
      this.sources.delete(source);
      if (!this.sources.size) {
        this.acknowledgeReview();
        if (!this.generating) this.hooks.playbackComplete?.();
        this.hooks.changed();
      }
    };
    const now = this.context.currentTime;
    const start = this.nextStart > now ? this.nextStart : now + 0.025;
    source.start(start);
    this.nextStart = start + buffer.duration;
    if (first) this.hooks.changed();
  }

  acknowledgeReview() {
    if (!this.reviewId || this.sources.size || this.socket.readyState !== WebSocket.OPEN) return;
    this.socket.send(JSON.stringify({type: "review_heard", id: this.reviewId}));
    this.reviewId = null;
  }

  interruptOutput() {
    if (this.generating || this.sources.size || this.reviewId) {
      this.socket.send(JSON.stringify({type: "playback_interrupted"}));
    }
    this.reviewId = null;
    this.stopOutput();
  }

  stopOutput() {
    this.openingPending = false;
    for (const source of this.sources) {
      source.onended = null;
      source.stop();
      source.disconnect();
    }
    this.sources.clear();
    this.nextStart = 0;
    clearTimeout(this.duckTimer);
    this.duckTimer = null;
    this.applyVolume(this.muted ? 0 : 1);
    this.hooks.changed();
  }

  setMuted(muted) {
    this.muted = muted;
    if (muted) {
      this.stopOutput();
      this.acknowledgeReview();
    }
    else if (!this.duckTimer) this.applyVolume(1);
  }

  applyVolume(volume) {
    if (this.context?.state !== "closed") this.output?.gain.setTargetAtTime(volume, this.context.currentTime, 0.004);
  }

  close(error) {
    if (this.closed) return;
    this.closed = true;
    this.ready = false;
    this.releaseMicrophone();
    this.stopOutput();
    this.socket?.close(1000);
    if (this.context) void this.context.close().catch(() => {});
    if (error) this.hooks.error(error);
    this.hooks.closed();
    this.hooks.changed();
  }
}
