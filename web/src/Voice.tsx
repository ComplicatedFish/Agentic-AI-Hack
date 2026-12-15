// Voice mode: a Pipecat client over a WebSocket to /api/voice/ws (the app relays it to voice/bot.py,
// which runs Deepgram STT -> Claude -> Deepgram TTS). Hands-free: talk, pause, hear the answer;
// talk over it to interrupt. Transcripts land in the chat thread like typed messages.
import { useEffect, useRef, useState } from 'react';
import { PipecatClient } from '@pipecat-ai/client-js';
import { ProtobufFrameSerializer, WebSocketTransport } from '@pipecat-ai/websocket-transport';

type VState = 'off' | 'connecting' | 'listening' | 'speaking' | 'error';

interface Props {
  onUser: (text: string) => void;
  onBot: (text: string) => void;
  onTurnEnd: () => void;
}

const wsUrl = () => `${location.protocol === 'https:' ? 'wss:' : 'ws:'}//${location.host}/api/voice/ws`;

export function VoiceButton({ onUser, onBot, onTurnEnd }: Props) {
  const [state, setState] = useState<VState>('off');
  const [err, setErr] = useState('');
  const client = useRef<PipecatClient | null>(null);
  const botText = useRef<string[]>([]);
  const cb = useRef({ onUser, onBot, onTurnEnd });
  cb.current = { onUser, onBot, onTurnEnd };

  const flushBot = () => {
    const text = botText.current.join(' ').replace(/\s+/g, ' ').trim();
    botText.current = [];
    if (text) cb.current.onBot(text);
  };

  const stop = async () => {
    const c = client.current;
    client.current = null;
    flushBot();
    setState('off');
    if (c) await c.disconnect().catch(() => undefined);
  };

  const start = async () => {
    if (!window.isSecureContext) {
      setErr('The microphone needs HTTPS. Open CareLoop through the tunnel URL.');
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
        onUserInput: (d) => {
          if (d.final && d.text.trim()) cb.current.onUser(d.text.trim());
        },
        onBotOutput: (d) => {
          if (d.output_type === 'sentence' && d.text) botText.current.push(d.text);
        },
        onBotStartedSpeaking: () => setState('speaking'),
        onBotStoppedSpeaking: () => {
          setState('listening');
          flushBot();
          cb.current.onTurnEnd();
        },
        onDisconnected: () => {
          if (client.current) {
            client.current = null;
            flushBot();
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

  useEffect(() => () => void client.current?.disconnect().catch(() => undefined), []);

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
