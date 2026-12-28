// A small sampled piano. Notes are scheduled just ahead of the audio clock, so the speed
// and the left hand can change while it plays.
const NAMES = ['C', 'Ds', 'Fs', 'A'];
const AHEAD = 0.25;  // seconds of sound scheduled in advance
const RELEASE = 0.12;

export class Piano {
  constructor() {
    this.notes = [];
    this.length = 0;
    this.playing = false;
    this.speed = 1;
    this.offset = 0;  // song position when `startedAt` was taken
    this.voices = new Set();
  }

  async load() {
    if (this.samples) return;
    this.context ??= new AudioContext({latencyHint: 'playback'});
    this.output ??= new DynamicsCompressorNode(this.context, {threshold: -14, ratio: 4});
    this.output.connect(this.context.destination);
    const samples = new Map();
    await Promise.all([1, 2, 3, 4, 5, 6, 7].flatMap(octave => NAMES.map(async (name, i) => {
      const reply = await fetch(`/piano/${name}${octave}.mp3`);
      if (!reply.ok) throw new Error('The piano sound could not be loaded.');
      const sound = await this.context.decodeAudioData(await reply.arrayBuffer());
      samples.set(12 * (octave + 1) + 3 * i, sound);
    })));
    this.samples = samples;
  }

  get position() {
    if (!this.playing) return this.offset;
    return Math.min(this.length, this.offset + Math.max(0, this.context.currentTime - this.startedAt) * this.speed);
  }

  setScore(notes, length) {
    const at = this.position;
    this.notes = notes;
    this.length = length;
    this.seek(Math.min(at, length));
  }

  seek(seconds) {
    const playing = this.playing;
    this.pause();
    this.offset = Math.max(0, seconds);
    if (playing) this.begin();
  }

  setSpeed(speed) {
    const at = this.position;
    this.speed = speed;
    this.seek(at);
  }

  async play() {
    await this.load();
    await this.context.resume();
    if (this.offset >= this.length) this.offset = 0;
    this.begin();
  }

  begin() {
    clearInterval(this.timer);
    this.playing = true;
    this.startedAt = this.context.currentTime + 0.06;
    this.next = this.notes.findIndex(([start]) => start >= this.offset - 0.001);
    if (this.next < 0) this.next = this.notes.length;
    // Notes that are already sounding at this point are picked up in the middle.
    for (const note of this.notes.slice(0, this.next)) {
      if (note[0] + note[1] > this.offset + 0.05) this.sound(note, this.startedAt, note[0] + note[1] - this.offset);
    }
    this.schedule();
    this.timer = setInterval(() => this.schedule(), 60);
  }

  schedule() {
    // Background tabs run timers once a second, so look further ahead there.
    const until = this.context.currentTime + (document.hidden ? 1.5 : AHEAD);
    for (; this.next < this.notes.length; this.next++) {
      const note = this.notes[this.next];
      const at = this.startedAt + (note[0] - this.offset) / this.speed;
      if (at > until) break;
      this.sound(note, at, note[1]);
    }
    if (this.position >= this.length) {
      this.pause();
      this.offset = 0;
      this.onend?.();
    }
  }

  sound([, , pitches, melody], at, length) {
    const end = at + length / this.speed;
    const volume = melody ? 0.8 : 0.5 / Math.sqrt(pitches.length);
    for (const pitch of pitches) {
      let near = 3 * Math.round(pitch / 3);
      near = Math.min(105, Math.max(24, near));
      const source = new AudioBufferSourceNode(this.context, {
        buffer: this.samples.get(near), playbackRate: 2 ** ((pitch - near) / 12),
      });
      const gain = new GainNode(this.context, {gain: volume});
      gain.gain.setValueAtTime(volume, end);
      gain.gain.linearRampToValueAtTime(0, end + RELEASE);
      source.connect(gain).connect(this.output);
      source.start(at);
      source.stop(end + RELEASE);
      const voice = {source, gain};
      this.voices.add(voice);
      source.onended = () => { this.voices.delete(voice); gain.disconnect(); };
    }
  }

  pause() {
    this.offset = this.position;
    this.playing = false;
    clearInterval(this.timer);
    const now = this.context?.currentTime;
    for (const {source, gain} of this.voices) {
      gain.gain.cancelScheduledValues(now);
      gain.gain.setTargetAtTime(0, now, 0.02);
      source.stop(now + 0.1);
    }
  }
}
