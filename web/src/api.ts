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
  person: PersonInfo; // the person open
  persons: PersonInfo[]; // everyone you care for
  circle: { patient?: string; preferred_name?: string; owner?: string; owner_relation?: string; insurer?: string; kind?: string | null };
  members: Member[];
  needs_you: OpenItem[];
  other_items: OpenItem[];
  waiting_on_others: Promise_[];
  coming_up: { kind: string; title: string; date: string; days: number; explain: string }[];
  pending_actions: number;
  memory: string;
  boot: string; // changes on every server start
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
  person?: PersonInfo; // whose record this is in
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
  person?: PersonInfo; // whose record this is in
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
  schedule: { times?: string[]; replaces?: number | null; cancel?: number } | null;
  schedule_text: string; // "Every day at 9:00 AM and 3:00 PM"
}

export interface Clarify {
  clarify: string; // a question back before anything is drafted, or "who is this about?"
  request?: string;
}

export interface Schedule {
  id: number;
  body: string;
  times: string[];
  times_local: string;
  next_at: string | null;
  next_local: string;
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
  schedule_id: number | null;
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
  person?: PersonInfo; // whose record this is in
  id: number;
  contact: string;
  text: string;
  status: string;
  card: CardFact[];
  updates: ProposedChange[];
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

// ---------------------------------------------------------------- people and your own data

export type Op = { op: string; [k: string]: unknown };

export interface ProposedChange extends Op {
  statement: string;
  replaces: string[];
}

export interface Proposal {
  notice?: string; // nothing proposed, and why
  person?: PersonInfo; // whose record the proposal is in
  new_person?: string; // saving it adds this person, with a record of their own
  reminder?: string; // (client side) a reminder to draft for them once saved
  id: number;
  text: string;
  changes: ProposedChange[];
  extractor: string;
  status: string;
}

export interface ChangeResult {
  person?: PersonInfo; // whose record this is in
  changes: { kind: string; text: string; change_id?: number }[];
  errors: { index: number; error: string }[];
}

export interface MemoryStep {
  entity: string;
  op: 'forget' | 'remember' | 'unchanged';
  dataset?: string;
  data_id?: string;
  text?: string;
  status: string;
}

export interface ChangeRow {
  id: number;
  source: string;
  source_label: string;
  op: string;
  entity: string;
  summary: string;
  memory: MemoryStep[];
  memory_status: 'pending' | 'running' | 'done' | 'failed' | 'none';
  memory_error: string | null;
  created_at: string;
}

export interface Med {
  id: string;
  name: string;
  last_fill: string | null;
  days_supply: number | null;
  refills: number | null;
  pharmacy: string | null;
  status: string;
  runout: string | null;
  days_left: number | null;
}

export interface Contact {
  id: string;
  name: string;
  role: string | null;
  phone: string | null;
  fax: string | null;
  history: { predicate: string; value: string; source: string; date: string; status: string }[];
}

export interface People {
  today: string;
  person: { patient: string; preferred_name: string; dob: string; conditions: string; owner: string; owner_relation: string; insurer: string; whatsapp: string; first: string; kind: string };
  members: { id: string; name: string; relation: string | null; role: string | null; phone: string | null }[];
  contacts: Contact[];
  medications: Med[];
  prior_auths: { id: string; med_id: string; med_name: string; required: number; status: string }[];
  appeals: { id: string; med_id: string; med_name: string; deadline: string; status: string; filed_at: string | null }[];
  promises: { id: string; made_by: string; what: string; due: string; ref: string | null; status: string; source: string }[];
  notes: { id: number; title: string; text: string; source: string; created_at: string }[];
  open_items: { id: number; title: string; severity: Severity; due: string | null }[];
  changes: ChangeRow[];
  memory: {
    backend: string;
    pending: number;
    cards: { entity: string; dataset: string; data_id: string | null; text: string; updated_at: string }[];
  };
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

// Which person's record a request works on. The app sets the open person; a chat card made for someone
// else wraps its calls in asPerson(theirId, ...). The header is read before call() first awaits.
let openPerson: string | undefined;
let override: string | undefined;
export function setOpenPerson(id: string | undefined) {
  openPerson = id;
}
export function asPerson<T>(id: string | undefined, f: () => Promise<T>): Promise<T> {
  const prev = override;
  override = id;
  try {
    return f();
  } finally {
    override = prev;
  }
}

async function call<T>(method: string, path: string, body?: unknown): Promise<T> {
  const who = override ?? openPerson;
  const headers: Record<string, string> = {};
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  if (who) headers['X-CareLoop-Person'] = who;
  const res = await fetch(path, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await res.json().catch(() => null);
  if (!res.ok) {
    const detail = (data && (data as { detail?: unknown }).detail) || res.statusText;
    throw new ApiError(res.status, typeof detail === 'string' ? detail : JSON.stringify(detail), data);
  }
  return data as T;
}

export interface PersonInfo {
  id: string;
  name: string;
  first: string;
  preferred_name: string;
  conditions: string;
  dob: string;
  kind: string;
  whatsapp: string;
  active?: boolean;
}


export const api = {
  // Home follows the person open on the server (so voice mode and other tabs agree): no header.
  home: () => asPerson('', () => call<Home>('GET', '/api/home')),
  persons: () => call<PersonInfo[]>('GET', '/api/persons'),
  // These change who's open; the next request must already be for the new person.
  addPerson: async (name: string) => {
    const r = await call<PersonInfo>('POST', '/api/persons', { name });
    setOpenPerson(r.id);
    return r;
  },
  openPerson: async (id: string) => {
    const r = await call<PersonInfo>('POST', `/api/persons/${id}/open`);
    setOpenPerson(id);
    return r;
  },
  removePerson: async (id: string) => {
    const r = await call<{ ok: boolean; open: string }>('DELETE', `/api/persons/${id}`);
    setOpenPerson(r.open);
    return r;
  },
  item: (id: number) => call<ItemDetail>('GET', `/api/open-items/${id}`),
  itemDone: (id: number) => call<{ ok: boolean }>('POST', `/api/open-items/${id}/done`),
  ask: (question: string, about?: 'build') => call<Answer | Clarify>('POST', '/api/ask', { question, about }),
  why: (id: number) => call<Why>('GET', `/api/answers/${id}/why`),
  improve: () => call<{ backend: string }>('POST', '/api/memory/improve'),
  logCall: (contact: string, text: string) => call<Call | Clarify>('POST', '/api/calls', { contact, text }),
  confirmCall: (id: number) => call<{ call: Call; changes: Change[] }>('POST', `/api/calls/${id}/confirm`, {}),
  actions: (status?: string) => call<Action[]>('GET', `/api/actions${status ? `?status=${status}` : ''}`),
  draft: (kind: Action['kind'], open_item_id?: number, request?: string) =>
    call<Action | Clarify>('POST', '/api/actions', { kind, open_item_id, request }),
  route: (text: string) =>
    call<{ intent: 'question' | 'update' | 'reminder' | 'call' | 'refax'; contact: string } | null>('POST', '/api/route', { text }),
  schedules: () => call<Schedule[]>('GET', '/api/schedules'),
  setScheduleTimes: (id: number, times: string[]) => call<Schedule>('PATCH', `/api/schedules/${id}`, { times }),
  stopSchedule: (id: number) => call<{ ok: boolean }>('POST', `/api/schedules/${id}/cancel`),
  approve: (id: number, checked_numbers: boolean) => call<Action>('POST', `/api/actions/${id}/approve`, { checked_numbers }),
  reject: (id: number, reason: string) => call<Action>('POST', `/api/actions/${id}/reject`, { reason }),
  reminders: () => call<Reminder[]>('GET', '/api/reminders'),
  setReminder: (id: number, done: boolean) => call<{ ok: boolean }>('PATCH', `/api/reminders/${id}`, { done }),
  scheduled: () => call<Scheduled[]>('GET', '/api/scheduled'),
  sendScheduledNow: (id: number) => call<{ id: number; status: string; error: string | null }>('POST', `/api/scheduled/${id}/send-now`),
  cancelScheduled: (id: number) => call<{ ok: boolean }>('POST', `/api/scheduled/${id}/cancel`),
  people: () => call<People>('GET', '/api/people'),
  change: (ops: Op[], source: 'form' | 'onboarding' = 'form') => call<ChangeResult>('POST', '/api/people/changes', { ops, source }),
  propose: (text: string) => call<Proposal>('POST', '/api/updates/propose', { text }),
  confirmUpdate: (id: number) => call<ChangeResult>('POST', `/api/updates/${id}/confirm`, {}),
  discardUpdate: (id: number) => call<{ ok: boolean }>('POST', `/api/updates/${id}/discard`),
  reset: (mode: 'blank' | 'sample') => call<People>('POST', '/api/reset', { mode }),
  messages: () => call<{ configured: boolean; thread: Message[] }>('GET', '/api/messages'),
};
