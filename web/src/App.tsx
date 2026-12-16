import React, { useCallback, useEffect, useRef, useState } from 'react';
import PeoplePage from './People';
import { VoiceButton } from './Voice';
import { Action, Answer, ApiError, Call, Change, Home, ItemDetail, Message, OpenItem, PersonInfo, Proposal, Reminder, Schedule, Scheduled, Source, Why, api, asPerson, setOpenPerson } from './api';

type Tab = 'chat' | 'people' | 'approvals' | 'reminders';

type Block =
  | { kind: 'answer'; answer: Answer }
  | { kind: 'home' }
  | { kind: 'item'; id: number }
  | { kind: 'draft'; id: number; person?: string; action?: Action } // person: whose record it's in
  | { kind: 'call'; call: Call }
  | { kind: 'update'; proposal: Proposal }
  | { kind: 'changes'; changes: Change[] }
  | { kind: 'chips'; options: string[] }
  | { kind: 'error'; text: string };

interface Msg {
  id: string;
  role: 'user' | 'bot';
  text?: string;
  blocks?: Block[];
  live?: boolean; // voice mode: still being spoken
}

interface UiState {
  onboarded: boolean;
  view: 'maya' | 'ruth';
  msgs: Msg[];
  boot?: string; // the server start this chat belongs to
}

const UI_STORE = 'careloop-ui:v1';
let seq = 0;
const uid = () => `${Date.now().toString(36)}${(seq++).toString(36)}`;

function loadUi(): UiState {
  try {
    const raw = localStorage.getItem(UI_STORE);
    if (raw) return { ...({ onboarded: false, view: 'maya', msgs: [] } as UiState), ...(JSON.parse(raw) as Partial<UiState>) };
  } catch {
    /* ignore */
  }
  return { onboarded: false, view: 'maya', msgs: [] };
}

const fmtDate = (iso: string) => {
  const d = new Date(iso + (iso.length === 10 ? 'T12:00:00' : ''));
  return d.toLocaleDateString('en-US', { weekday: 'short', month: 'short', day: 'numeric' });
};

// Where a message goes: structured flows for clear intents, the ask agent for everything else.
type Intent =
  | { kind: 'home' }
  | { kind: 'update' }
  | { kind: 'call'; contact: string; text: string }
  | { kind: 'draft'; what: 'refax_request' | 'patient_reminder'; request?: string }
  | { kind: 'ask'; about?: 'build' };

// Names that mean the person cared for: "Mom", "Ruth", or whatever the profile says.
export interface Names {
  first: string; // "Ruth"
  owner: string; // "Maya"
  words: string[]; // lowercase words that mean the person
}

export function namesFrom(home: Home | null): Names {
  const c = home?.circle ?? {};
  const first = (c.patient || '').split(' ')[0] || c.preferred_name || '';
  const words = ['mom', 'dad', 'mum', 'grandma', 'grandpa', first, c.preferred_name || '']
    .map((w) => w.toLowerCase().trim())
    .filter(Boolean);
  return { first: first || 'them', owner: (c.owner || '').split(' ')[0], words: [...new Set(words)] };
}

const esc = (w: string) => w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
const QUESTION = /^(what|when|where|who|why|how|is|are|does|do|did|can|could|should|will|would|has|have|which|tell me|show me|list|any|hi|hello|hey|thanks|thank you)\b/;

function route(text: string, names: Names): Intent {
  const t = text.toLowerCase().trim();
  const them = names.words.map(esc).join('|') || 'mom';
  if (/^(what needs me( today)?|today|home|open items)\??$/.test(t)) return { kind: 'home' };
  const phone = /\d{3}[-. ]?\d{4}/.test(t);
  if (/^(log( a)? call|i (just )?(called|spoke)|called |spoke )/.test(t) || (phone && /(confirmed|said|told me|re-?faxed)/.test(t))) {
    const contact = /lee|cardio|office/.test(t)
      ? "Dr. Lee's office"
      : /dana|express/.test(t)
        ? 'Express Scripts'
        : /summit/.test(t)
          ? 'Summit Blue'
          : /pharm/.test(t)
            ? 'Northbrook Pharmacy'
            : (text.match(/(?:called|spoke (?:to|with)|talked to)\s+([^,.:;]+)/i)?.[1]?.trim().slice(0, 60) ?? 'Call');
    return { kind: 'call', contact, text: text.replace(/^log( a)? call:?\s*/i, '') };
  }
  if (new RegExp(`(remind|nudge|message|whatsapp|text).*\\b(${them})\\b|\\b(${them})\\b.*(remind|whatsapp)`).test(t)) {
    // "Remind Ruth" alone sends the standard nudge; with a time or a task it becomes a scheduled reminder.
    const rest = t.replace(new RegExp(`^(remind|nudge|message|whatsapp|text)\\s+(${them})`), '');
    const specific = /\b(to|at|in|tonight|tomorrow|morning|evening|am|pm)\b/.test(rest);
    return { kind: 'draft', what: 'patient_reminder', request: specific ? text.trim() : undefined };
  }
  if (/(draft|write|prepare).*(re-?fax|fax|request|letter)|^re-?fax/.test(t)) return { kind: 'draft', what: 'refax_request' };
  if (/why do you (require|need) approval|how (were|was) (you|careloop) built/.test(t)) return { kind: 'ask', about: 'build' };
  // A statement ("Her metoprolol was refilled today, 90 days") may change the record: propose it.
  // Questions, greetings and very short messages go to the ask agent.
  if (!t.endsWith('?') && !QUESTION.test(t) && t.split(/\s+/).length >= 3) return { kind: 'update' };
  return { kind: 'ask' };
}

export default function App() {
  const [ui, setUi] = useState<UiState>(loadUi);
  const [tab, setTab] = useState<Tab>('chat');
  const [home, setHome] = useState<Home | null>(null);
  const [actions, setActions] = useState<Action[]>([]);
  const [thinking, setThinking] = useState(false);
  const [why, setWhy] = useState<number | null>(null);
  const [menu, setMenu] = useState(false);
  const [toast, setToast] = useState('');
  const [offline, setOffline] = useState(false);

  useEffect(() => {
    try {
      localStorage.setItem(UI_STORE, JSON.stringify(ui));
    } catch {
      /* ignore */
    }
  }, [ui]);
  useEffect(() => {
    if (!toast) return;
    const t = setTimeout(() => setToast(''), 3500);
    return () => clearTimeout(t);
  }, [toast]);

  const refresh = useCallback(async () => {
    try {
      // Who's open first (it can change from the People page, a chat card or voice), then their drafts.
      const h = await api.home();
      setOpenPerson(h.person?.id);
      const a = await api.actions();
      // The server restarted since this chat began: start a clean chat (memory is on the server).
      setUi((u) => (u.boot === h.boot ? u : { ...u, boot: h.boot, msgs: [] }));
      setHome(h);
      setActions(a);
      setOffline(false);
    } catch {
      setOffline(true);
    }
  }, []);
  useEffect(() => {
    refresh();
  }, [refresh]);

  const push = (m: Omit<Msg, 'id'>) => setUi((u) => ({ ...u, msgs: [...u.msgs, { id: uid(), ...m }] }));
  const bot = (text: string | undefined, blocks: Block[] = []) => push({ role: 'bot', text, blocks });

  // A reminder request CareLoop asked a question about ("9am or 9pm?"); the next message answers it.
  const clarifyFor = useRef<{ request: string; question: string } | null>(null);

  const draft = async (what: Action['kind'], itemId?: number, request?: string) => {
    const conflict = home?.needs_you.find((i) => i.kind === 'fact_conflict');
    const blocked = home?.needs_you.find((i) => i.kind === 'refill_blocked_by_pa');
    const res = await api.draft(what, itemId ?? (what === 'refax_request' ? (conflict ?? blocked)?.id : undefined), request);
    if ('clarify' in res) {
      clarifyFor.current = { request: res.request ?? request ?? '', question: res.clarify };
      bot(res.clarify);
      return;
    }
    const a = res;
    await refresh();
    const first = a.person?.first || namesFrom(home).first;
    if (what === 'patient_reminder')
      bot(
        a.schedule?.cancel
          ? `This stops the daily WhatsApp reminder for ${first}. Approve it to turn it off.`
          : a.schedule
            ? `Here's the daily WhatsApp message for ${first}, ${a.schedule_text.toLowerCase()}. It starts only when you approve it.`
            : a.send_at
              ? `Here's the WhatsApp message for ${first}, set for ${a.send_at_local}. It's scheduled only when you approve it.`
              : `Here's exactly what ${first} would get. It goes out only when you approve it.`,
        [{ kind: 'draft', id: a.id, person: a.person?.id, action: a }],
      );
    else
      bot(
        a.needs_check
          ? 'Drafted. One of these numbers is part of a conflict, so check it before you approve.'
          : 'Drafted. Check it, then approve.',
        [{ kind: 'draft', id: a.id, person: a.person?.id, action: a }],
      );
  };

  // "For Arnav Nepal: ..." when a message went to someone other than the person open.
  const forWhom = (p?: PersonInfo) => (p && home?.person && p.id !== home.person.id && p.name ? `For ${p.name}: ` : '');

  const send = async (text: string) => {
    if (!text.trim() || thinking) return;
    setTab('chat');
    push({ role: 'user', text: text.trim() });
    setThinking(true);
    try {
      // Answering CareLoop's question about a reminder: send the original request with the answer.
      if (clarifyFor.current && text.trim().length < 80 && !text.trim().endsWith('?')) {
        const { request, question } = clarifyFor.current;
        clarifyFor.current = null;
        await draft('patient_reminder', undefined, `${request}\nYou asked: "${question}"\nThey answered: "${text.trim()}"`.slice(0, 600));
        return;
      }
      clarifyFor.current = null;
      let intent = route(text, namesFrom(home));
      // Keywords didn't settle it: ask Claude (typos, "can you change...", calls without the usual words).
      if ((intent.kind === 'ask' && !intent.about) || intent.kind === 'update') {
        const r = await api.route(text).catch(() => null);
        if (r?.intent === 'reminder') intent = { kind: 'draft', what: 'patient_reminder', request: text.trim() };
        else if (r?.intent === 'update') intent = { kind: 'update' };
        else if (r?.intent === 'call') intent = { kind: 'call', contact: r.contact || 'Call', text: text.trim() };
        else if (r?.intent === 'refax') intent = { kind: 'draft', what: 'refax_request' };
        else if (r?.intent === 'question') intent = { kind: 'ask' };
      }
      if (intent.kind === 'home') {
        await refresh();
        bot(undefined, [{ kind: 'home' }, { kind: 'chips', options: ["What's unresolved for Mom?", 'Draft the re-fax request', 'Log a call'] }]);
      } else if (intent.kind === 'call') {
        if (intent.text.length < 12) {
          bot('Who did you speak to, and what did they say? Write it the way they said it.', [
            { kind: 'chips', options: ["Dr. Lee's office confirmed 1-800-555-0100 is retired. They re-faxed to 1-800-555-0142 today."] },
          ]);
        } else {
          const res = await api.logCall(intent.contact, intent.text);
          if ('clarify' in res) {
            bot(res.clarify);
            return;
          }
          const call = res;
          bot(forWhom(call.person) + (call.card.length || call.updates?.length ? "Here's what this call changes. Check it before I save it." : 'Save this call to the record?'), [{ kind: 'call', call }]);
        }
      } else if (intent.kind === 'update') {
        const proposal = await api.propose(text);
        const remind = /\bremind/i.test(text);
        if (proposal.notice) {
          bot(proposal.notice);
        } else if (proposal.new_person) {
          // A new person: their reminder is drafted once their record exists (after Save).
          bot(`This adds ${proposal.new_person} as a new person you care for, with a record of their own. Check it before I save it.`, [
            { kind: 'update', proposal: { ...proposal, reminder: remind ? text.trim() : undefined } },
          ]);
        } else if (proposal.changes.length) {
          bot(forWhom(proposal.person) + "Here's what I'd change in the record. Check it before I save it.", [{ kind: 'update', proposal }]);
          // "...and remind him every day at 4pm": the reminder part gets its own draft.
          if (remind) await draft('patient_reminder', undefined, text.trim());
        } else {
          if (proposal.id) await asPerson(proposal.person?.id, () => api.discardUpdate(proposal.id)).catch(() => undefined);
          const answer = await api.ask(text);
          if ('clarify' in answer) bot(answer.clarify);
          else bot(forWhom(answer.person) || undefined, [{ kind: 'answer', answer }]);
        }
      } else if (intent.kind === 'draft') {
        await draft(intent.what, undefined, intent.request);
      } else {
        const answer = await api.ask(text, intent.about);
        if ('clarify' in answer) bot(answer.clarify);
        else bot(forWhom(answer.person) || undefined, [{ kind: 'answer', answer }]);
      }
    } catch (e) {
      bot(undefined, [{ kind: 'error', text: e instanceof ApiError ? e.message : "I couldn't reach CareLoop. Is the server running?" }]);
    } finally {
      setThinking(false);
    }
  };

  const pending = actions.filter((a) => a.status === 'pending').length;
  const names = namesFrom(home);
  const sample = (home?.circle.kind ?? 'sample') === 'sample' && !!home?.circle.patient;

  const resetting = useRef(false);
  const reset = async (mode: 'blank' | 'sample') => {
    setMenu(false);
    if (resetting.current) return; // a reset is already running
    const ok = window.confirm(
      mode === 'blank'
        ? 'Start blank? This deletes everything in CareLoop (people, medicines, calls, drafts, reminders) and empties its memory.'
        : 'Load the sample data (Ruth Alvarez)? This replaces everything in CareLoop and its memory. It takes a minute with Cognee.',
    );
    if (!ok) return;
    setToast(mode === 'blank' ? 'Clearing everything' : 'Loading the sample data. This takes a minute.');
    resetting.current = true;
    try {
      await api.reset(mode);
      setUi((u) => ({ ...u, msgs: [], onboarded: mode === 'sample' }));
      setTab(mode === 'blank' ? 'people' : 'chat');
      await refresh();
      setToast(mode === 'blank' ? 'Started blank. Add who you care for.' : 'Sample data loaded.');
    } catch (e) {
      setToast(e instanceof ApiError ? e.message : 'Reset failed.');
    } finally {
      resetting.current = false;
    }
  };

  if (!ui.onboarded)
    return (
      <Onboarding
        home={home}
        onDone={async (own) => {
          setUi((u) => ({ ...u, onboarded: true }));
          await refresh();
          if (own) setTab('people');
        }}
      />
    );
  if (ui.view === 'ruth') return <Ruth home={home} onBack={() => setUi((u) => ({ ...u, view: 'maya' }))} />;

  return (
    <div className="shell">
      <a className="skip" href="#main">Skip to content</a>
      <header className="bar">
        <div className="brand">
          <span className="orb" aria-hidden="true" />
          <span className="word">CareLoop</span>
          {sample && <span className="pill-sample">Sample data</span>}
          {(home?.persons?.length ?? 0) > 1 && (
            <label className="pswitch">
              <span className="sr-only">Person open</span>
              <select
                value={home?.person.id}
                onChange={async (e) => {
                  const pick = home?.persons.find((x) => x.id === e.target.value);
                  await api.openPerson(e.target.value);
                  await refresh();
                  if (pick) bot(`Now looking at ${pick.name}. Chat, approvals and reminders are theirs until you switch.`);
                }}
              >
                {home?.persons.map((x) => (
                  <option key={x.id} value={x.id}>
                    {x.name || 'No name yet'}
                  </option>
                ))}
              </select>
            </label>
          )}
        </div>
        <nav className="seg" aria-label="Sections">
          {(
            [
              ['chat', 'Chat', 0],
              ['people', 'People', 0],
              ['approvals', 'Approvals', pending],
              ['reminders', 'Reminders', 0],
            ] as [Tab, string, number][]
          ).map(([k, label, count]) => (
            <button key={k} aria-current={tab === k ? 'page' : undefined} onClick={() => setTab(k)}>
              {label}
              {count > 0 && (
                <span className="count" aria-label={`${count} waiting`}>
                  {count}
                </span>
              )}
            </button>
          ))}
        </nav>
        <div className="bar-right">
          <button className="ghost" onClick={() => setUi((u) => ({ ...u, view: 'ruth' }))}>
            {names.first === 'them' ? 'Their view' : `${names.first}'s view`}
          </button>
          <div className="menu-wrap">
            <button className="icon" aria-label="More" aria-expanded={menu} onClick={() => setMenu(!menu)}>
              <svg width="20" height="20" viewBox="0 0 20 20" aria-hidden="true">
                <circle cx="4" cy="10" r="1.8" />
                <circle cx="10" cy="10" r="1.8" />
                <circle cx="16" cy="10" r="1.8" />
              </svg>
            </button>
            {menu && (
              <div className="menu" role="menu">
                <button role="menuitem" onClick={() => { setMenu(false); setUi((u) => ({ ...u, msgs: [] })); setTab('chat'); }}>
                  New chat
                </button>
                <button role="menuitem" onClick={() => { setMenu(false); refresh(); setToast('Refreshed from the server.'); }}>
                  Refresh
                </button>
                <button role="menuitem" onClick={() => reset('blank')}>
                  Start blank (your own data)
                </button>
                <button role="menuitem" onClick={() => reset('sample')}>
                  Load sample data
                </button>
              </div>
            )}
          </div>
        </div>
      </header>
      {offline && <div className="banner" role="status">Can't reach the CareLoop server. Start it with ./run.sh, then refresh.</div>}

      <main id="main" className="main">
        {tab === 'chat' && (
          <Chat
            msgs={ui.msgs}
            home={home}
            actions={actions}
            thinking={thinking}
            send={send}
            refresh={refresh}
            bot={bot}
            draft={draft}
            openWhy={setWhy}
            voice={
              <VoiceButton
                onLine={(l) =>
                  setUi((u) => {
                    const i = u.msgs.findIndex((m) => m.id === l.id);
                    const m: Msg = { id: l.id, role: l.role, text: l.text, live: l.live };
                    if (i < 0) return { ...u, msgs: [...u.msgs, m] };
                    const msgs = u.msgs.slice();
                    msgs[i] = { ...msgs[i], ...m };
                    return { ...u, msgs };
                  })
                }
                onTurnEnd={() => void refresh()}
              />
            }
          />
        )}
        {tab === 'people' && <PeoplePage onChanged={() => void refresh()} toast={setToast} />}
        {tab === 'approvals' && <Approvals actions={actions} refresh={refresh} send={send} />}
        {tab === 'reminders' && <Reminders send={send} names={names} />}
      </main>
      {why !== null && <WhySheet id={why} onClose={() => setWhy(null)} />}
      {toast && <div className="toast" role="status">{toast}</div>}
    </div>
  );
}

// ---------------------------------------------------------------- chat

const SUGGEST = [
  { t: "What's unresolved for Mom?", d: 'Everything open, with sources' },
  { t: 'Draft the re-fax request', d: 'For Dr. Lee’s office, you approve it' },
  { t: "Dr. Lee's office confirmed 1-800-555-0100 is retired. They re-faxed to 1-800-555-0142 today.", d: "Dr. Lee's office confirmed the fax number", label: 'Log a call' },
  { t: 'Remind Mom at 7pm to take her evening pills', d: 'A WhatsApp reminder, sent at that time' },
];

interface ChatProps {
  msgs: Msg[];
  home: Home | null;
  actions: Action[];
  thinking: boolean;
  send: (t: string) => void;
  refresh: () => Promise<void>;
  bot: (text: string | undefined, blocks?: Block[]) => void;
  draft: (what: Action['kind'], itemId?: number, request?: string) => Promise<void>;
  openWhy: (id: number) => void;
  voice: React.ReactNode;
}

function Chat(p: ChatProps) {
  const endRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' });
  }, [p.msgs.length, p.thinking]);
  const empty = p.msgs.length === 0;
  const urgent = p.home?.needs_you.filter((i) => i.severity === 'urgent').length ?? 0;
  const n = namesFrom(p.home);
  const name = n.first;
  const own = p.home?.circle.kind === 'own';
  const call = (p.home?.circle.preferred_name || name).trim();
  const suggest = own
    ? [
        { t: `What's coming up for ${call}?`, d: 'Refills, deadlines and promises, with sources' },
        { t: `${call}'s metoprolol was refilled today, 90 days`, d: 'Tell CareLoop something; you confirm the change', label: 'Update the record' },
        { t: `I called the pharmacy, they said the refill will be ready Friday`, d: 'Log a call', label: 'Log a call' },
        { t: `Remind ${call} at 7pm to take the evening pills`, d: 'A WhatsApp reminder, sent at that time' },
      ]
    : SUGGEST;
  const hour = new Date().getHours();
  const greet = hour < 12 ? 'Good morning' : hour < 18 ? 'Good afternoon' : 'Good evening';

  return (
    <div className={empty ? 'chat empty' : 'chat'}>
      {empty ? (
        <div className="hello">
          <div className="glow" aria-hidden="true" />
          <h1>
            {greet}
            {n.owner ? `, ${n.owner}` : ''}
          </h1>
          <p className="sub">
            {!p.home
              ? 'Loading.'
              : own && !p.home.circle.patient
                ? 'Start on the People tab: who you care for, their medicines and contacts. Or just tell me here.'
                : `${urgent > 0 ? `${urgent} urgent things for ${name} today.` : `Nothing urgent for ${name} today.`} Ask about medicines, calls and letters, or tell me what changed.`}
          </p>
          <div className="suggest">
            {suggest.map((x) => (
              <button key={x.t} onClick={() => p.send(x.t)}>
                <span className="st">{x.label ?? x.t}</span>
                <span className="sd">{x.d}</span>
              </button>
            ))}
          </div>
          <button className="ghost small-btn" onClick={() => p.send('What needs me today?')}>
            What needs me today?
          </button>
        </div>
      ) : (
        <div className="thread" aria-live="polite">
          {p.msgs.map((m) => (
            <div key={m.id} className={`msg ${m.role}${m.live ? ' live' : ''}`}>
              {m.role === 'bot' && <span className="avatar" aria-hidden="true" />}
              <div className="body">
                <span className="sr">{m.role === 'bot' ? 'CareLoop:' : 'You:'}</span>
                {m.text && <p>{m.text}</p>}
                {m.blocks?.map((b, i) => <BlockView key={i} b={b} {...p} />)}
              </div>
            </div>
          ))}
          {p.thinking && (
            <div className="msg bot">
              <span className="avatar spin" aria-hidden="true" />
              <div className="body">
                <p className="shimmer">Checking calls, letters and labels</p>
              </div>
            </div>
          )}
          <div ref={endRef} />
        </div>
      )}
      <Composer send={p.send} disabled={p.thinking} voice={p.voice} />
    </div>
  );
}

function Composer({ send, disabled, voice }: { send: (t: string) => void; disabled: boolean; voice?: React.ReactNode }) {
  const [v, setV] = useState('');
  const ref = useRef<HTMLTextAreaElement>(null);
  const submit = () => {
    if (!v.trim() || disabled) return;
    send(v);
    setV('');
  };
  useEffect(() => {
    if (ref.current) {
      ref.current.style.height = 'auto';
      ref.current.style.height = Math.min(ref.current.scrollHeight, 160) + 'px';
    }
  }, [v]);
  return (
    <div className="composer-wrap">
      <form className="composer" onSubmit={(e) => { e.preventDefault(); submit(); }}>
        <label htmlFor="box" className="sr">
          Message CareLoop
        </label>
        <textarea
          id="box"
          ref={ref}
          rows={1}
          value={v}
          placeholder="Ask, log a call, or draft something"
          onChange={(e) => setV(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey) {
              e.preventDefault();
              submit();
            }
          }}
        />
        <button className="send" aria-label="Send" disabled={disabled || !v.trim()}>
          <svg width="18" height="18" viewBox="0 0 20 20" aria-hidden="true">
            <path d="M10 16V4M4.5 9.5 10 4l5.5 5.5" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
        </button>
      </form>
      {voice}
    </div>
  );
}

function Sources({ srcs }: { srcs: Source[] }) {
  if (!srcs.length) return null;
  return (
    <ul className="srcs" aria-label="Sources">
      {srcs.map((s) => (
        <li key={s.n} title={s.detail ?? ''}>
          <span className="n">{s.n}</span>
          {s.label}
          {s.date ? ` · ${s.date}` : ''}
          {s.status && s.status !== 'current' ? ' · retired' : ''}
        </li>
      ))}
    </ul>
  );
}

function AnswerText({ text }: { text: string }) {
  const lines = text.split('\n');
  return (
    <>
      {lines.map((line, i) => (
        <p key={i}>
          {line.split(/(\[\d+\])/g).map((part, j) =>
            /^\[\d+\]$/.test(part) ? (
              <sup key={j} className="cite">
                {part.slice(1, -1)}
              </sup>
            ) : (
              <span key={j}>{part}</span>
            ),
          )}
        </p>
      ))}
    </>
  );
}

function sevWord(s: string) {
  return s === 'urgent' ? 'Urgent' : s === 'high' ? 'High' : 'Normal';
}

function ItemRow({ it, onOpen, onDone }: { it: OpenItem; onOpen: () => void; onDone: () => void }) {
  return (
    <li>
      <button className="item-main" onClick={onOpen}>
        <span className={`sev ${it.severity}`}>{sevWord(it.severity)}</span>
        <span className="it">{it.title}</span>
        <span className="isrc">{it.due ? `Due ${fmtDate(it.due)} · ` : ''}{it.kind.replace(/_/g, ' ')}</span>
      </button>
      <button className="done" onClick={onDone} aria-label={`Mark done: ${it.title}`}>
        Done
      </button>
    </li>
  );
}

function BlockView({ b, ...p }: { b: Block } & ChatProps) {
  switch (b.kind) {
    case 'error':
      return <p className="err">{b.text}</p>;
    case 'chips':
      return (
        <div className="chips">
          {b.options.map((o) => (
            <button key={o} onClick={() => p.send(o)}>
              {o.length > 48 ? 'Log the correction call' : o}
            </button>
          ))}
        </div>
      );
    case 'answer': {
      const a = b.answer;
      return (
        <div className={a.scope ? 'answer scope' : 'answer'}>
          <AnswerText text={a.text} />
          <Sources srcs={a.sources} />
          <div className="row tight">
            {!a.scope && (
              <button className="link" onClick={() => p.openWhy(a.id)}>
                Why? See sources and conflicts
              </button>
            )}
          </div>
        </div>
      );
    }
    case 'home': {
      const h = p.home;
      if (!h) return <p className="muted">Loading.</p>;
      const markDone = async (id: number) => {
        await api.itemDone(id);
        await p.refresh();
      };
      return (
        <div className="homeblock">
          <h3>Needs you</h3>
          <ol className="items">
            {h.needs_you.map((it) => (
              <ItemRow key={it.id} it={it} onOpen={() => p.bot(undefined, [{ kind: 'item', id: it.id }])} onDone={() => markDone(it.id)} />
            ))}
            {h.needs_you.length === 0 && <li className="none">Nothing urgent.</li>}
          </ol>
          {h.waiting_on_others.length > 0 && (
            <>
              <h3>Waiting on others</h3>
              <ul className="plain">
                {h.waiting_on_others.map((w) => (
                  <li key={w.id}>
                    <strong>{w.who}</strong>: {w.what}, by {fmtDate(w.due)}
                    {w.ref ? `, ref ${w.ref}` : ''} {w.overdue && <span className="sev high">Overdue</span>}
                  </li>
                ))}
              </ul>
            </>
          )}
          <h3>Coming up</h3>
          <ul className="plain">
            {h.coming_up.map((c) => (
              <li key={c.title}>
                <strong>{c.title}</strong> <span className="muted">({c.days} days · {c.explain})</span>
              </li>
            ))}
          </ul>
        </div>
      );
    }
    case 'item':
      return <ItemCard id={b.id} {...p} />;
    case 'draft': {
      if (b.person && p.home?.person && b.person !== p.home.person.id)
        return <OtherDraft id={b.id} person={b.person} first={b.action} refresh={p.refresh} />;
      const a = p.actions.find((x) => x.id === b.id);
      return a ? <DraftCard a={a} refresh={p.refresh} /> : <p className="muted">Loading draft.</p>;
    }
    case 'call':
      return <CallCard call={b.call} {...p} />;
    case 'update':
      return <UpdateCard proposal={b.proposal} {...p} />;
    case 'changes':
      return <Changes changes={b.changes} />;
  }
}

// A draft in another person's record (made from chat while someone else was open): it loads and acts there.
function OtherDraft({ id, person, first, refresh }: { id: number; person: string; first?: Action; refresh: () => Promise<void> }) {
  const [a, setA] = useState<Action | undefined>(first);
  const load = useCallback(async () => {
    const all = await asPerson(person, () => api.actions()).catch(() => null);
    const found = all?.find((x) => x.id === id);
    if (found) setA({ ...found, person: first?.person });
  }, [id, person, first]);
  useEffect(() => {
    load();
  }, [load]);
  if (!a) return <p className="muted">Loading draft.</p>;
  return (
    <DraftCard
      a={a}
      person={person}
      refresh={async () => {
        await load();
        await refresh();
      }}
    />
  );
}

function ItemCard({ id, draft, refresh, send }: { id: number } & ChatProps) {
  const [it, setIt] = useState<ItemDetail | null>(null);
  useEffect(() => {
    api.item(id).then(setIt).catch(() => setIt(null));
  }, [id]);
  if (!it) return <p className="muted">Loading.</p>;
  const inputs = it.rule_inputs as Record<string, unknown>;
  return (
    <div className="card">
      <span className={`sev ${it.severity}`}>{sevWord(it.severity)}</span>
      <p className="strong">{it.title}</p>
      {typeof inputs.explain === 'string' && <p className="muted small">{inputs.explain}</p>}
      {it.evidence.length > 0 && (
        <ul className="srcs">
          {it.evidence.map((e, i) => (
            <li key={i}>
              <span className="n">{i + 1}</span>
              {e.statement ? `${e.statement} · ` : ''}
              {e.source}
              {e.date ? ` · ${e.date}` : ''}
            </li>
          ))}
        </ul>
      )}
      <div className="row">
        {it.can_draft && (
          <button className="primary" onClick={() => draft('refax_request', it.id)}>
            Draft next step
          </button>
        )}
        <button className="ghost" onClick={() => send(`Tell me more: ${it.title}`)}>
          Ask about this
        </button>
        {it.status === 'open' && (
          <button
            className="ghost"
            onClick={async () => {
              await api.itemDone(it.id);
              await refresh();
              setIt({ ...it, status: 'done' });
            }}
          >
            Mark done
          </button>
        )}
        {it.status !== 'open' && <span className="ok small">Closed</span>}
      </div>
    </div>
  );
}

function UpdateCard({ proposal, refresh, bot, draft }: { proposal: Proposal } & ChatProps) {
  const [state, setState] = useState<'ready' | 'saving' | 'done' | 'discarded'>(proposal.status === 'pending' ? 'ready' : 'done');
  const save = async () => {
    setState('saving');
    try {
      const res = await asPerson(proposal.person?.id, () => api.confirmUpdate(proposal.id));
      setState('done');
      if (proposal.new_person && res.person) setOpenPerson(res.person.id);
      await refresh();
      const changes = [...res.changes, ...res.errors.map((e) => ({ kind: 'note', text: e.error }))];
      bot(
        proposal.new_person && res.person ? `${res.person.name} now has a record of their own, and is the person open.` : undefined,
        [{ kind: 'changes', changes }],
      );
      if (proposal.reminder) await draft('patient_reminder', undefined, proposal.reminder);
    } catch (e) {
      setState('ready');
      bot(undefined, [{ kind: 'error', text: e instanceof ApiError ? e.message : 'Saving failed.' }]);
    }
  };
  return (
    <div className="card">
      <ul className="changes">
        {proposal.changes.map((c, i) => (
          <li key={i}>
            <span className={`tag ${c.op.startsWith('add') ? 'added' : 'updated'}`}>{c.op.replace(/_/g, ' ')}</span> {c.statement}
            {c.replaces.length > 0 && <span className="muted small block">{c.replaces.join(' · ')}</span>}
          </li>
        ))}
      </ul>
      <div className="row">
        {state === 'ready' && (
          <>
            <button className="primary" onClick={save}>
              Looks right, save
            </button>
            <button
              className="ghost"
              onClick={async () => {
                await api.discardUpdate(proposal.id).catch(() => undefined);
                setState('discarded');
              }}
            >
              Don't save
            </button>
          </>
        )}
        {state === 'saving' && <span className="shimmer">Saving</span>}
        {state === 'done' && <span className="ok">Saved. Memory is updating; see the People tab.</span>}
        {state === 'discarded' && <span className="muted">Not saved.</span>}
      </div>
    </div>
  );
}

function Changes({ changes }: { changes: Change[] }) {
  return (
    <div className="card">
      <p className="ok">Saved. Here's what changed:</p>
      <ul className="changes">
        {changes.map((c, i) => (
          <li key={i}>
            <span className={`tag ${c.kind}`}>{c.kind}</span> {c.text}
          </li>
        ))}
      </ul>
    </div>
  );
}

function CallCard({ call, refresh, bot }: { call: Call } & ChatProps) {
  const [state, setState] = useState<'ready' | 'saving' | 'learning' | 'done'>(call.status === 'pending' ? 'ready' : 'done');
  const confirm = async () => {
    setState('saving');
    try {
      const res = await asPerson(call.person?.id, () => api.confirmCall(call.id));
      setState('learning');
      await api.improve();
      await refresh();
      setState('done');
      bot(undefined, [
        { kind: 'changes', changes: res.changes },
        { kind: 'chips', options: ["What's the appeal fax number?", "What's unresolved for Mom?"] },
      ]);
    } catch (e) {
      setState('ready');
      bot(undefined, [{ kind: 'error', text: e instanceof ApiError ? e.message : 'Saving failed.' }]);
    }
  };
  return (
    <div className="card">
      <p className="muted small">{call.contact} · today</p>
      <p>"{call.text}"</p>
      {call.updates?.length > 0 && (
        <ul className="changes">
          {call.updates.map((c, i) => (
            <li key={i}>
              <span className="tag updated">{c.op.replace(/_/g, ' ')}</span> {c.statement}
              {c.replaces.length > 0 && <span className="muted small block">{c.replaces.join(' · ')}</span>}
            </li>
          ))}
        </ul>
      )}
      {call.card.length > 0 && (
        <table className="ct">
          <caption className="sr">Facts from this call</caption>
          <thead>
            <tr>
              <th scope="col">What</th>
              <th scope="col">Now</th>
              <th scope="col">Replaces</th>
            </tr>
          </thead>
          <tbody>
            {call.card.map((f, i) => (
              <tr key={i}>
                <td>{f.predicate === 'fax_number' ? 'Summit Blue appeals fax' : 'Prior auth faxed to'}</td>
                <td className="strong">{f.pretty}</td>
                <td>
                  {f.replaces.length
                    ? f.replaces.map((r) => (
                        <span key={r.fact_id} className="block">
                          <span className="old">{r.value}</span> <span className="muted small">from {r.source}, {r.date}</span>
                        </span>
                      ))
                    : <span className="muted">New</span>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <div className="row">
        {state === 'ready' && (
          <button className="primary" onClick={confirm}>
            {call.card.length ? 'Looks right, save' : 'Save call'}
          </button>
        )}
        {state === 'saving' && <span className="shimmer">Saving</span>}
        {state === 'learning' && <span className="shimmer">Updating memory</span>}
        {state === 'done' && <span className="ok">Saved to the record.</span>}
      </div>
    </div>
  );
}

function DraftCard({ a, refresh, person }: { a: Action; refresh: () => Promise<void>; person?: string }) {
  const [checked, setChecked] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const [err, setErr] = useState('');
  const [busy, setBusy] = useState(false);
  const approve = async () => {
    setBusy(true);
    setErr('');
    try {
      await asPerson(person, () => api.approve(a.id, checked));
      await refresh();
    } catch (e) {
      setErr(e instanceof ApiError ? e.message : 'Approve failed.');
    } finally {
      setBusy(false);
      setConfirm(false);
    }
  };
  const reject = async () => {
    await asPerson(person, () => api.reject(a.id, 'Declined'));
    await refresh();
  };
  const label =
    a.status === 'pending'
      ? 'Needs approval'
      : a.status === 'approved'
        ? a.kind === 'patient_reminder'
          ? a.delivery?.status === 'stopped'
            ? 'Stopped'
            : a.delivery?.status === 'scheduled'
            ? a.schedule
              ? `Daily, next ${a.delivery.send_at_local ?? ''}`
              : `Scheduled, ${a.delivery.send_at_local ?? a.send_at_local}`
            : a.delivery?.status === 'preview'
              ? 'Preview'
              : 'Sent'
          : 'Approved'
        : 'Not sent';
  return (
    <article className={`card draft ${a.status}`} aria-label={a.title}>
      <div className="dhead">
        <strong>{a.title}</strong>
        <span className={`state ${a.status}`}>{label}</span>
      </div>
      <p className="muted small">
        To {a.recipient}
        {a.person?.name && person ? ` · ${a.person.name}'s record` : ''}
      </p>
      <blockquote>{a.body}</blockquote>
      {a.kind === 'patient_reminder' && a.schedule_text && (
        <p className="small">
          <strong>{a.schedule?.cancel ? 'Stops the daily WhatsApp reminder' : `Sends on WhatsApp ${a.schedule_text.toLowerCase()}`}</strong>
        </p>
      )}
      {a.kind === 'patient_reminder' && !a.schedule && a.send_at && (
        <p className="small">
          <strong>Sends on WhatsApp {a.send_at_local}</strong>
        </p>
      )}
      {a.numbers_view.length > 0 && (
        <ul className="nums">
          {a.numbers_view.map((n) => (
            <li key={n.value} className={n.in_conflict ? 'conf' : ''}>
              <span className="num-s">{n.pretty}</span>
              <span className="muted small">{n.source ?? 'Contact list'}</span>
              {n.in_conflict && a.status === 'pending' && <span className="flag">In a conflict</span>}
            </li>
          ))}
        </ul>
      )}
      {a.status === 'pending' && (
        <>
          {a.needs_check && (
            <label className="check">
              <input type="checkbox" checked={checked} onChange={(e) => setChecked(e.target.checked)} />
              <span>I checked these numbers</span>
            </label>
          )}
          {err && <p className="err">{err}</p>}
          {confirm ? (
            <div className="row" role="alertdialog" aria-label="Confirm approval">
              <span>
                {a.kind === 'patient_reminder' && a.schedule
                  ? a.schedule.cancel
                    ? 'Stop the daily reminder?'
                    : `Send it ${a.schedule_text.toLowerCase()}?`
                  : a.kind === 'patient_reminder'
                  ? a.send_at
                    ? `Schedule it for ${a.send_at_local}?`
                    : `Send it to ${a.recipient.replace(' (WhatsApp)', '')} now?`
                  : 'Approve and prepare the fax?'}
              </span>
              <button className="primary" onClick={approve} disabled={busy}>
                Yes, approve
              </button>
              <button className="ghost" onClick={() => setConfirm(false)}>
                Cancel
              </button>
            </div>
          ) : (
            <div className="row">
              <button className="primary" onClick={() => setConfirm(true)}>
                Approve
              </button>
              <button className="ghost" onClick={reject}>
                Decline
              </button>
            </div>
          )}
        </>
      )}
      {a.status === 'approved' && a.files.length > 0 && (
        <p className="small">
          <span className="ok">Ready.</span>{' '}
          {a.files.map((f) => (
            <a key={f} className="filelink" href={`/api/files/${f}`}>
              {f.endsWith('.pdf') ? 'Fax letter (PDF)' : 'Calendar follow-up (.ics)'}
            </a>
          ))}
        </p>
      )}
      {a.status === 'approved' && a.delivery?.channel === 'whatsapp' && (
        <p className="small ok">
          {a.delivery.status === 'sent'
            ? `Sent to ${a.recipient.replace(' (WhatsApp)', '')} on WhatsApp.`
            : `WhatsApp is not connected here, so this is the exact preview ${a.recipient.replace(' (WhatsApp)', '')} would get.`}
        </p>
      )}
      {a.status === 'rejected' && a.reject_reason && <p className="muted small">{a.reject_reason}</p>}
    </article>
  );
}

// ---------------------------------------------------------------- why sheet

// The memory passages come back as an LLM summary plus a trailing "Evidence: chunk N of document ..."
// list; the list is for debugging, not for Maya.
const cleanExcerpt = (t?: string) => (t || '').replace(/\n*\s*Evidence:[\s\S]*$/, '').trim();
const prettyDataset = (d: string) => d.replace(/^careloop_/, '').replace(/^\w/, (c) => c.toUpperCase());
const KIND_LABEL: Record<Source['kind'], string> = { memory: 'From memory', rule: 'Worked out', fact: 'Saved fact' };

function KindIcon({ kind }: { kind: Source['kind'] }) {
  const d =
    kind === 'memory'
      ? 'M12 3a7 7 0 0 0-7 7c0 2.4 1.2 4.1 2.6 5.4.6.6.9 1.3.9 2.1V19a2 2 0 0 0 2 2h3a2 2 0 0 0 2-2v-1.5c0-.8.3-1.5.9-2.1C17.8 14.1 19 12.4 19 10a7 7 0 0 0-7-7Zm-1.5 15h3v1h-3v-1Z'
      : kind === 'rule'
        ? 'M7 2h10a2 2 0 0 1 2 2v16a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2Zm1 3v3h8V5H8Zm0 6v2h2v-2H8Zm3 0v2h2v-2h-2Zm3 0v2h2v-2h-2Zm-6 4v2h2v-2H8Zm3 0v2h2v-2h-2Zm3 0v2h2v-2h-2Z'
        : 'M6 2h9l5 5v13a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2Zm8 1.5V8h4.5L14 3.5ZM8 12v2h8v-2H8Zm0 4v2h6v-2H8Z';
  return (
    <svg className={`wk wk-${kind}`} viewBox="0 0 24 24" width="14" height="14" aria-hidden="true">
      <path d={d} />
    </svg>
  );
}

function WhySheet({ id, onClose }: { id: number; onClose: () => void }) {
  const [w, setW] = useState<Why | null>(null);
  const [graph, setGraph] = useState(false);
  const [open, setOpen] = useState<Record<string, boolean>>({});
  const [tab, setTab] = useState<'sources' | 'reasoning' | 'memory'>('sources');
  const closeRef = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    api.why(id).then(setW).catch(() => setW(null));
    closeRef.current?.focus();
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && onClose();
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [id, onClose]);
  const toggle = (k: string) => setOpen((o) => ({ ...o, [k]: !o[k] }));

  const passages = w ? w.recall.reduce((n, r) => n + r.results, 0) : 0;
  const datasets = w ? [...new Set(w.recall.flatMap((r) => r.datasets))].map(prettyDataset) : [];

  const conflicts =
    w &&
    w.conflicts.map((c, i) => (
      <section key={i} className="wconf" aria-label="Sources disagree">
        <p className="wconf-h">
          <svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true">
            <path d="M12 2 1 21h22L12 2Zm1 15h-2v-2h2v2Zm0-4h-2V9h2v4Z" />
          </svg>
          Two sources disagree on the {c.predicate}
        </p>
        <p className="wconf-s">
          {c.subject}. CareLoop shows both and won't pick one. Confirm before anything is sent.
        </p>
        <div className="wconf-vals">
          {c.values.map((x) => (
            <div key={x.value} className="wconf-v">
              <span className="wconf-num">{x.value}</span>
              <span className="wconf-src">{x.source}</span>
              <span className="wconf-date">{x.date}</span>
            </div>
          ))}
        </div>
      </section>
    ));

  const sourceBody = (src: Source) => {
    const ex = cleanExcerpt(src.excerpt);
    const k = 's' + src.n;
    if (src.kind === 'memory' && ex)
      return (
        <>
          <p className={`wsrc-x${open[k] ? '' : ' clamp'}`}>{ex}</p>
          {ex.length > 160 && (
            <button className="wmore" onClick={() => toggle(k)} aria-expanded={!!open[k]}>
              {open[k] ? 'Show less' : 'Show the full passage'}
            </button>
          )}
        </>
      );
    return src.detail ? <p className="wsrc-d">{src.detail.replace(/^Rules engine:\s*/, '')}</p> : null;
  };

  const sourceCard = (src: Source) => (
    <li key={src.n} className="wsrc">
      <span className="wsrc-n" aria-label={`Source ${src.n}`}>
        {src.n}
      </span>
      <div className="wsrc-main">
        <p className="wsrc-t">{src.label}</p>
        <p className="wsrc-m">
          <span className={`wtag wtag-${src.kind}`}>
            <KindIcon kind={src.kind} />
            {KIND_LABEL[src.kind]}
            {src.dataset && ` · ${prettyDataset(src.dataset)}`}
          </span>
          {src.date && <span>{src.date}</span>}
        </p>
        {sourceBody(src)}
      </div>
    </li>
  );

  const rules =
    w &&
    w.rule_inputs.length > 0 && (
      <ul className="wrules">
        {w.rule_inputs.map((r) => (
          <li key={r.title}>
            <span className="wrules-t">{r.title}</span>
            {typeof r.inputs.explain === 'string' && <span className="wrules-x">{r.inputs.explain as string}</span>}
          </li>
        ))}
      </ul>
    );

  const history =
    w &&
    w.history.length > 0 && (
      <ul className="whist">
        {w.history.map((h, i) => (
          <li key={i}>
            <span className="old">{h.statement}</span>
            <span className="whist-m">Retired · {h.source}, {h.date}</span>
          </li>
        ))}
      </ul>
    );

  const memory = w && (
    <div className="wmem">
      {passages === 0 ? (
        <p>Nothing came back from memory for this question{datasets.length > 0 && <> (searched {datasets.join(', ')})</>}.</p>
      ) : (
        <p>
          Answered by <strong>{w.engine}</strong> using{' '}
          <strong>
            {passages} recalled passage{passages === 1 ? '' : 's'}
          </strong>
          {datasets.length > 0 && <> from {datasets.join(', ')}</>}.
        </p>
      )}
      {graph ? (
        <iframe className="graph" title="Memory graph" src={w.graph_url} sandbox="allow-scripts" />
      ) : (
        <button className="ghost wgraph" onClick={() => setGraph(true)}>
          Show the memory graph
        </button>
      )}
    </div>
  );

  const body = w && (
    <>
      {conflicts}
      <div className="wtabs" role="tablist">
        {(
          [
            ['sources', 'Sources', w.sources.length],
            ['reasoning', 'Reasoning', w.rule_inputs.length + w.history.length],
            ['memory', 'Memory', passages],
          ] as const
        ).map(([k, label, n]) => (
          <button key={k} role="tab" aria-selected={tab === k} onClick={() => setTab(k)}>
            {label} <span className="wcount">{n}</span>
          </button>
        ))}
      </div>
      <div role="tabpanel" className="wpanel">
        {tab === 'sources' &&
          (w.sources.length ? (
            <ol className="wsrcs">{w.sources.map(sourceCard)}</ol>
          ) : (
            <p className="muted">No sources. Memory had nothing on this question, so CareLoop didn't answer it.</p>
          ))}
        {tab === 'reasoning' && (
          <>
            {rules || <p className="muted">No dates were calculated for this answer.</p>}
            {history && (
              <>
                <h3 className="wsec-h">Replaced information</h3>
                {history}
              </>
            )}
          </>
        )}
        {tab === 'memory' && memory}
      </div>
    </>
  );
  return (
    <div className="scrim" onClick={onClose}>
      <aside className="sheet why" role="dialog" aria-modal="true" aria-labelledby="why-title" onClick={(e) => e.stopPropagation()}>
        <header className="whead">
          <div>
            <p className="weye">Why this answer</p>
            <h2 id="why-title" className="wq">{w ? w.question : 'Loading…'}</h2>
          </div>
          <button ref={closeRef} className="icon wclose" aria-label="Close" onClick={onClose}>
            <svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true">
              <path d="M6.4 5 5 6.4 10.6 12 5 17.6 6.4 19l5.6-5.6 5.6 5.6 1.4-1.4-5.6-5.6L19 6.4 17.6 5 12 10.6 6.4 5Z" />
            </svg>
          </button>
        </header>
        <div className="wbody">{body}</div>
      </aside>
    </div>
  );
}

// ---------------------------------------------------------------- tabs

function Approvals({ actions, refresh, send }: { actions: Action[]; refresh: () => Promise<void>; send: (t: string) => void }) {
  const pending = actions.filter((a) => a.status === 'pending');
  const past = actions.filter((a) => a.status !== 'pending');
  useEffect(() => {
    refresh();
  }, [refresh]);
  return (
    <section className="page">
      <h1>Approvals</h1>
      <p className="sub">Nothing goes out until you approve it.</p>
      {pending.length === 0 && (
        <div className="emptycard">
          <p>Nothing waiting.</p>
          <div className="chips center">
            <button onClick={() => send('Draft the re-fax request')}>Draft the re-fax request</button>
            <button onClick={() => send('Remind Mom')}>Send a reminder</button>
          </div>
        </div>
      )}
      {pending.map((a) => (
        <DraftCard key={a.id} a={a} refresh={refresh} />
      ))}
      {past.length > 0 && (
        <>
          <h2>Done</h2>
          {past.map((a) => (
            <DraftCard key={a.id} a={a} refresh={refresh} />
          ))}
        </>
      )}
    </section>
  );
}

// Reminders: Maya's follow-ups and the WhatsApp messages queued for Ruth, on one timeline.
type Agenda = {
  key: string;
  at: Date;
  allDay: boolean;
  title: string;
  done: boolean;
  r?: Reminder;
  m?: Scheduled;
};

const DAY = 86400000;
// Everything on this page reads in Ruth's timezone (the server's CARELOOP_TZ), whatever the viewer's
// browser is set to: reminder dues are already local wall-clock strings, so UTC instants are converted
// to the same wall clock before they're compared or shown.
const CARE_TZ = 'America/Los_Angeles';
const wall = (d: Date) => new Date(d.toLocaleString('sv-SE', { timeZone: CARE_TZ }).replace(' ', 'T'));
const nowWall = () => wall(new Date());
const startOfDay = (d: Date) => new Date(d.getFullYear(), d.getMonth(), d.getDate());
const dayLabel = (d: Date) => {
  const diff = Math.round((startOfDay(d).getTime() - startOfDay(nowWall()).getTime()) / DAY);
  if (diff === 0) return 'Today';
  if (diff === 1) return 'Tomorrow';
  if (diff === -1) return 'Yesterday';
  return d.toLocaleDateString('en-US', { weekday: 'long' });
};
const dateLabel = (d: Date) => d.toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
const timeLabel = (a: Agenda) =>
  a.allDay ? 'Any time' : a.at.toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' });
const msgStatus: Record<Scheduled['status'], string> = {
  scheduled: 'Scheduled',
  sending: 'Sending',
  sent: 'Sent',
  sent_template: 'Sent',
  preview: 'Preview',
  failed: 'Failed',
  cancelled: 'Cancelled',
};

function WaIcon() {
  return (
    <svg viewBox="0 0 24 24" width="14" height="14" aria-hidden="true" className="wa">
      <path d="M12 2a10 10 0 0 0-8.6 15.1L2 22l5-1.3A10 10 0 1 0 12 2Zm0 18.2a8.2 8.2 0 0 1-4.2-1.2l-.3-.2-3 .8.8-2.9-.2-.3A8.2 8.2 0 1 1 12 20.2Zm4.5-6.1c-.2-.1-1.5-.7-1.7-.8-.2-.1-.4-.1-.6.1l-.8 1c-.1.2-.3.2-.5.1a6.7 6.7 0 0 1-3.3-2.9c-.2-.4.2-.4.7-1.3.1-.2 0-.3 0-.4l-.8-1.8c-.2-.5-.4-.4-.6-.4h-.5a1 1 0 0 0-.7.3 3 3 0 0 0-.9 2.2 5.2 5.2 0 0 0 1.1 2.7 11.8 11.8 0 0 0 4.5 4c1.7.7 2.3.8 3.2.6.5-.1 1.5-.6 1.7-1.2.2-.6.2-1.1.2-1.2l-.5-.3Z" />
    </svg>
  );
}

function Reminders({ send, names }: { send: (t: string) => void; names: Names }) {
  const pn = names.first === 'them' ? 'them' : names.first; // the person cared for
  const ask = pn === 'them' ? 'Mom' : pn; // a word the chat router reads as them
  const [rs, setRs] = useState<Reminder[]>([]);
  const [msgs, setMsgs] = useState<{ configured: boolean; thread: Message[] } | null>(null);
  const [sched, setSched] = useState<Scheduled[]>([]);
  const [showDone, setShowDone] = useState(false);
  const [daily, setDaily] = useState<Schedule[]>([]);
  const load = useCallback(() => {
    api.schedules().then(setDaily).catch(() => setDaily([]));
    api.reminders().then(setRs).catch(() => setRs([]));
    api.scheduled().then(setSched).catch(() => setSched([]));
    api.messages().then(setMsgs).catch(() => setMsgs(null));
  }, []);
  useEffect(() => {
    load();
    const t = setInterval(load, 10000); // scheduled messages flip to Sent on their own
    return () => clearInterval(t);
  }, [load]);
  const cancel = async (id: number) => {
    await api.cancelScheduled(id).catch(() => undefined);
    load();
  };
  const sendNow = async (id: number) => {
    await api.sendScheduledNow(id).catch(() => undefined);
    load();
  };
  const toggle = async (r: Reminder) => {
    await api.setReminder(r.id, !r.done);
    load();
  };

  const items: Agenda[] = [
    ...rs.map((r) => {
      const allDay = r.due.length <= 10;
      return { key: 'r' + r.id, at: new Date(allDay ? r.due + 'T23:59' : r.due), allDay, title: r.text, done: !!r.done, r };
    }),
    ...sched.map((m) => ({
      key: 'm' + m.id,
      at: wall(new Date(m.send_at)),
      allDay: false,
      title: m.body,
      done: m.status !== 'scheduled' && m.status !== 'failed',
      m,
    })),
  ].sort((a, b) => a.at.getTime() - b.at.getTime());
  const upcoming = items.filter((i) => !i.done);
  const done = items.filter((i) => i.done);
  const tasksOpen = rs.filter((r) => !r.done).length;
  const queued = sched.filter((m) => m.status === 'scheduled').length;

  const summary =
    upcoming.length === 0
      ? "You're all caught up."
      : [
          tasksOpen > 0 && `${tasksOpen} follow-up${tasksOpen === 1 ? '' : 's'} for you`,
          queued > 0 && `${queued} message${queued === 1 ? '' : 's'} queued for ${pn}`,
        ]
          .filter(Boolean)
          .join(' · ');

  const quick = (
    <div className="rq">
      <span className="rq-label">Remind {pn} on WhatsApp</span>
      <div className="rq-btns">
        <button onClick={() => send(`Remind ${ask} at 7pm to take the evening pills`)}>Tonight at 7 PM</button>
        <button onClick={() => send(`Remind ${ask} every day at 9am and 9pm to take the pills`)}>Every day at 9 AM and 9 PM</button>
        <button onClick={() => send(`Remind ${ask} in 2 minutes to take the evening pills`)}>In 2 minutes</button>
        <button onClick={() => send(`Remind ${ask}`)}>Send a nudge now</button>
      </div>
    </div>
  );

  const who = (i: Agenda) =>
    i.m ? (
      <span className={`rtag to-ruth st-${i.m.status}`}>
        <WaIcon /> To {pn}{i.m.schedule_id ? ' · daily' : ''}{i.m.status !== 'scheduled' && ` · ${msgStatus[i.m.status]}`}
      </span>
    ) : (
      <span className="rtag for-you">For {i.r?.who || 'you'}</span>
    );

  const rowActions = (i: Agenda) =>
    i.m ? (
      i.m.status === 'scheduled' && (
        <span className="ract">
          <button className="link" onClick={() => sendNow(i.m!.id)}>Send now</button>
          <button className="link quiet" onClick={() => cancel(i.m!.id)}>Cancel</button>
        </span>
      )
    ) : (
      i.r?.file && (
        <span className="ract">
          <a className="link" href={`/api/files/${i.r.file}`}>Add to calendar</a>
        </span>
      )
    );

  const check = (i: Agenda) =>
    i.r ? (
      <input
        type="checkbox"
        className="rchk"
        checked={i.done}
        onChange={() => toggle(i.r!)}
        aria-label={i.done ? `Mark "${i.title}" not done` : `Mark "${i.title}" done`}
      />
    ) : (
      <span className="rdot" aria-hidden="true">
        <WaIcon />
      </span>
    );

  const empty = (
    <div className="rempty">
      <p className="rempty-t">Nothing coming up</p>
      <p className="rempty-s">When you approve a refill or appeal, CareLoop adds the follow-up here. You can also schedule a WhatsApp reminder for {pn}.</p>
    </div>
  );

  const thread = (
    <div className="rphone" aria-label={`WhatsApp with ${pn}`}>
      <div className="rphone-bar">
        <span className="ravatar" aria-hidden="true">{pn[0]?.toUpperCase()}</span>
        <span>
          <strong>{pn}</strong>
          <span className="rphone-sub">{msgs?.configured ? 'WhatsApp' : 'WhatsApp preview · not connected'}</span>
        </span>
      </div>
      <div className="rphone-body">
        {(!msgs || msgs.thread.length === 0) && sched.filter((m) => m.status === 'scheduled').length === 0 && (
          <p className="rphone-empty">No messages yet.</p>
        )}
        {msgs?.thread.map((m) => (
          <div key={m.id} className={`bubble ${m.direction}`}>
            {m.body}
            <span className="meta">
              {new Date(m.created_at).toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit', timeZone: CARE_TZ })}
              {m.direction === 'out' && m.status === 'preview' && ' · preview'}
            </span>
          </div>
        ))}
        {sched
          .filter((m) => m.status === 'scheduled')
          .map((m) => (
            <div key={'s' + m.id} className="bubble out pending">
              {m.body}
              <span className="meta">Scheduled · {m.send_at_local}</span>
            </div>
          ))}
      </div>
    </div>
  );

  const row = (i: Agenda) => (
    <li key={i.key} className={`rrow${i.done ? ' is-done' : ''}${i.m ? ' is-msg' : ''}`}>
      <time className="rwhen">
        <span>{dayLabel(i.at)}</span>
        <span className="rwhen-t">{i.allDay ? dateLabel(i.at) : timeLabel(i)}</span>
      </time>
      <div className="rmain">
        <p className={`rtitle${i.m ? ' quote' : ''}`}>{i.title}</p>
        <div className="rmeta">
          {who(i)}
          {i.m?.status === 'failed' && i.m.error && <span className="rerr">{i.m.error.slice(0, 80)}</span>}
        </div>
      </div>
      {i.r ? check(i) : rowActions(i)}
    </li>
  );

  const lastIn = [...(msgs?.thread || [])].reverse().find((m) => m.direction === 'in');
  return (
    <section className="page rp">
      <header className="rhead">
        <h1>Reminders</h1>
        <p className="rsum">{summary}</p>
      </header>
      {daily.length > 0 && (
        <section className="rsec">
          <h2 className="rsec-h">Every day</h2>
          <ul className="rdaily">
            {daily.map((s) => (
              <DailyRow key={s.id} s={s} reload={load} />
            ))}
          </ul>
        </section>
      )}
      {upcoming.length === 0 ? empty : <ul className="rlist">{upcoming.map(row)}</ul>}
      {done.length > 0 && (
        <div className="rdone">
          <button className="link quiet" aria-expanded={showDone} onClick={() => setShowDone(!showDone)}>
            {showDone ? 'Hide' : 'Show'} {done.length} completed
          </button>
          {showDone && <ul className="rlist">{done.map(row)}</ul>}
        </div>
      )}
      <section className="rsec">
        <h2 className="rsec-h">{pn}</h2>
        <details className="rruth">
          <summary>
            <span className="ravatar" aria-hidden="true">{pn[0]?.toUpperCase()}</span>
            <span className="rruth-m">
              <strong>{lastIn ? `“${lastIn.body}”` : 'No replies yet'}</strong>
              <span className="rmeta">
                {msgs?.thread.length || 0} messages{queued > 0 && ` · ${queued} queued`} · open the chat
              </span>
            </span>
          </summary>
          {thread}
        </details>
      </section>
      {quick}
    </section>
  );
}

// A daily WhatsApp reminder: its times (editable here, no draft needed: this edit is the approval) and Stop.
function DailyRow({ s, reload }: { s: Schedule; reload: () => void }) {
  const [edit, setEdit] = useState(false);
  const [times, setTimes] = useState<string[]>(s.times);
  const [err, setErr] = useState('');
  const save = async () => {
    setErr('');
    try {
      await api.setScheduleTimes(s.id, times.filter(Boolean));
      setEdit(false);
      reload();
    } catch (e) {
      setErr(e instanceof ApiError ? e.message : 'Saving failed.');
    }
  };
  return (
    <li className="rdaily-row">
      <div className="rmain">
        <p className="rtitle quote">{s.body}</p>
        <div className="rmeta">
          <span className="rtag to-ruth">
            <WaIcon /> Every day at {s.times_local}
          </span>
          {s.next_local && <span className="muted small">Next: {s.next_local}</span>}
        </div>
        {edit && (
          <div className="rdaily-edit">
            {times.map((t, i) => (
              <span key={i} className="rtime">
                <input
                  type="time"
                  value={t}
                  aria-label={`Time ${i + 1}`}
                  onChange={(e) => setTimes(times.map((x, j) => (j === i ? e.target.value : x)))}
                />
                {times.length > 1 && (
                  <button className="link quiet" aria-label="Remove this time" onClick={() => setTimes(times.filter((_, j) => j !== i))}>
                    ×
                  </button>
                )}
              </span>
            ))}
            <button className="link" onClick={() => setTimes([...times, '12:00'])}>
              + Add a time
            </button>
            <span className="row tight">
              <button className="primary" onClick={save}>
                Save times
              </button>
              <button className="ghost" onClick={() => { setTimes(s.times); setEdit(false); }}>
                Cancel
              </button>
            </span>
            {err && <p className="err">{err}</p>}
          </div>
        )}
      </div>
      {!edit && (
        <span className="ract">
          <button className="link" onClick={() => setEdit(true)}>
            Change times
          </button>
          <button
            className="link quiet"
            onClick={async () => {
              if (!window.confirm('Stop this daily reminder?')) return;
              await api.stopSchedule(s.id).catch(() => undefined);
              reload();
            }}
          >
            Stop
          </button>
        </span>
      )}
    </li>
  );
}

// ---------------------------------------------------------------- onboarding and Ruth

function Onboarding({ home, onDone }: { home: Home | null; onDone: (own: boolean) => void }) {
  const own = home?.circle.kind === 'own';
  const [step, setStep] = useState(0);
  const [name, setName] = useState(own ? home?.circle.patient ?? '' : '');
  const [called, setCalled] = useState(own ? home?.circle.preferred_name ?? '' : '');
  const [me, setMe] = useState(own ? home?.circle.owner ?? '' : '');
  const [rel, setRel] = useState('Daughter');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  const first = name.split(' ')[0] || 'them';
  const finish = async () => {
    setBusy(true);
    setErr('');
    try {
      if (!own) await api.reset('blank');
      await api.change(
        [{ op: 'set_person', patient: name.trim(), preferred_name: called.trim() || undefined, owner: me.trim() || undefined, owner_relation: rel.toLowerCase() }],
        'onboarding',
      );
      onDone(true);
    } catch (e) {
      setErr(e instanceof ApiError ? e.message : "Couldn't save. Is the server running?");
      setBusy(false);
    }
  };
  return (
    <main className="onb" id="main">
      <div className="glow" aria-hidden="true" />
      <div className="onb-card">
        {step > 0 ? (
          <button className="back" onClick={() => setStep(step - 1)}>
            Back
          </button>
        ) : (
          <span className="back-sp" />
        )}
        <p className="muted small">Step {step + 1} of 3</p>
        {step === 0 && (
          <>
            <h1>Your parent's medicine paperwork, in one conversation.</h1>
            <p className="sub">CareLoop remembers every call, letter and refill date, and tells you what needs you.</p>
            <button className="primary big" onClick={() => setStep(1)}>
              Start with my own information
            </button>
            {!own && (
              <p className="muted small">This clears the sample data and starts an empty record and memory.</p>
            )}
            <button className="ghost big" onClick={() => onDone(false)}>
              {own ? 'Skip for now' : 'Explore with sample data'}
            </button>
          </>
        )}
        {step === 1 && (
          <form onSubmit={(e) => { e.preventDefault(); setStep(2); }}>
            <label htmlFor="n">
              <h1>Who are you caring for?</h1>
            </label>
            <input id="n" className="field" value={name} placeholder="Their full name" onChange={(e) => setName(e.target.value)} required />
            <label htmlFor="c" className="muted small block onb-label">What the family calls them (optional)</label>
            <input id="c" className="field" value={called} placeholder="Mom" onChange={(e) => setCalled(e.target.value)} />
            <label htmlFor="me" className="muted small block onb-label">Your name</label>
            <input id="me" className="field" value={me} onChange={(e) => setMe(e.target.value)} required />
            <button className="primary big">Continue</button>
          </form>
        )}
        {step === 2 && (
          <form onSubmit={(e) => { e.preventDefault(); void finish(); }}>
            <fieldset>
              <legend>
                <h1>How are you related to {first}?</h1>
              </legend>
              <div className="opts">
                {['Daughter', 'Son', 'Partner', 'Grandchild', 'Friend or aide'].map((r) => (
                  <label key={r} className={rel === r ? 'opt on' : 'opt'}>
                    <input type="radio" name="rel" checked={rel === r} onChange={() => setRel(r)} /> {r}
                  </label>
                ))}
              </div>
            </fieldset>
            {err && <p className="qf-err">{err}</p>}
            <button className="primary big" disabled={busy}>
              {busy ? 'Setting up' : 'Next: medicines and contacts'}
            </button>
          </form>
        )}
      </div>
    </main>
  );
}

function Ruth({ home, onBack }: { home: Home | null; onBack: () => void }) {
  const [i, setI] = useState(0);
  const [calling, setCalling] = useState('');
  const runout = home?.coming_up.find((c) => c.kind === 'runout');
  const day = runout ? new Date(runout.date + 'T12:00:00').toLocaleDateString('en-US', { weekday: 'long' }) : '';
  const helpers = home?.members ?? [];
  const n = namesFrom(home);
  const carer = n.owner || 'Your family';
  const cards = [
    <>
      <p className="r-eyebrow">Hello{n.first !== 'them' ? ` ${n.first}` : ''}</p>
      <p className="r-big">{carer} is taking care of your pill refill.</p>
      <p className="r-mid">You don't need to do anything today.</p>
    </>,
    <>
      <p className="r-eyebrow">Good to know</p>
      <p className="r-big">{runout ? `Your pills last until ${day}.` : 'Your pills are on track.'}</p>
      <p className="r-mid">{carer} will tell you when the refill is ready.</p>
    </>,
    <>
      <p className="r-eyebrow">Your helpers</p>
      <div className="r-helpers">
        {helpers.map((m) => (
          <button key={m.id} className="r-call" onClick={() => setCalling(m.name)}>
            <span className="r-face" aria-hidden="true">
              {m.name[0]}
            </span>
            <span className="r-call-name">Call {m.name}</span>
            <span className="r-call-icon" aria-hidden="true">
              <svg viewBox="0 0 24 24" width="26" height="26">
                <path d="M6.6 10.8a15.1 15.1 0 0 0 6.6 6.6l2.2-2.2a1 1 0 0 1 1-.25 11.4 11.4 0 0 0 3.6.57 1 1 0 0 1 1 1V20a1 1 0 0 1-1 1A17 17 0 0 1 3 4a1 1 0 0 1 1-1h3.5a1 1 0 0 1 1 1c0 1.25.2 2.45.57 3.57a1 1 0 0 1-.25 1L6.6 10.8Z" />
              </svg>
            </span>
          </button>
        ))}
      </div>
      {calling && (
        <p className="r-mid" role="status">
          Calling {calling}...
        </p>
      )}
    </>,
  ];
  return (
    <div className="ruth">
      <header className="r-bar">
        <span className="word">CareLoop</span>
        <button className="ghost" onClick={onBack}>
          Back to {n.owner ? `${n.owner}'s` : 'your'} view
        </button>
      </header>
      <main id="main" className="r-main">
        <div className="r-card" aria-live="polite">
          {cards[i]}
        </div>
        <p className="r-dots" aria-label={`${i + 1} of ${cards.length}`}>
          {cards.map((_, k) => (
            <span key={k} className={k === i ? 'on' : ''} />
          ))}
        </p>
        <div className="r-nav">
          {i > 0 && (
            <button className="r-btn light" onClick={() => setI(i - 1)}>
              Back
            </button>
          )}
          {i < cards.length - 1 && (
            <button className="r-btn" onClick={() => setI(i + 1)}>
              Next
            </button>
          )}
        </div>
      </main>
    </div>
  );
}
