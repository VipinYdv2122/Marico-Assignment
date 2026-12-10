const INPUT_RATE = 16000;

class LiveMicrophone extends AudioWorkletProcessor {
  constructor() {
    super();
    this.remaining = sampleRate;
    this.sum = 0;
    this.energy = 0;
    this.index = 0;
    this.frame = new DataView(new ArrayBuffer(640));
  }

  process(inputs) {
    const samples = inputs[0]?.[0];
    if (!samples) return true;
    for (const sample of samples) {
      // Average overlapping input samples so 44.1 kHz and 48 kHz stay aligned across blocks.
      let weight = INPUT_RATE;
      while (weight) {
        const used = Math.min(weight, this.remaining);
        this.sum += sample * used;
        this.remaining -= used;
        weight -= used;
        if (this.remaining) continue;
        const value = Math.max(-1, Math.min(1, this.sum / sampleRate));
        this.frame.setInt16(this.index * 2, value * (value < 0 ? 32768 : 32767), true);
        this.energy += value * value;
        this.remaining = sampleRate;
        this.sum = 0;
        if (++this.index === 320) {
          const buffer = this.frame.buffer;
          this.port.postMessage({buffer, rms: Math.sqrt(this.energy / this.index)}, [buffer]);
          this.frame = new DataView(new ArrayBuffer(640));
          this.index = 0;
          this.energy = 0;
        }
      }
    }
    return true;
  }
}

registerProcessor("live-microphone", LiveMicrophone);
