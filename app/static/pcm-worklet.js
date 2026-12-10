// Turns microphone audio into 16 kHz, 16-bit mono chunks of 40 ms.
class PcmCapture extends AudioWorkletProcessor {
  constructor() {
    super();
    this.ratio = sampleRate / 16000;
    this.position = 0;
    this.chunk = new Int16Array(640);
    this.length = 0;
    this.energy = 0;
  }

  process(inputs) {
    const input = inputs[0][0];
    if (!input) return true;
    // Linear resampling, because some phones ignore the requested sample rate.
    while (this.position < input.length) {
      const i = Math.floor(this.position);
      const next = Math.min(i + 1, input.length - 1);
      const sample = input[i] + (input[next] - input[i]) * (this.position - i);
      const clipped = Math.max(-1, Math.min(1, sample));
      this.chunk[this.length++] = clipped * 32767;
      this.energy += clipped * clipped;
      if (this.length === this.chunk.length) {
        const level = Math.sqrt(this.energy / this.length);
        this.port.postMessage({ pcm: this.chunk.buffer, level }, [this.chunk.buffer]);
        this.chunk = new Int16Array(640);
        this.length = 0;
        this.energy = 0;
      }
      this.position += this.ratio;
    }
    this.position -= input.length;
    return true;
  }
}
registerProcessor("pcm-capture", PcmCapture);
