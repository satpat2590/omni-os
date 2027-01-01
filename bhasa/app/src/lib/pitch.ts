export interface PitchComparison {
  feedback: string;
  matched: boolean;
  score: number;
  observedNormalized: number[];
}

export interface ListenOptions {
  deviceId?: string;
  onLevel?: (level: number) => void;
  onProgress?: (progress: number) => void;
}

// Estimate the first strong autocorrelation peak in the speech range.
export function pitch(frame: Float32Array, rate: number): number | null {
  if (!frame.length) return null;
  let mean = 0;
  for (let i = 0; i < frame.length; i++) mean += frame[i] ?? 0;
  mean /= frame.length;

  let energy = 0;
  const centered = new Float32Array(frame.length);
  for (let i = 0; i < frame.length; i++) {
    const v = (frame[i] ?? 0) - mean;
    centered[i] = v;
    energy += v * v;
  }
  if (energy / frame.length < 0.00004) return null;

  const minLag = Math.floor(rate / 520);
  const maxLag = Math.min(Math.floor(rate / 70), Math.floor(frame.length / 2));
  let previous = 0;
  for (let lag = minLag; lag <= maxLag; lag++) {
    let cross = 0;
    let a = 0;
    let b = 0;
    for (let i = lag; i < frame.length; i++) {
      const x = centered[i] ?? 0;
      const y = centered[i - lag] ?? 0;
      cross += x * y;
      a += x * x;
      b += y * y;
    }
    const denom = Math.sqrt(a * b);
    const score = denom > 0 ? cross / denom : 0;
    if (previous > 0.55 && score < previous && lag > minLag + 1) return rate / (lag - 1);
    previous = score;
  }
  return null;
}

export function comparePitchDetailed(hz: number[], target: number[]): PitchComparison {
  const minSamples = Math.max(2, Math.min(target.length, 6));
  if (hz.length < minSamples || target.length < 2) {
    return {
      feedback: "Too little voiced sound. Try again closer to the microphone.",
      matched: false,
      score: 0,
      observedNormalized: [],
    };
  }
  const observed = target.map((_, i) => {
    const start = Math.floor((i * hz.length) / target.length);
    const end = Math.max(start + 1, Math.floor(((i + 1) * hz.length) / target.length));
    const group = hz.slice(start, end).sort((a, b) => a - b);
    return Math.log2(group[Math.floor(group.length / 2)] ?? 1);
  });
  const minObs = Math.min(...observed);
  const range = Math.max(...observed) - minObs;
  if (range < 0.06) {
    return {
      feedback: "Your pitch stayed steady. Try following the rises and falls.",
      matched: false,
      score: 30,
      observedNormalized: observed.map(() => 0.5),
    };
  }
  const observedNormalized = observed.map((v) => (v - minObs) / range);
  const low = Math.min(...target);
  const span = Math.max(...target) - low;
  const errors = observedNormalized.map((v, i) => Math.abs(v - ((target[i] ?? 0) - low) / (span || 1)));
  const mean = errors.reduce((a, b) => a + b, 0) / errors.length;
  const score = Math.max(0, Math.min(100, Math.round((1 - mean) * 100)));
  if (mean < 0.18) {
    return {
      feedback: "Close match to the reference pitch pattern.",
      matched: true,
      score,
      observedNormalized,
    };
  }
  if (mean < 0.25) {
    return {
      feedback: "Good match — try exaggerating the pitch contrast slightly.",
      matched: true,
      score,
      observedNormalized,
    };
  }
  const worst = errors.indexOf(Math.max(...errors));
  const where = worst < target.length / 3 ? "beginning" : worst < (2 * target.length) / 3 ? "middle" : "end";
  return {
    feedback: `Listen again to the ${where}. Your pitch pattern differed most there.`,
    matched: false,
    score,
    observedNormalized,
  };
}

export function comparePitch(hz: number[], target: number[]): string {
  return comparePitchDetailed(hz, target).feedback;
}

export function playPitchMelody(contour: number[], durationMs: number): () => void {
  if (typeof AudioContext === "undefined" || !contour.length) return () => {};
  const ctx = new AudioContext();
  const osc = ctx.createOscillator();
  const gain = ctx.createGain();
  const now = ctx.currentTime;
  const durSec = Math.max(0.6, durationMs / 1000);
  const step = contour.length > 1 ? durSec / (contour.length - 1) : durSec;

  osc.type = "sine";
  osc.frequency.setValueAtTime(165 + (contour[0] ?? 0.5) * 145, now);
  for (let i = 1; i < contour.length; i++) {
    osc.frequency.linearRampToValueAtTime(165 + (contour[i] ?? 0.5) * 145, now + i * step);
  }
  gain.gain.setValueAtTime(0.0001, now);
  gain.gain.linearRampToValueAtTime(0.14, now + 0.03);
  gain.gain.setValueAtTime(0.14, Math.max(now + 0.03, now + durSec - 0.05));
  gain.gain.linearRampToValueAtTime(0.0001, now + durSec);

  osc.connect(gain);
  gain.connect(ctx.destination);
  osc.start(now);
  osc.stop(now + durSec + 0.02);
  const timer = setTimeout(
    () => {
      void ctx.close().catch(() => undefined);
    },
    durSec * 1000 + 80,
  );

  return () => {
    clearTimeout(timer);
    try {
      osc.stop();
    } catch {
      // ignore if already stopped
    }
    void ctx.close().catch(() => undefined);
  };
}

function findMatchingVoice(locale: string): SpeechSynthesisVoice | undefined {
  if (typeof window === "undefined" || !("speechSynthesis" in window)) return undefined;
  const voices = window.speechSynthesis.getVoices();
  if (!voices.length) return undefined;
  const base = locale.split(/[-_]/)[0]?.toLowerCase() ?? locale.toLowerCase();
  const matching = voices.filter((v) => v.lang.toLowerCase().startsWith(base));
  return matching.find((v) => v.localService);
}

export function hasLocalVoiceForLocale(locale: string): boolean {
  return Boolean(findMatchingVoice(locale));
}

export function speakLocalText(
  text: string,
  locale: string,
  rate = 1,
  onEnd?: () => void,
  onError?: () => void,
): boolean {
  const voice = findMatchingVoice(locale);
  if (!voice || typeof SpeechSynthesisUtterance === "undefined") return false;
  window.speechSynthesis.cancel();
  const utterance = new SpeechSynthesisUtterance(text);
  utterance.voice = voice;
  utterance.lang = voice.lang;
  utterance.rate = rate;
  utterance.onend = onEnd ?? null;
  utterance.onerror = onError ?? null;
  window.speechSynthesis.speak(utterance);
  return true;
}

export async function listenDetailed(
  target: number[],
  duration: number,
  signal: AbortSignal,
  options?: ListenOptions,
): Promise<PitchComparison> {
  if (!navigator.mediaDevices?.getUserMedia)
    throw new Error("Microphone unavailable. Use a secure connection and a device with audio input.");
  const context = new AudioContext();
  let stream: MediaStream | undefined;
  try {
    await context.resume();
    signal.throwIfAborted();
    const audioConstraints: MediaTrackConstraints = {
      echoCancellation: false,
      noiseSuppression: false,
      autoGainControl: true,
      ...(options?.deviceId ? { deviceId: { exact: options.deviceId } } : {}),
    };
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: audioConstraints });
    } catch {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    }
    signal.throwIfAborted();
    const analyser = context.createAnalyser();
    analyser.fftSize = 2048;
    context.createMediaStreamSource(stream).connect(analyser);
    const buffer = new Float32Array(analyser.fftSize);
    const hz: number[] = [];
    const totalMs = Math.min(6000, duration + 1600);
    const startedAt = Date.now();
    return await new Promise<PitchComparison>((resolve) => {
      const finish = () => {
        clearInterval(sample);
        clearTimeout(stop);
        signal.removeEventListener("abort", finish);
        options?.onLevel?.(0);
        options?.onProgress?.(0);
        resolve(
          signal.aborted
            ? { feedback: "", matched: false, score: 0, observedNormalized: [] }
            : comparePitchDetailed(hz, target),
        );
      };
      const sample = setInterval(() => {
        analyser.getFloatTimeDomainData(buffer);
        let energy = 0;
        for (let i = 0; i < buffer.length; i++) energy += (buffer[i] ?? 0) ** 2;
        const rms = Math.sqrt(energy / buffer.length);
        options?.onLevel?.(Math.min(1, rms * 6));
        options?.onProgress?.(Math.min(1, (Date.now() - startedAt) / totalMs));
        const value = pitch(buffer, context.sampleRate);
        if (value) hz.push(value);
      }, 30);
      const stop = setTimeout(finish, totalMs);
      signal.addEventListener("abort", finish, { once: true });
    });
  } finally {
    for (const track of stream?.getTracks() ?? []) track.stop();
    await context.close();
  }
}

export async function listen(target: number[], duration: number, signal: AbortSignal): Promise<string> {
  const result = await listenDetailed(target, duration, signal);
  return result.feedback;
}
