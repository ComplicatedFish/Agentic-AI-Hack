// Typed fetch calls for the CareLoop API (app/main.py).

export type Severity = 'urgent' | 'high' | 'normal';

export interface OpenItem {
  id: number;
  kind: string;
  dedupe_key: string;
  severity: Severity;
  title: string;
  due: string | null;
  rule_inputs: Record<string, unknown>;
  evidence: unknown[];
}

export interface ItemDetail extends Omit<OpenItem, 'evidence'> {
  evidence: { fact_id?: string; statement?: string; source: string; date?: string; status?: string }[];
  can_draft: boolean;
  status: string;
}

export interface Promise_ {
  id: string;
  who: string;
  what: string;
  due: string;
  ref: string | null;
  overdue: boolean;
}

export interface Member {
  id: string;
  name: string;
  role: string;
  relation: string;
}

export interface Home {
  today: string;
  circle: { patient?: string; preferred_name?: string };
  members: Member[];
  needs_you: OpenItem[];
  other_items: OpenItem[];
  waiting_on_others: Promise_[];
  coming_up: { kind: string; title: string; date: string; days: number; explain: string }[];
  pending_actions: number;
  memory: string;
}

export interface Source {
  n: number;
  kind: 'memory' | 'rule' | 'fact';
  label: string;
  detail?: string;
  date?: string | null;
  dataset?: string;
  status?: string;
  excerpt?: string;
}

export interface Answer {
  id: number;
  question: string;
  text: string;
  sources: Source[];
  engine: string;
  scope: boolean;
}

export interface Why {
  answer_id: number;
  question: string;
  sources: Source[];
  conflicts: { subject: string; predicate: string; values: { value: string; source: string; date: string }[] }[];
  history: { statement: string; source: string; date: string }[];
  rule_inputs: { title: string; kind: string; inputs: Record<string, unknown> }[];
  recall: { query: string; datasets: string[]; results: number; backend: string }[];
  engine: string;
  graph_url: string;
}

export interface NumberView {
  value: string;
  pretty: string;
  in_conflict: boolean;
  source: string | null;
}

export interface Action {
  id: number;
  kind: 'refax_request' | 'patient_reminder';
  title: string;
  recipient: string;
  recipient_number: string | null;
  body: string;
  status: 'pending' | 'approved' | 'rejected';
  numbers_view: NumberView[];
  needs_check: boolean;
  files: string[];
  delivery: { channel: string; status: string; body?: string; note?: string; send_at_local?: string } | null;
  reject_reason: string | null;
  checked_numbers: number;
  send_at: string | null;
  send_at_local: string;
}

export interface Scheduled {
  id: number;
  action_id: number;
  to_label: string;
  body: string;
  send_at: string;
  send_at_local: string;
  status: 'scheduled' | 'sending' | 'sent' | 'sent_template' | 'preview' | 'failed' | 'cancelled';
  error: string | null;
}

export interface CardFact {
  subject: string;
  predicate: string;
  value: string;
  pretty: string;
  statement: string;
  replaces: { fact_id: string; value: string; source: string; date: string; text: string }[];
}

export interface Call {
  id: number;
  contact: string;
  text: string;
  status: string;
  card: CardFact[];
  extracted: { extractor?: string; rep?: string | null; ref?: string | null };
}

export interface Change {
  kind: string;
  text: string;
}

export interface Reminder {
  id: number;
  text: string;
  due: string;
  who: string;
  done: number;
  file: string | null;
}

export interface Message {
  id: number;
  direction: 'in' | 'out';
  body: string;
  status: string;
  created_at: string;
}

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
    public data: unknown,
  ) {
    super(message);
  }
}

async function call<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(path, {
    method,
    headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await res.json().catch(() => null);
  if (!res.ok) {
    const detail = (data && (data as { detail?: unknown }).detail) || res.statusText;
    throw new ApiError(res.status, typeof detail === 'string' ? detail : JSON.stringify(detail), data);
  }
  return data as T;
}

export const api = {
  home: () => call<Home>('GET', '/api/home'),
  item: (id: number) => call<ItemDetail>('GET', `/api/open-items/${id}`),
  itemDone: (id: number) => call<{ ok: boolean }>('POST', `/api/open-items/${id}/done`),
  ask: (question: string, about?: 'build') => call<Answer>('POST', '/api/ask', { question, about }),
  why: (id: number) => call<Why>('GET', `/api/answers/${id}/why`),
  improve: () => call<{ backend: string }>('POST', '/api/memory/improve'),
  logCall: (contact: string, text: string) => call<Call>('POST', '/api/calls', { contact, text }),
  confirmCall: (id: number) => call<{ call: Call; changes: Change[] }>('POST', `/api/calls/${id}/confirm`, {}),
  actions: (status?: string) => call<Action[]>('GET', `/api/actions${status ? `?status=${status}` : ''}`),
  draft: (kind: Action['kind'], open_item_id?: number, request?: string) =>
    call<Action>('POST', '/api/actions', { kind, open_item_id, request }),
  approve: (id: number, checked_numbers: boolean) => call<Action>('POST', `/api/actions/${id}/approve`, { checked_numbers }),
  reject: (id: number, reason: string) => call<Action>('POST', `/api/actions/${id}/reject`, { reason }),
  reminders: () => call<Reminder[]>('GET', '/api/reminders'),
  setReminder: (id: number, done: boolean) => call<{ ok: boolean }>('PATCH', `/api/reminders/${id}`, { done }),
  scheduled: () => call<Scheduled[]>('GET', '/api/scheduled'),
  sendScheduledNow: (id: number) => call<{ id: number; status: string; error: string | null }>('POST', `/api/scheduled/${id}/send-now`),
  cancelScheduled: (id: number) => call<{ ok: boolean }>('POST', `/api/scheduled/${id}/cancel`),
  messages: () => call<{ configured: boolean; thread: Message[] }>('GET', '/api/messages'),
};
