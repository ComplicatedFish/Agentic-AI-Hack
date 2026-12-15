// Voice mode: a Pipecat client over a WebSocket to /api/voice/ws (the app relays it to voice/bot.py,
// which runs Deepgram STT -> Claude -> Deepgram TTS). Hands-free: talk, pause, hear the answer;
// talk over it to interrupt.
//
// Both sides stream into the chat thread live:
// - What you say appears as you say it (Deepgram interim results), then settles on the final text.
// - What CareLoop says is revealed word by word at speaking pace while it talks. Deepgram's TTS
//   doesn't send word timings, so each sentence arrives whole as it starts playing and is paced here.
//   An interruption stops the reveal where the speech stopped.
import { useEffect, useRef, useState } from 'react';
import { PipecatClient } from '@pipecat-ai/client-js';
import { ProtobufFrameSerializer, WebSocketTransport } from '@pipecat-ai/websocket-transport';

type VState = 'off' | 'connecting' | 'listening' | 'speaking' | 'error';

export interface LiveLine {
  id: string;
  role: 'user' | 'bot';
  text: string;
  live: boolean; // still being spoken
}

interface Props {
  onLine: (line: LiveLine) => void; // insert or update the chat message with this id
  onTurnEnd: () => void;
}

const WORDS_PER_SECOND = 2.9; // Aura-2 speaks at roughly 170 words a minute
const wsUrl = () => `${location.protocol === 'https:' ? 'wss:' : 'ws:'}//${location.host}/api/voice/ws`;
let n = 0;
const newId = (role: string) => `v-${role}-${Date.now().toString(36)}-${(n++).toString(36)}`;

export function VoiceButton({ onLine, onTurnEnd }: Props) {
  const [state, setState] = useState<VState>('off');
  const [err, setErr] = useState('');
  const client = useRef<PipecatClient | null>(null);
  const cb = useRef({ onLine, onTurnEnd });
  cb.current = { onLine, onTurnEnd };

  // the user's turn: finals so far plus the current interim
  const user = useRef<{ id: string; finals: string[]; interim: string } | null>(null);
  // the bot's turn: words shown so far and words queued to reveal
  const bot = useRef<{ id: string; shown: string[]; queue: string[]; speaking: boolean } | null>(null);
  const timer = useRef<number | null>(null);
  const seen = useRef<Set<string>>(new Set()); // sentences already shown this session

  const showUser = (live: boolean) => {
    const u = user.current;
    if (!u) return;
    const text = [...u.finals, u.interim].join(' ').replace(/\s+/g, ' ').trim();
    if (text) cb.current.onLine({ id: u.id, role: 'user', text, live });
  };
  const endUser = () => {
    if (!user.current) return;
    user.current.interim = '';
    showUser(false);
    user.current = null;
  };

  const showBot = (live: boolean) => {
    const b = bot.current;
    if (b && b.shown.length) cb.current.onLine({ id: b.id, role: 'bot', text: b.shown.join(' '), live });
  };
  const tick = () => {
    const b = bot.current;
    if (!b) return;
    const w = b.queue.shift();
    if (w) {
      b.shown.push(w);
      showBot(true);
    } else if (!b.speaking) {
      endBot(); // spoken and fully revealed
    }
  };
  const startTimer = () => {
    if (timer.current === null) timer.current = window.setInterval(tick, 1000 / WORDS_PER_SECOND);
  };
  const stopTimer = () => {
    if (timer.current !== null) window.clearInterval(timer.current);
    timer.current = null;
  };
  const endBot = (cut = false) => {
    const b = bot.current;
    if (!b) return;
    if (!cut) b.shown.push(...b.queue.splice(0)); // finished normally: show anything left
    showBot(false);
    bot.current = null;
    stopTimer();
    cb.current.onTurnEnd();
  };

  const reset = () => {
    endUser();
    endBot();
  };

  const stop = async () => {
    const c = client.current;
    client.current = null;
    reset();
    setState('off');
    if (c) await c.disconnect().catch(() => undefined);
  };

  const start = async () => {
    if (!window.isSecureContext) {
      setErr('The microphone needs HTTPS. Open CareLoop with https://');
      setState('error');
      return;
    }
    setErr('');
    setState('connecting');
    const c = new PipecatClient({
      transport: new WebSocketTransport({ serializer: new ProtobufFrameSerializer(), recorderSampleRate: 16000, playerSampleRate: 24000 }),
      enableMic: true,
      enableCam: false,
      callbacks: {
        onBotReady: () => setState('listening'),
        onUserStartedSpeaking: () => {
          if (bot.current?.speaking) endBot(true); // barge-in: keep only what was said
        },
        onUserInput: (d) => {
          if (d.input_type !== 'transcription' || !d.text.trim()) return;
          if (bot.current) endBot(true);
          if (!user.current) user.current = { id: newId('user'), finals: [], interim: '' };
          if (d.final) {
            user.current.finals.push(d.text.trim());
            user.current.interim = '';
          } else {
            user.current.interim = d.text.trim();
          }
          showUser(true);
        },
        onBotStartedSpeaking: () => {
          endUser();
          setState('speaking');
          if (!bot.current) bot.current = { id: newId('bot'), shown: [], queue: [], speaking: true };
          bot.current.speaking = true;
          startTimer();
        },
        onBotOutput: (d) => {
          if (d.output_type !== 'sentence' || !d.text?.trim() || d.will_be_spoken === false) return;
          // Pipecat reports each sentence twice: once when the text is ready (spoken: false) and
          // again once it has been synthesized (spoken: true). Keep the spoken copy; it also lines
          // up with the audio. The seen-set guards against any other repeat.
          if (d.spoken === false) return;
          const key = `${d.segment_id ?? ''}|${d.text.trim()}`;
          if (seen.current.has(key)) return;
          seen.current.add(key);
          endUser();
          if (!bot.current) bot.current = { id: newId('bot'), shown: [], queue: [], speaking: true };
          bot.current.queue.push(...d.text.trim().split(/\s+/));
          startTimer();
        },
        onBotStoppedSpeaking: () => {
          setState('listening');
          if (bot.current) bot.current.speaking = false; // the timer finishes the reveal, then ends the turn
        },
        onDisconnected: () => {
          if (client.current) {
            client.current = null;
            reset();
            setState('off');
          }
        },
        onError: (m) => {
          setErr(typeof m?.data === 'object' && m.data && 'message' in m.data ? String((m.data as { message: unknown }).message) : 'Voice error');
        },
      },
    });
    client.current = c;
    try {
      await c.initDevices();
      await c.connect({ wsUrl: wsUrl() });
    } catch (e) {
      client.current = null;
      setErr(e instanceof Error ? e.message : 'Could not start voice. Is the voice service running?');
      setState('error');
    }
  };

  useEffect(
    () => () => {
      stopTimer();
      void client.current?.disconnect().catch(() => undefined);
    },
    [],
  );

  const on = state === 'connecting' || state === 'listening' || state === 'speaking';
  const label = { off: 'Talk', connecting: 'Connecting…', listening: 'Listening', speaking: 'Speaking', error: 'Talk' }[state];
  return (
    <div className="voice">
      <button
        type="button"
        className={`mic ${state}`}
        aria-pressed={on}
        aria-label={on ? 'Stop voice mode' : 'Start voice mode'}
        onClick={() => (on ? stop() : start())}
      >
        <svg width="18" height="18" viewBox="0 0 20 20" aria-hidden="true">
          <rect x="7" y="2.5" width="6" height="10" rx="3" fill="none" stroke="currentColor" strokeWidth="1.8" />
          <path d="M4.5 9.5a5.5 5.5 0 0 0 11 0M10 15v2.5" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
        </svg>
        <span>{label}</span>
      </button>
      {err && <span className="err small" role="status">{err}</span>}
    </div>
  );
}
