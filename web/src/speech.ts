// Spoken questions use a voice installed on this device. Voices a browser fetches from its maker's
// servers are skipped, so what a learner practises stays here.

const matches = (voice: SpeechSynthesisVoice, tag: string) =>
  voice.localService && voice.lang.replace("_", "-").toLowerCase().startsWith(tag.slice(0, 2).toLowerCase());

/** A local voice for a language tag such as "ja-JP", or null. Browsers may load their list late. */
export async function findVoice(tag: string, waitMs = 1000): Promise<SpeechSynthesisVoice | null> {
  const synth = window.speechSynthesis;
  if (!synth || typeof SpeechSynthesisUtterance === "undefined") return null;
  const find = () => synth.getVoices().find((voice) => matches(voice, tag)) ?? null;
  if (synth.getVoices().length > 0) return find();
  await new Promise<void>((resolve) => {
    const done = () => {
      window.clearTimeout(timer);
      synth.removeEventListener("voiceschanged", done);
      resolve();
    };
    const timer = window.setTimeout(done, waitMs);
    synth.addEventListener("voiceschanged", done);
  });
  return find();
}

export async function speak(text: string, tag: string): Promise<void> {
  const voice = await findVoice(tag);
  if (!voice) return;
  const utterance = new SpeechSynthesisUtterance(text);
  utterance.voice = voice;
  utterance.lang = voice.lang;
  utterance.rate = 0.9;
  window.speechSynthesis.cancel();
  window.speechSynthesis.speak(utterance);
}
