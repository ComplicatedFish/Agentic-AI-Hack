import React, { useCallback, useEffect, useState } from 'react';
import { ApiError, ChangeRow, Op, People as PeopleData, PersonInfo, api } from './api';

// The People page: everything CareLoop knows about the person, editable, with a live log of
// what changed and what the memory (Cognee) forgot and remembered because of it.

const fmtDate = (iso: string | null | undefined) =>
  iso ? new Date(iso.slice(0, 10) + 'T12:00:00').toLocaleDateString('en-US', { weekday: 'short', month: 'short', day: 'numeric' }) : '';
const fmtTime = (iso: string) => new Date(iso).toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' });
const phone = (e164: string | null) => {
  if (!e164) return '';
  const d = e164.replace(/\D/g, '');
  return d.length === 11 ? `${d[0]}-${d.slice(1, 4)}-${d.slice(4, 7)}-${d.slice(7)}` : e164;
};

type Field = { k: string; label: string; type?: 'text' | 'date' | 'number' | 'tel' | 'select' | 'checkbox' | 'textarea'; options?: string[]; placeholder?: string; required?: boolean };

function QuickForm({
  fields,
  initial,
  submit,
  onCancel,
  label = 'Save',
  extra,
}: {
  fields: Field[];
  initial?: Record<string, unknown>;
  submit: (v: Record<string, unknown>) => Promise<void>;
  onCancel: () => void;
  label?: string;
  extra?: React.ReactNode;
}) {
  const [v, setV] = useState<Record<string, unknown>>(() => ({ ...(initial ?? {}) }));
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  return (
    <form
      className="qf"
      onSubmit={async (e) => {
        e.preventDefault();
        setBusy(true);
        setErr('');
        try {
          await submit(v);
        } catch (x) {
          setErr(x instanceof ApiError ? x.message : 'Saving failed.');
        } finally {
          setBusy(false);
        }
      }}
    >
      {fields.map((f) => (
        <label key={f.k} className={f.type === 'textarea' ? 'qf-wide' : f.type === 'checkbox' ? 'qf-check' : ''}>
          <span>{f.label}</span>
          {f.type === 'select' ? (
            <select value={String(v[f.k] ?? '')} onChange={(e) => setV({ ...v, [f.k]: e.target.value })} required={f.required}>
              <option value="">Choose</option>
              {f.options?.map((o) => (
                <option key={o} value={o}>
                  {o.replace(/_/g, ' ')}
                </option>
              ))}
            </select>
          ) : f.type === 'checkbox' ? (
            <input type="checkbox" checked={!!v[f.k]} onChange={(e) => setV({ ...v, [f.k]: e.target.checked })} />
          ) : f.type === 'textarea' ? (
            <textarea rows={5} value={String(v[f.k] ?? '')} placeholder={f.placeholder} required={f.required} onChange={(e) => setV({ ...v, [f.k]: e.target.value })} />
          ) : (
            <input
              type={f.type ?? 'text'}
              value={String(v[f.k] ?? '')}
              placeholder={f.placeholder}
              required={f.required}
              onChange={(e) => setV({ ...v, [f.k]: f.type === 'number' ? (e.target.value === '' ? '' : Number(e.target.value)) : e.target.value })}
            />
          )}
        </label>
      ))}
      {err && (
        <p className="qf-err" role="alert">
          {err}
        </p>
      )}
      <div className="row">
        <button className="primary" disabled={busy}>
          {busy ? 'Saving' : label}
        </button>
        <button type="button" className="ghost" onClick={onCancel}>
          Cancel
        </button>
        {extra}
      </div>
    </form>
  );
}

// Only send what the form has: empty fields mean "leave as is".
const clean = (v: Record<string, unknown>) => Object.fromEntries(Object.entries(v).filter(([, x]) => x !== '' && x !== undefined && x !== null));

const MED_FIELDS: Field[] = [
  { k: 'name', label: 'Medicine and strength', placeholder: 'metoprolol 25 mg', required: true },
  { k: 'last_fill', label: 'Last filled', type: 'date' },
  { k: 'days_supply', label: 'Days of supply', type: 'number', placeholder: '30' },
  { k: 'refills', label: 'Refills left', type: 'number' },
  { k: 'pharmacy', label: 'Pharmacy', placeholder: 'CVS on Main St' },
];
const CONTACT_FIELDS: Field[] = [
  { k: 'name', label: 'Name', placeholder: "Dr. Patel's office", required: true },
  { k: 'role', label: 'Who they are', placeholder: 'doctor, pharmacy, insurer' },
  { k: 'phone', label: 'Phone', type: 'tel', placeholder: '503-555-0123' },
  { k: 'fax', label: 'Fax', type: 'tel' },
];

const plural = (n: number, w: string) => `${n} ${w}${n === 1 ? '' : 's'}`;

const isDoctor = (c: { name: string; role: string | null }) =>
  /\b(dr|doctor|md|physician|clinic|office|cardiolog|oncolog|neurolog|gp|surgeon|specialist|nurse|practitioner)\b/i.test(`${c.name} ${c.role ?? ''}`);

const age = (dob: string, today: string) => {
  const b = new Date(dob + 'T12:00:00');
  const t = new Date(today + 'T12:00:00');
  let a = t.getFullYear() - b.getFullYear();
  if (t.getMonth() < b.getMonth() || (t.getMonth() === b.getMonth() && t.getDate() < b.getDate())) a--;
  return a;
};
const longDate = (iso: string) => new Date(iso + 'T12:00:00').toLocaleDateString('en-US', { month: 'long', day: 'numeric', year: 'numeric' });

type Sel = { kind: 'patient' } | { kind: 'member'; id: string } | null;

export default function PeoplePage({ onChanged, toast }: { onChanged: () => void; toast: (t: string) => void }) {
  const [d, setD] = useState<PeopleData | null>(null);
  const [err, setErr] = useState('');
  const [sel, setSel] = useState<Sel>(null);
  const [open, setOpen] = useState(''); // which form is open
  const [ps, setPs] = useState<PersonInfo[]>([]); // everyone you care for
  const load = useCallback(async () => {
    try {
      const [people, persons] = await Promise.all([api.people(), api.persons()]);
      setD(people);
      setPs(persons);
      setErr('');
    } catch {
      setErr("Can't reach the CareLoop server.");
    }
  }, []);
  useEffect(() => {
    load();
  }, [load]);
  // Poll fast while memory is being updated, slowly otherwise (chat and calls change things too).
  useEffect(() => {
    const t = setInterval(load, d && d.memory.pending > 0 ? 1500 : 8000);
    return () => clearInterval(t);
  }, [load, d]);

  const change = async (ops: Op[], msg?: string) => {
    const res = await api.change(ops);
    if (res.errors.length) toast(res.errors.map((e) => e.error).join(' '));
    else if (!res.changes.length) toast('Nothing changed: that is already what CareLoop has.');
    else if (msg) toast(msg);
    setOpen('');
    await load();
    onChanged();
  };
  const go = (s: Sel) => {
    setOpen('');
    setSel(s);
  };
  // Open someone else's record: the whole app (chat, approvals, reminders) follows.
  const openPerson = async (id: string) => {
    await api.openPerson(id);
    onChanged();
    await load();
    go({ kind: 'patient' });
  };
  const addPerson = async (name: string) => {
    const np = await api.addPerson(name);
    toast(`Added ${np.name}. They have a record of their own.`);
    onChanged();
    await load();
    go({ kind: 'patient' });
  };
  const removePerson = async (id: string, name: string) => {
    if (!window.confirm(`Remove ${name} from CareLoop? This deletes their record: medicines, contacts, notes, drafts and reminders.`)) return;
    try {
      await api.removePerson(id);
      toast(`Removed ${name}.`);
    } catch (e) {
      toast(e instanceof ApiError ? e.message : 'Removing failed.');
    }
    onChanged();
    await load();
    go(null);
  };
  const me = ps.find((x) => x.active);

  if (!d) return <section className="page">{err ? <p className="banner">{err}</p> : <p className="shimmer">Loading</p>}</section>;
  const p = d.person;

  if (sel?.kind === 'patient')
    return (
      <PatientDetail
        d={d}
        open={open}
        setOpen={setOpen}
        change={change}
        back={() => go(null)}
        remove={ps.length > 1 && me ? () => removePerson(me.id, me.name || 'this person') : undefined}
      />
    );
  if (sel?.kind === 'member') {
    const m = d.members.find((x) => x.id === sel.id);
    if (m) return <MemberDetail m={m} d={d} open={open} setOpen={setOpen} change={change} back={() => go(null)} />;
  }

  return (
    <section className="page pg">
      <h1>People</h1>
      <p className="sub">
        {p.kind === 'sample' ? 'Sample data. Choose Start blank in the ••• menu to enter your own.' : 'Who you care for, and who helps.'}
      </p>
      <h2 className="pg-h">People you care for</h2>
      <div className="pg-grid">
        {ps
          .filter((x) => !x.active && x.name)
          .map((x) => (
            <button key={x.id} className="pcard" onClick={() => openPerson(x.id)}>
              <span className="pcard-top">
                <span className="pic" aria-hidden="true" />
                <span className="pname">{x.name}</span>
              </span>
              <span className="pmeta">
                <span className="pchip">Cared for</span>
                {[x.preferred_name && `“${x.preferred_name}”`, x.conditions].filter(Boolean).join(' · ')}
              </span>
              <span className="pfoot">Open their record</span>
            </button>
          ))}
        {p.patient ? (
          <button className="pcard" onClick={() => go({ kind: 'patient' })}>
            <span className="pcard-top">
              <span className="pic" aria-hidden="true" />
              <span className="pname">{p.patient}</span>
            </span>
            <span className="pmeta">
              <span className="pchip">{ps.length > 1 ? 'Open now' : 'Cared for'}</span>
              {[p.preferred_name && `“${p.preferred_name}”`, p.dob && `${age(p.dob, d.today)} years`].filter(Boolean).join(' · ')}
            </span>
            <span className="pfoot">
              {plural(d.medications.filter((m) => m.status === 'active').length, 'medicine')} · {plural(d.contacts.length, 'contact')}
              {d.open_items.length > 0 && <> · <b>{d.open_items.length} open</b></>}
            </span>
          </button>
        ) : (
          <button className="pcard add" onClick={() => setOpen('patient:new')}>
            <span className="pcard-top">
              <span className="pic ghosted" aria-hidden="true" />
              <span className="pname">Who are you caring for?</span>
            </span>
            <span className="pfoot">Add them first</span>
          </button>
        )}
        {p.patient && (
          <button className="pcard add" onClick={() => setOpen(open === 'person:add' ? '' : 'person:add')}>
            <span className="pcard-top">
              <span className="pic ghosted" aria-hidden="true">
                +
              </span>
              <span className="pname">Add someone you care for</span>
            </span>
            <span className="pfoot">They get a record of their own</span>
          </button>
        )}
      </div>
      {open === 'person:add' && (
        <div className="pg-form">
          <QuickForm
            fields={[{ k: 'name', label: 'Their full name', required: true, placeholder: 'Ramesh Reddy' }]}
            submit={(v) => addPerson(String(v.name ?? '').trim())}
            onCancel={() => setOpen('')}
          />
        </div>
      )}
      {p.patient && <h2 className="pg-h">{p.first ? `${p.first}'s care circle` : 'Care circle'}</h2>}
      <div className="pg-grid">
        {d.members.map((m) => (
          <button key={m.id} className="pcard" onClick={() => go({ kind: 'member', id: m.id })}>
            <span className="pcard-top">
              <span className="pic" aria-hidden="true" />
              <span className="pname">{m.name}</span>
            </span>
            <span className="pmeta">
              <span className="pchip soft">Care circle</span>
              {m.relation ?? ''}
            </span>
          </button>
        ))}
        {p.patient && (
          <button className="pcard add" onClick={() => setOpen(open === 'member:new' ? '' : 'member:new')}>
            <span className="pcard-top">
              <span className="pic ghosted" aria-hidden="true">
                +
              </span>
              <span className="pname">Add a helper</span>
            </span>
            <span className="pfoot">Family, friends or an aide who help</span>
          </button>
        )}
      </div>
      {open === 'patient:new' && (
        <div className="pg-form">
          <QuickForm
            fields={[
              { k: 'patient', label: 'Their full name', required: true },
              { k: 'preferred_name', label: 'What the family calls them', placeholder: 'Mom' },
              { k: 'dob', label: 'Date of birth', type: 'date' },
              { k: 'owner', label: 'Your name' },
              { k: 'owner_relation', label: 'You are their', placeholder: 'daughter' },
            ]}
            submit={(v) => change([{ op: 'set_person', ...clean(v) }], 'Saved.')}
            onCancel={() => setOpen('')}
            label="Add"
          />
        </div>
      )}
      {open === 'member:new' && (
        <div className="pg-form">
          <QuickForm
            fields={[
              { k: 'name', label: 'Name', required: true },
              { k: 'relation', label: `Relation to ${p.first}`, placeholder: 'son, neighbor, aide' },
              { k: 'phone', label: 'Phone', type: 'tel' },
            ]}
            submit={(v) => change([{ op: 'upsert_member', ...clean(v) }])}
            onCancel={() => setOpen('')}
            label="Add"
          />
        </div>
      )}
    </section>
  );
}

type DetailProps = {
  remove?: () => void; // take this person off CareLoop (when there's more than one)
  d: PeopleData;
  open: string;
  setOpen: (s: string) => void;
  change: (ops: Op[], msg?: string) => Promise<void>;
  back: () => void;
};

function DetailHead({ name, sub, back, action }: { name: string; sub: React.ReactNode; back: () => void; action?: React.ReactNode }) {
  return (
    <>
      <button className="back-link" onClick={back}>
        ← People
      </button>
      <div className="pd-head">
        <span className="pic big" aria-hidden="true" />
        <div className="pd-title">
          <h1>{name}</h1>
          <p className="sub">{sub}</p>
        </div>
        {action}
      </div>
    </>
  );
}

function Block({ title, action, children, wide }: { title: string; action?: React.ReactNode; children: React.ReactNode; wide?: boolean }) {
  return (
    <div className={wide ? 'pd-card wide' : 'pd-card'}>
      <div className="pd-card-head">
        <h2>{title}</h2>
        {action}
      </div>
      {children}
    </div>
  );
}

const linkBtn = (label: string, on: () => void) => (
  <button className="link" onClick={on}>
    {label}
  </button>
);

function PatientDetail({ d, open, setOpen, change, back, remove }: DetailProps) {
  const p = d.person;
  const toggle = (k: string) => setOpen(open === k ? '' : k);
  const meds = d.medications.filter((m) => m.status === 'active');
  const doctors = d.contacts.filter(isDoctor);
  const others = d.contacts.filter((c) => !isDoctor(c));
  const conditions = p.conditions ? p.conditions.split(',').map((x) => x.trim()).filter(Boolean) : [];

  const contactRow = (c: (typeof d.contacts)[number]) => (
    <li key={c.id}>
      <div className="pd-row">
        <div>
          <strong>{c.name}</strong>
          {c.role && <span className="muted"> · {c.role}</span>}
          <span className="muted small block">
            {[c.phone && `Phone ${phone(c.phone)}`, c.fax && `Fax ${phone(c.fax)}`].filter(Boolean).join(' · ') || 'No numbers yet'}
          </span>
          {c.history
            .filter((h) => h.status !== 'current')
            .map((h, i) => (
              <span key={i} className="old small block">
                {h.predicate === 'fax_number' ? 'Fax' : 'Phone'} {h.value} · {h.source}
              </span>
            ))}
        </div>
        {linkBtn('Edit', () => toggle(`ct:${c.id}`))}
      </div>
      {open === `ct:${c.id}` && (
        <QuickForm
          fields={CONTACT_FIELDS.slice(1)}
          initial={{ role: c.role, phone: phone(c.phone), fax: phone(c.fax) }}
          submit={(v) => change([{ op: 'upsert_contact', name: c.name, ...clean(v) }])}
          onCancel={() => setOpen('')}
          extra={
            <button type="button" className="ghost danger" onClick={() => change([{ op: 'remove_contact', name: c.name }], `Removed ${c.name}.`)}>
              Remove
            </button>
          }
        />
      )}
    </li>
  );

  return (
    <section className="page pd">
      <DetailHead
        name={p.patient}
        back={back}
        sub={
          <>
            {p.preferred_name && <>“{p.preferred_name}” · </>}
            {p.owner ? `Cared for by ${p.owner}${p.owner_relation ? ` (${p.owner_relation})` : ''}` : 'Cared for'}
          </>
        }
        action={linkBtn('Edit', () => toggle('person'))}
      />
      {open === 'person' && (
        <QuickForm
          fields={[
            { k: 'patient', label: 'Full name', required: true },
            { k: 'preferred_name', label: 'What the family calls them' },
            { k: 'owner', label: 'Your name' },
            { k: 'owner_relation', label: 'You are their' },
          ]}
          initial={p}
          submit={(v) => change([{ op: 'set_person', ...clean(v) }], 'Saved.')}
          onCancel={() => setOpen('')}
        />
      )}
      {d.open_items.length > 0 && (
        <div className="pp-items">
          {d.open_items.map((i) => (
            <span key={i.id} className={`pp-item ${i.severity}`}>
              {i.title}
            </span>
          ))}
        </div>
      )}

      <div className="pd-grid">
        <Block title="Date of birth" action={linkBtn(p.dob ? 'Edit' : 'Add', () => toggle('dob'))}>
          {open === 'dob' ? (
            <QuickForm
              fields={[{ k: 'dob', label: 'Date of birth', type: 'date', required: true }]}
              initial={{ dob: p.dob }}
              submit={(v) => change([{ op: 'set_person', dob: v.dob as string }])}
              onCancel={() => setOpen('')}
            />
          ) : p.dob ? (
            <p className="pd-big">
              {longDate(p.dob)} <span className="muted">· {age(p.dob, d.today)} years</span>
            </p>
          ) : (
            <p className="muted">Not added</p>
          )}
        </Block>

        <Block title="WhatsApp" action={linkBtn(p.whatsapp ? 'Edit' : 'Add', () => toggle('wa'))}>
          {open === 'wa' ? (
            <QuickForm
              fields={[{ k: 'whatsapp', label: 'Their WhatsApp number', placeholder: '(555) 010-0123' }]}
              initial={{ whatsapp: phone(p.whatsapp) }}
              submit={(v) => change([{ op: 'set_person', whatsapp: String(v.whatsapp ?? '') || ' ' }])}
              onCancel={() => setOpen('')}
            />
          ) : p.whatsapp ? (
            <p className="pd-big">{phone(p.whatsapp)}</p>
          ) : (
            <p className="muted">Reminders go to the number in the server settings</p>
          )}
        </Block>

        <Block title="Conditions" action={linkBtn(conditions.length ? 'Edit' : 'Add', () => toggle('cond'))}>
          {open === 'cond' ? (
            <QuickForm
              fields={[{ k: 'conditions', label: 'Separate with commas', placeholder: 'atrial fibrillation, high blood pressure' }]}
              initial={{ conditions: p.conditions }}
              submit={(v) => change([{ op: 'set_person', conditions: String(v.conditions ?? '') || ' ' }])}
              onCancel={() => setOpen('')}
            />
          ) : conditions.length ? (
            <div className="tags">
              {conditions.map((c) => (
                <span key={c} className="ctag">
                  {c}
                </span>
              ))}
            </div>
          ) : (
            <p className="muted">None added</p>
          )}
        </Block>

        <Block title="Medicines" wide action={linkBtn('+ Add', () => toggle('med:new'))}>
          {open === 'med:new' && (
            <QuickForm fields={MED_FIELDS} submit={(v) => change([{ op: 'upsert_medication', ...clean(v) }])} onCancel={() => setOpen('')} label="Add" />
          )}
          <ul className="pd-list">
            {meds.map((m) => (
              <li key={m.id}>
                <div className="pd-row">
                  <div>
                    <strong>{m.name}</strong>
                    <span className="muted small block">
                      {[m.last_fill && `Filled ${fmtDate(m.last_fill)}`, m.days_supply && `${m.days_supply} days`, m.refills !== null && `${m.refills} refills`, m.pharmacy]
                        .filter(Boolean)
                        .join(' · ') || 'No fill details yet'}
                    </span>
                  </div>
                  <div className="pp-actions">
                    {m.runout && (
                      <span className={`pp-badge ${m.days_left !== null && m.days_left <= 3 ? 'urgent' : m.days_left !== null && m.days_left <= 7 ? 'high' : ''}`}>
                        Runs out {fmtDate(m.runout)}
                      </span>
                    )}
                    {linkBtn('Edit', () => toggle(`med:${m.id}`))}
                  </div>
                </div>
                {open === `med:${m.id}` && (
                  <QuickForm
                    fields={MED_FIELDS.slice(1)}
                    initial={m as unknown as Record<string, unknown>}
                    submit={(v) => change([{ op: 'upsert_medication', name: m.name, ...clean(v) }])}
                    onCancel={() => setOpen('')}
                    extra={
                      <>
                        <button type="button" className="ghost" onClick={() => change([{ op: 'upsert_medication', name: m.name, last_fill: d.today }], `Marked ${m.name} refilled today.`)}>
                          Refilled today
                        </button>
                        <button type="button" className="ghost danger" onClick={() => change([{ op: 'stop_medication', name: m.name }], `Stopped ${m.name}.`)}>
                          Stopped
                        </button>
                      </>
                    }
                  />
                )}
              </li>
            ))}
            {meds.length === 0 && <li className="muted">No medicines yet.</li>}
          </ul>
        </Block>

        <Block title="Doctors" action={linkBtn('+ Add', () => toggle('doc:new'))}>
          {open === 'doc:new' && (
            <QuickForm
              fields={CONTACT_FIELDS}
              initial={{ role: 'doctor' }}
              submit={(v) => change([{ op: 'upsert_contact', ...clean(v) }])}
              onCancel={() => setOpen('')}
              label="Add"
            />
          )}
          <ul className="pd-list">
            {doctors.map(contactRow)}
            {doctors.length === 0 && <li className="muted">No doctors yet.</li>}
          </ul>
        </Block>

        <Block title="Contacts" action={linkBtn('+ Add', () => toggle('ct:new'))}>
          {open === 'ct:new' && (
            <QuickForm fields={CONTACT_FIELDS} submit={(v) => change([{ op: 'upsert_contact', ...clean(v) }])} onCancel={() => setOpen('')} label="Add" />
          )}
          <ul className="pd-list">
            {others.map(contactRow)}
            {others.length === 0 && <li className="muted">Pharmacy, insurer, anyone else.</li>}
          </ul>
        </Block>

        <Block title="Insurance" wide action={linkBtn('+ Prior auth or appeal', () => toggle('ins:new'))}>
          {open === 'ins-name' ? (
            <QuickForm
              fields={[{ k: 'insurer', label: 'Drug insurance', placeholder: 'Acme Health Part D', required: true }]}
              initial={{ insurer: p.insurer }}
              submit={(v) => change([{ op: 'set_person', insurer: v.insurer as string }])}
              onCancel={() => setOpen('')}
            />
          ) : (
            <div className="pd-row">
              <p className="pd-big">{p.insurer || <span className="muted">No insurer added</span>}</p>
              {linkBtn(p.insurer ? 'Edit' : 'Add', () => toggle('ins-name'))}
            </div>
          )}
          {open === 'ins:new' &&
            (meds.length === 0 ? (
              <p className="muted small">Add the medicine first.</p>
            ) : (
              <InsuranceForm meds={meds.map((m) => m.name)} change={change} onCancel={() => setOpen('')} />
            ))}
          {d.prior_auths.length + d.appeals.length > 0 && (
            <ul className="pd-list">
              {d.prior_auths.map((x) => (
                <li key={x.id} className="pd-row">
                  <span>
                    Prior auth · {x.med_name}
                    <span className="muted small block">{x.required ? x.status.replace(/_/g, ' ') : 'not required'}</span>
                  </span>
                  <select aria-label={`Prior auth status for ${x.med_name}`} value={x.status} onChange={(e) => change([{ op: 'set_prior_auth', name: x.med_name, status: e.target.value }])}>
                    {['none', 'submitted', 'approved', 'denied'].map((s) => (
                      <option key={s}>{s}</option>
                    ))}
                  </select>
                </li>
              ))}
              {d.appeals.map((x) => (
                <li key={x.id} className="pd-row">
                  <span>
                    Appeal · {x.med_name}
                    <span className="muted small block">
                      Due {fmtDate(x.deadline)}
                      {x.filed_at ? ` · filed ${fmtDate(x.filed_at)}` : ''}
                    </span>
                  </span>
                  <select aria-label={`Appeal status for ${x.med_name}`} value={x.status} onChange={(e) => change([{ op: 'set_appeal', name: x.med_name, status: e.target.value }])}>
                    {['not_filed', 'filed', 'approved', 'denied'].map((s) => (
                      <option key={s} value={s}>
                        {s.replace(/_/g, ' ')}
                      </option>
                    ))}
                  </select>
                </li>
              ))}
            </ul>
          )}
        </Block>

        <Block title="Notes" wide action={linkBtn('+ Add', () => toggle('note:new'))}>
          {open === 'note:new' && (
            <QuickForm
              fields={[
                { k: 'title', label: 'Title', placeholder: 'Denial letter, Dec 3' },
                { k: 'text', label: 'Paste a note, letter or what someone said', type: 'textarea', required: true },
              ]}
              submit={(v) => change([{ op: 'add_note', ...clean(v) }], 'Saved. CareLoop is reading it into memory.')}
              onCancel={() => setOpen('')}
              label="Remember this"
            />
          )}
          <ul className="pd-list">
            {d.notes.map((n) => (
              <li key={n.id}>
                <strong>{n.title}</strong>
                <span className="muted small block">{n.text.length > 220 ? n.text.slice(0, 220) + '…' : n.text}</span>
              </li>
            ))}
            {d.notes.length === 0 && <li className="muted">Anything worth remembering: letters, pill labels, call notes.</li>}
          </ul>
        </Block>
      </div>

      <details className="pd-memory">
        <summary>
          Memory activity
          {d.memory.pending > 0 ? <span className="memchip running">updating {d.memory.pending}</span> : <span className="muted small"> · {d.memory.cards.length} cards in memory</span>}
        </summary>
        <div className="pd-memory-body">
          <div>
            <h3>What changed</h3>
            <ol className="tl">
              {d.changes.map((c) => (
                <Timeline key={c.id} c={c} />
              ))}
              {d.changes.length === 0 && <li className="none">Nothing yet.</li>}
            </ol>
          </div>
          <div>
            <h3>In memory now</h3>
            <ul className="mem">
              {d.memory.cards.map((c) => (
                <li key={c.entity}>
                  <span className="tag">{c.dataset.replace('careloop_', '')}</span>
                  {c.text.replace(/ Source: .*$/, '')}
                </li>
              ))}
              {d.memory.cards.length === 0 && <li className="none">Empty.</li>}
            </ul>
          </div>
        </div>
      </details>
      {remove && (
        <p className="pd-remove">
          <button className="ghost danger" onClick={remove}>
            Remove {p.patient || 'this person'} from CareLoop
          </button>
        </p>
      )}
    </section>
  );
}

function MemberDetail({ m, d, open, setOpen, change, back }: { m: PeopleData['members'][number] } & DetailProps) {
  return (
    <section className="page pd">
      <DetailHead name={m.name} back={back} sub={<>Care circle{m.relation ? ` · ${m.relation}` : ''}</>} action={linkBtn('Edit', () => setOpen(open === 'm' ? '' : 'm'))} />
      {open === 'm' && (
        <QuickForm
          fields={[
            { k: 'relation', label: `Relation to ${d.person.first}` },
            { k: 'role', label: 'Role', placeholder: 'helper, admin, aide' },
            { k: 'phone', label: 'Phone', type: 'tel' },
          ]}
          initial={{ relation: m.relation, role: m.role, phone: phone(m.phone ?? null) }}
          submit={(v) => change([{ op: 'upsert_member', name: m.name, ...clean(v) }])}
          onCancel={() => setOpen('')}
        />
      )}
      <div className="pd-grid">
        <Block title="Relation">
          <p className="pd-big">{m.relation || <span className="muted">Not added</span>}</p>
        </Block>
        <Block title="Phone">
          <p className="pd-big">{m.phone ? phone(m.phone) : <span className="muted">Not added</span>}</p>
        </Block>
        <Block title="Role">
          <p className="pd-big">{m.role || <span className="muted">Helper</span>}</p>
        </Block>
      </div>
      <div className="row">
        <button
          className="ghost danger"
          onClick={async () => {
            await change([{ op: 'remove_member', name: m.name }], `Removed ${m.name}.`);
            back();
          }}
        >
          Remove from care circle
        </button>
      </div>
    </section>
  );
}

function InsuranceForm({ meds, change, onCancel }: { meds: string[]; change: (ops: Op[], msg?: string) => Promise<void>; onCancel: () => void }) {
  const [kind, setKind] = useState<'pa' | 'appeal'>('pa');
  return (
    <>
      <div className="row tight">
        <label className="check">
          <input type="radio" checked={kind === 'pa'} onChange={() => setKind('pa')} /> Prior authorization
        </label>
        <label className="check">
          <input type="radio" checked={kind === 'appeal'} onChange={() => setKind('appeal')} /> Appeal
        </label>
      </div>
      {kind === 'pa' ? (
        <QuickForm
          key="pa"
          fields={[
            { k: 'name', label: 'Medicine', type: 'select', options: meds, required: true },
            { k: 'required', label: 'Prior auth required', type: 'checkbox' },
            { k: 'status', label: 'Status', type: 'select', options: ['none', 'submitted', 'approved', 'denied'] },
          ]}
          initial={{ required: true, status: 'none' }}
          submit={(v) => change([{ op: 'set_prior_auth', ...clean(v), required: !!v.required }])}
          onCancel={onCancel}
          label="Add"
        />
      ) : (
        <QuickForm
          key="appeal"
          fields={[
            { k: 'name', label: 'Medicine', type: 'select', options: meds, required: true },
            { k: 'deadline', label: 'Must reach the insurer by', type: 'date', required: true },
            { k: 'status', label: 'Status', type: 'select', options: ['not_filed', 'filed', 'approved', 'denied'] },
          ]}
          initial={{ status: 'not_filed' }}
          submit={(v) => change([{ op: 'set_appeal', ...clean(v) }])}
          onCancel={onCancel}
          label="Add"
        />
      )}
    </>
  );
}

function memCounts(c: ChangeRow) {
  const f = c.memory.filter((s) => s.op === 'forget').length;
  const r = c.memory.filter((s) => s.op === 'remember').length;
  if (!f && !r) return '';
  return ' · ' + [f && `forgot ${f}`, r && `remembered ${r}`].filter(Boolean).join(', ');
}

const SOURCE_TAG: Record<string, string> = { form: 'form', chat: 'chat', onboarding: 'setup', reset: 'reset' };

function Timeline({ c }: { c: ChangeRow }) {
  const [more, setMore] = useState(false);
  const src = SOURCE_TAG[c.source] ?? (c.source.startsWith('call') ? 'call' : c.source);
  const mem =
    c.memory_status === 'pending'
      ? 'Queued for memory'
      : c.memory_status === 'running'
        ? 'Updating memory'
        : c.memory_status === 'done'
          ? 'In memory'
          : c.memory_status === 'failed'
            ? 'Memory update failed'
            : '';
  return (
    <li className={c.op === 'rules' ? 'tl-rule' : ''}>
      <span className="muted small">{fmtTime(c.created_at)}</span> <span className={`tag src-${src}`}>{c.op === 'rules' ? 'rules' : src}</span>
      <span className="block">{c.summary}</span>
      {mem && (
        <button className={`memchip ${c.memory_status}`} onClick={() => setMore(!more)} aria-expanded={more}>
          {mem}
          {memCounts(c)}
        </button>
      )}
      {more && (
        <ul className="steps">
          {c.memory.map((s, i) => (
            <li key={i}>
              {s.op === 'forget' ? <span className="old">Forgot: {s.text}</span> : s.op === 'remember' ? <>Remembered: {s.text}</> : 'Card unchanged'}
              {s.status === 'failed' && <span className="qf-err"> (failed)</span>}
            </li>
          ))}
          {c.memory_error && <li className="qf-err">{c.memory_error}</li>}
        </ul>
      )}
    </li>
  );
}
