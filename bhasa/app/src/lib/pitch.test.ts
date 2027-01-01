import { afterEach, expect, it, vi } from "vitest";
import {
  comparePitch,
  comparePitchDetailed,
  hasLocalVoiceForLocale,
  listen,
  pitch,
  speakLocalText,
} from "./pitch";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});
it("distinguishes silence, voiced frequency, DC-offset mic frames, and relative contours", () => {
  expect(pitch(new Float32Array(2048), 48000)).toBeNull();
  for (const hz of [110, 220, 400])
    expect(
      pitch(
        Float32Array.from({ length: 2048 }, (_, i) => 0.15 + 0.08 * Math.sin((2 * Math.PI * hz * i) / 48000)),
        48000,
      ),
    ).toBeCloseTo(hz, 0);
  expect(comparePitch([], [0, 1, 0])).toContain("Too little");
  expect(comparePitch([110, 220, 110], [0, 1, 0])).toContain("Close");
  expect(comparePitch([220, 110, 220], [0, 1, 0])).toContain("differed");

  const detailed = comparePitchDetailed([110, 160, 220, 150, 110], [0, 0.5, 1, 0.5, 0]);
  expect(detailed.matched).toBe(true);
  expect(detailed.observedNormalized).toHaveLength(5);
});

it("never falls back to en-US voices for ja/hi in speakLocalText", () => {
  const speak = vi.fn();
  vi.stubGlobal(
    "SpeechSynthesisUtterance",
    class {
      text = "";
      voice = null;
      lang = "";
      rate = 1;
    },
  );
  vi.stubGlobal("speechSynthesis", {
    getVoices: () => [{ lang: "en-US", localService: true, name: "Microsoft David" }],
    speak,
    cancel: vi.fn(),
  });
  expect(hasLocalVoiceForLocale("ja")).toBe(false);
  expect(speakLocalText("おはよう", "ja")).toBe(false);
  expect(speak).not.toHaveBeenCalled();

  vi.stubGlobal("speechSynthesis", {
    getVoices: () => [{ lang: "ja-JP", localService: true, name: "Kyoko" }],
    speak,
    cancel: vi.fn(),
  });
  expect(hasLocalVoiceForLocale("ja")).toBe(true);
  expect(speakLocalText("おはよう", "ja")).toBe(true);
  expect(speak).toHaveBeenCalledOnce();
});
it.each(["abort", "timeout", "denied", "missing"])(
  "releases local audio on %s without sending samples",
  async (mode) => {
    vi.useFakeTimers();
    const stop = vi.fn(),
      close = vi.fn(),
      fetcher = vi.fn();
    vi.stubGlobal("fetch", fetcher);
    const getUserMedia = vi.fn(async () => {
      if (mode === "denied") throw new DOMException("Denied", "NotAllowedError");
      return { getTracks: () => [{ stop }] };
    });
    vi.stubGlobal("navigator", mode === "missing" ? {} : { mediaDevices: { getUserMedia } });
    vi.stubGlobal(
      "AudioContext",
      class {
        sampleRate = 48000;
        close = close;
        resume = vi.fn();
        createMediaStreamSource() {
          return { connect: vi.fn() };
        }
        createAnalyser() {
          return { fftSize: 2048, getFloatTimeDomainData: vi.fn() };
        }
      },
    );
    const control = new AbortController();
    const result = listen([0, 1, 0], 1200, control.signal);
    if (mode === "missing" || mode === "denied") await expect(result).rejects.toThrow();
    else {
      await vi.advanceTimersByTimeAsync(100);
      if (mode === "abort") control.abort();
      else await vi.advanceTimersByTimeAsync(4000);
      await result;
      expect(stop).toHaveBeenCalledOnce();
    }
    expect(close).toHaveBeenCalledTimes(mode === "missing" ? 0 : 1);
    expect(fetcher).not.toHaveBeenCalled();
  },
);
