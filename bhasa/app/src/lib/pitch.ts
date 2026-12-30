// Estimate the first strong autocorrelation peak in the speech range.
export function pitch(frame: Float32Array, rate: number) {
  let energy = 0;
  for (const x of frame) energy += x * x;
  if (energy / frame.length < 0.0001) return null;
  let previous = 0;
  for (let lag = Math.floor(rate / 520); lag <= Math.min(rate / 70, frame.length / 2); lag++) {
    let cross = 0,
      a = 0,
      b = 0;
    for (let i = lag; i < frame.length; i++) {
      const x = frame[i] ?? 0,
        y = frame[i - lag] ?? 0;
      cross += x * y;
      a += x * x;
      b += y * y;
    }
    const score = cross / Math.sqrt(a * b);
    if (previous > 0.75 && score < previous && lag > Math.floor(rate / 520) + 1) return rate / (lag - 1);
    previous = score;
  }
  return null;
}

export function comparePitch(hz: number[], target: number[]) {
  if (hz.length < target.length || target.length < 2)
    return "Too little voiced sound. Try again closer to the microphone.";
  const observed = target.map((_, i) => {
    const group = hz
      .slice(Math.floor((i * hz.length) / target.length), Math.floor(((i + 1) * hz.length) / target.length))
      .sort((a, b) => a - b);
    return Math.log2(group[Math.floor(group.length / 2)] ?? 1);
  });
  const range = Math.max(...observed) - Math.min(...observed);
  if (range < 0.06) return "Your pitch stayed steady. Try following the rises and falls.";
  const low = Math.min(...target),
    span = Math.max(...target) - low;
  const errors = observed.map((v, i) =>
    Math.abs((v - Math.min(...observed)) / range - ((target[i] ?? 0) - low) / (span || 1)),
  );
  const mean = errors.reduce((a, b) => a + b, 0) / errors.length;
  if (mean < 0.18) return "Close match to the reference pitch pattern.";
  const worst = errors.indexOf(Math.max(...errors));
  const where = worst < target.length / 3 ? "beginning" : worst < (2 * target.length) / 3 ? "middle" : "end";
  return `Listen again to the ${where}. Your pitch pattern differed most there.`;
}

export async function listen(target: number[], duration: number, signal: AbortSignal) {
  if (!navigator.mediaDevices?.getUserMedia)
    throw new Error("Microphone unavailable. Use a secure connection and a device with audio input.");
  const context = new AudioContext();
  let stream: MediaStream | undefined;
  try {
    await context.resume();
    signal.throwIfAborted();
    stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    signal.throwIfAborted();
    const analyser = context.createAnalyser();
    analyser.fftSize = 2048;
    context.createMediaStreamSource(stream).connect(analyser);
    const buffer = new Float32Array(analyser.fftSize);
    const hz: number[] = [];
    return await new Promise<string>((resolve) => {
      const finish = () => {
        clearInterval(sample);
        clearTimeout(stop);
        signal.removeEventListener("abort", finish);
        resolve(signal.aborted ? "" : comparePitch(hz, target));
      };
      const sample = setInterval(() => {
        analyser.getFloatTimeDomainData(buffer);
        const value = pitch(buffer, context.sampleRate);
        if (value) hz.push(value);
      }, 40);
      const stop = setTimeout(finish, Math.min(6000, duration + 1400));
      signal.addEventListener("abort", finish, { once: true });
    });
  } finally {
    for (const track of stream?.getTracks() ?? []) track.stop();
    await context.close();
  }
}
