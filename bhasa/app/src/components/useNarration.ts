import { useEffect, useRef, useState } from "react";
import { loadPackAudio } from "../lib/packAudio";
import { speakLocalText } from "../lib/pitch";
import type { HostConnection } from "../lib/storage";

export function useNarration(conn: HostConnection, pack: string) {
  const [active, setActive] = useState<number | null>(null);
  const [paused, setPaused] = useState(false);
  const [rate, setRate] = useState(1);
  const [error, setError] = useState("");
  const playback = useRef<{ dispose: () => void; pause: (paused: boolean) => void } | null>(null);
  useEffect(() => () => playback.current?.dispose(), []);
  function stop() {
    playback.current?.dispose();
    playback.current = null;
    setActive(null);
    setPaused(false);
    setError("");
  }
  function toggle() {
    if (!playback.current) return;
    playback.current.pause(!paused);
    setPaused(!paused);
  }
  function play(lines: string[], start = 0, asset?: string) {
    stop();
    if (!lines.length) return;
    const controller = new AbortController();
    const signal = controller.signal;
    let audio: HTMLAudioElement | undefined;
    let url = "";
    let speaking = false;
    let held = false;
    function unavailable() {
      if (signal.aborted) return;
      stop();
      setError("No device voice available. Install an offline voice for this language to listen.");
    }
    function speak(i: number) {
      if (signal.aborted) return;
      const line = lines[i];
      if (!line) {
        stop();
        return;
      }
      setActive(start + i);
      speaking = true;
      if (!speakLocalText(line, pack, rate, () => speak(i + 1), unavailable)) unavailable();
      else if (held) window.speechSynthesis.pause();
    }
    playback.current = {
      dispose() {
        controller.abort();
        if (speaking) {
          window.speechSynthesis?.cancel();
          if (held) window.speechSynthesis?.resume();
        }
        audio?.pause();
        if (url) URL.revokeObjectURL(url);
      },
      pause(value) {
        held = value;
        if (audio) {
          if (held) audio.pause();
          else void audio.play().catch(unavailable);
        } else if (speaking) {
          if (held) window.speechSynthesis.pause();
          else window.speechSynthesis.resume();
        }
      },
    };
    setActive(start);
    if (!asset) {
      speak(0);
      return;
    }
    void loadPackAudio(conn, asset, signal)
      .then(async (blob) => {
        if (signal.aborted) return;
        url = URL.createObjectURL(blob);
        audio = new Audio(url);
        audio.playbackRate = rate;
        audio.onended = () => {
          if (!signal.aborted) stop();
        };
        // Untimed narration only provides a duration. Estimate boundaries by text length.
        const length = lines.join("").length;
        audio.ontimeupdate = () => {
          if (!audio?.duration || signal.aborted) return;
          let offset = (audio.currentTime / audio.duration) * length;
          const index = lines.findIndex((line) => {
            offset -= line.length;
            return offset < 0;
          });
          if (index >= 0) setActive(start + index);
        };
        if (!held) await audio.play();
      })
      .catch(() => {
        if (!signal.aborted) {
          audio = undefined;
          speak(0);
        }
      });
  }
  return {
    active,
    paused,
    rate,
    error,
    play,
    stop,
    toggle,
    changeRate() {
      stop();
      setRate(rate === 1 ? 0.75 : 1);
    },
  };
}
