/* Module 04: batch dashboard, the batch form and seats per hour. Every number comes from the API (backend/app/seats.py). */
import { useEffect, useMemo, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { AlertTriangle, Armchair, CalendarClock, Cpu, FileText, Info, Pencil, Plus, Search } from 'lucide-react';
import { errText, useApp } from '../../app/AppContext';
import { Badge, Drawer, Empty, Field, LoadError, PageHeader, Pagination, Panel, Progress, Segmented, SkeletonRows, Switch, usePaged } from '../../components/ui';
import { api, useQuery, write } from '../../api/client';
import type { AcademicOptions, Course, DayPart, HourSeats, SeatOverview, Subtype, TimeSlot } from '../../api/types';
import { DAY_PARTS, KIND_LABEL, NO_FILTERS, filterBatches, findTemplate, hoursOf, templatesByPart, type BatchFilters, type BatchKind } from '../../lib/batches';
import { formatInstituteSlot, validInstituteSlot } from '../../lib/schedule';

const fieldsOf = (e: unknown) => (e as { fields?: Record<string, string> }).fields ?? {};

export function Batches() {
  const { can, role, toast } = useApp();
  const manage = can(['batches.manage', 'courses.manage']);
  const admin = role === 'Admin'; // only the Admin sets the institute's computers (approved 21 Dec 2026)
  const [params, setParams] = useSearchParams();
  const [chosen, setF] = useState<BatchFilters>(NO_FILTERS);
  const courseId = params.get('course') ?? ''; // in the address, so a link from Courses opens the right one
  const f = useMemo(() => ({ ...chosen, course: courseId }), [chosen, courseId]);
  const set = <K extends keyof BatchFilters>(k: K, v: BatchFilters[K]) => setF((x) => ({ ...x, [k]: v }));
  const setCourse = (course: string) => setParams(course ? { course } : {}, { replace: true });
  const [edit, setEdit] = useState<TimeSlot | 'new' | null>(null);
  const [seatsOpen, setSeatsOpen] = useState(false);

  const { data: courses } = useQuery<Course[]>('/courses');
  const { data: slots, error, loading, reload } = useQuery<TimeSlot[]>('/time-slots');
  // the hours are always the whole institute's; a chosen course only narrows the batch and student counts
  const { data: seats, error: seatsError, reload: reloadSeats } = useQuery<SeatOverview>('/seats', f.course ? { course_id: f.course } : {});
  const rows = useMemo(() => filterBatches(slots ?? [], f), [slots, f]);
  const { slice, page, pages, setPage, total, size } = usePaged(rows, 15);
  const course = courses?.find((c) => String(c.id) === f.course);
  const filtered = JSON.stringify(f) !== JSON.stringify(NO_FILTERS);

  return (
    <>
      <PageHeader
        title="Batches"
        sub="Timings and free seats. A double-hour student uses one seat in each of the two hours."
        crumbs={[['Academics'], ['Batches']]}
        actions={<>
          {can('reports.view') && <Link className="btn btn-ghost" to={`/reports/batch-wise${f.course ? `?course_id=${f.course}` : ''}`}><FileText /> Batch report</Link>}
          {can('reports.view') && <Link className="btn btn-ghost" to="/reports/computer-utilization"><Cpu /> Computer utilization</Link>}
          {admin && <button className="btn btn-secondary" onClick={() => setSeatsOpen(true)}><Armchair /> Computers per hour</button>}
          {manage && <button className="btn btn-primary" onClick={() => setEdit('new')} disabled={!courses?.some((c) => c.is_active)}><Plus /> Add batch</button>}
        </>}
      />

      <div className="table-toolbar batch-scope">
        <label htmlFor="scope">Show</label>
        <select id="scope" className="select" value={f.course} onChange={(e) => setCourse(e.target.value)}>
          <option value="">All courses</option>
          {courses?.map((c) => <option key={c.id} value={c.id}>{c.name}{c.is_active ? '' : ' (inactive)'}</option>)}
        </select>
      </div>

      {seatsError ? <LoadError error={seatsError} retry={reloadSeats} /> : <SeatPanels seats={seats} courseName={course?.name} admin={admin} onSet={() => setSeatsOpen(true)} />}

      <Panel flush title="Batch list" sub="Free seats are the fewest left in any hour the batch uses, within the batch’s own capacity.">
        <div className="table-toolbar">
          <div className="input-group">
            <Search />
            <input className="input" placeholder="Batch, course, timing or faculty" value={f.q} onChange={(e) => set('q', e.target.value)} aria-label="Search batches" />
          </div>
          <select className="select" value={f.kind} onChange={(e) => set('kind', e.target.value as BatchFilters['kind'])} aria-label="Duration">
            <option value="">Any duration</option>
            {Object.entries(KIND_LABEL).map(([k, label]) => <option key={k} value={k}>{label}</option>)}
          </select>
          <select className="select" value={f.part} onChange={(e) => set('part', e.target.value as BatchFilters['part'])} aria-label="Time of day">
            <option value="">Any time of day</option>
            {DAY_PARTS.map((p: DayPart) => <option key={p}>{p}</option>)}
          </select>
          <select className="select" value={f.seats} onChange={(e) => set('seats', e.target.value as BatchFilters['seats'])} aria-label="Seats">
            <option value="">Free and full</option>
            <option value="free">Seats free</option>
            <option value="full">Full</option>
          </select>
          <select className="select" value={f.status} onChange={(e) => set('status', e.target.value as BatchFilters['status'])} aria-label="Status">
            <option value="current">Active and inactive</option>
            <option value="active">Active</option>
            <option value="inactive">Inactive</option>
            <option value="ended">Ended</option>
            <option value="all">Everything</option>
          </select>
          {filtered && <button className="btn btn-ghost btn-sm" onClick={() => { setF(NO_FILTERS); setParams({}, { replace: true }); }}>Clear</button>}
        </div>
        {error ? <LoadError error={error} retry={reload} /> : loading ? <SkeletonRows rows={5} cols={7} /> : !rows.length ? (
          <Empty icon={<CalendarClock />} title={slots?.length ? 'No batch matches' : 'No batches yet'}
            body={slots?.length ? 'Change or clear the filters.' : 'Add a batch for a course before admitting students.'} />
        ) : (
          <>
            <div className="table-wrap">
              <table className="table">
                <thead><tr>
                  <th>Batch</th><th>Course</th><th>Timing</th><th className="ta-r">Students</th><th className="ta-r">Batch capacity</th><th>Free seats</th><th>Active</th>{manage && <th className="ta-r" />}
                </tr></thead>
                <tbody>{slice.map((b) => (
                  <tr key={b.id} style={!b.is_active || b.status === 'Completed' ? { opacity: 0.6 } : undefined}>
                    <td><div style={{ fontWeight: 600 }}>{b.name}</div><div className="muted" style={{ fontSize: 12 }}>{b.days}{b.faculty ? ` · ${b.faculty}` : ''}{b.status !== 'Running' ? ` · ${b.status === 'Completed' ? 'Ended' : 'Not started'}` : ''}</div></td>
                    <td><div>{b.course?.name}</div><div className="muted" style={{ fontSize: 12 }}>{b.course_subtype?.name ?? 'Whole course'}</div></td>
                    <td><div>{b.timing}</div><div className="muted" style={{ fontSize: 12 }}>{KIND_LABEL[b.kind]} · {b.category}</div></td>
                    <td className="ta-r num">{can('students.view') ? <Link to={`/students?course=${b.course_id}&batch=${b.id}`}>{b.assigned_students}</Link> : b.assigned_students}</td>
                    <td className="ta-r num">{b.capacity}</td>
                    <td>
                      {b.is_full ? <Badge tone="danger" dot>Full</Badge> : <strong className="num">{b.seats_left}</strong>}
                      {b.limited_by_hour && <div className="muted" style={{ fontSize: 12, lineHeight: 1.35 }}>{b.is_full ? 'No seat in' : 'Limited by'}<br />{b.limited_by_hour}</div>}
                      {!b.is_full && b.capacity_configured === false && <div className="muted" style={{ fontSize: 12, lineHeight: 1.35 }}>Batch capacity only<br />Computers not set</div>}
                    </td>
                    <td>{manage ? <Switch on={b.is_active} label={`${b.name} active`} onChange={async (v) => {
                      try { await write(api(`/time-slots/${b.id}/${v ? 'activate' : 'deactivate'}`, { method: 'POST' })); }
                      catch (e) { toast('error', errText(e)); }
                    }} /> : b.is_active ? 'Yes' : 'No'}</td>
                    {manage && <td className="ta-r"><button className="btn btn-ghost btn-sm" onClick={() => setEdit(b)} aria-label={`Edit batch ${b.name}`}><Pencil /> Edit</button></td>}
                  </tr>
                ))}</tbody>
              </table>
            </div>
            <Pagination page={page} pages={pages} setPage={setPage} total={total} size={size} noun="batches" />
          </>
        )}
      </Panel>

      {edit && <BatchDrawer selected={edit} courseId={f.course} onClose={() => setEdit(null)} courses={courses ?? []} />}
      {seatsOpen && <SeatsDrawer onClose={() => { setSeatsOpen(false); reloadSeats(); }} />}
    </>
  );
}

function SeatPanels({ seats, courseName, admin, onSet }: { seats: SeatOverview | undefined; courseName?: string; admin: boolean; onSet: () => void }) {
  const b = seats?.batches;
  const t = seats?.totals;
  const otherKinds = b?.custom ? ` · ${b.custom} other` : '';
  const set = seats?.configured.hours_set ?? 0;
  const cards: { label: string; value: string | number; hint: string; alert?: boolean }[] = [
    { label: 'Active batches', value: b?.active ?? '—', hint: b ? `${b.single} single · ${b.double} double${otherKinds}` : '' },
    { label: 'Full batches', value: b?.full ?? '—', hint: 'Not offered at admission', alert: !!b?.full },
    { label: courseName ? `Students of ${courseName}` : 'Students holding a seat', value: seats?.students ?? '—', hint: 'Active students, each counted once' },
    { label: 'Free computer-hours', value: t?.hours_set ? t.left : seats ? 'Not set' : '—', alert: !!seats && !set,
      hint: t?.hours_set ? `${t.used} used of ${t.seats}, over ${t.hours_set} hour${t.hours_set === 1 ? '' : 's'}` : 'Computer capacity pending' },
  ];
  return (
    <>
      <div className="enq-cards" aria-label="Batch totals">
        {cards.map((c) => (
          <div key={c.label} className={`enq-card ${c.alert ? 'enq-card--danger has-work' : ''}`}><span>{c.label}</span><strong>{c.value}</strong><small>{c.hint}</small></div>
        ))}
      </div>
      <Panel className="batch-hours" title="Computers by hour" sub="Students of all courses and all days together in each hour, whichever course is chosen above. All batches of the hour share these computers.">
        {seats && !seats.configured.all_hours && (
          <div className={`callout ${set ? 'info' : 'warning'}`} style={{ marginBottom: 12 }}>{set ? <Info /> : <AlertTriangle />}
            <span><strong>Computer capacity {set ? `not set for ${seats.hours.length - set} hour${seats.hours.length - set === 1 ? '' : 's'}` : 'pending'}.</strong>{' '}
              In {set ? 'those hours' : 'every hour'} only each batch’s own capacity limits admissions; the free seats shown are not checked against the computers.{' '}
              {admin ? <button type="button" className="btn btn-ghost btn-sm" onClick={onSet}>Enter computers per hour</button> : 'The Admin enters the number of computers.'}</span>
          </div>
        )}
        <div className="hour-grid">
          {seats?.hours.map((h) => <HourTile key={h.hour} h={h} />) ?? <p className="muted">Loading seats…</p>}
        </div>
      </Panel>
    </>
  );
}

function HourTile({ h }: { h: HourSeats }) {
  const full = h.seats !== null && h.left === 0;
  return (
    <div className={`hour-tile ${full ? 'is-full' : ''}`}>
      <span>{h.label}</span>
      {h.seats === null ? <><strong>{h.used}</strong><small>student{h.used === 1 ? '' : 's'} · computers not set</small></> : (
        <>
          <strong>{full ? 'Full' : `${h.left} free`}</strong>
          <Progress value={h.seats ? (h.used / h.seats) * 100 : 100} tone={full ? 'danger' : h.left! <= 3 ? 'warning' : ''} />
          <small>{h.used} of {h.seats} used{h.over_by ? ` · ${h.over_by} over` : ''}</small>
        </>
      )}
    </div>
  );
}

const blankBatch = { name: '', course_id: '', course_subtype_id: '', start_time: '', end_time: '', days: 'Mon – Sat', faculty: '', capacity: '' as number | '' };

function BatchDrawer({ selected, courseId, onClose, courses }: { selected: TimeSlot | 'new'; courseId: string; onClose: () => void; courses: Course[] }) {
  const { toast } = useApp();
  const editing = selected !== 'new' ? selected : null;
  const { data: options, error: optionsError, reload: reloadOptions } = useQuery<AcademicOptions>('/academics/options');
  const [slot, setSlot] = useState(() => (editing ? {
    name: editing.name, course_id: String(editing.course_id), course_subtype_id: String(editing.course_subtype_id ?? ''), start_time: editing.start_time, end_time: editing.end_time,
    days: editing.days, faculty: editing.faculty ?? '', capacity: editing.capacity as number | '',
  } : { ...blankBatch, course_id: courses.some((c) => c.is_active && String(c.id) === courseId) ? courseId : '' }));
  const [kind, setKind] = useState<BatchKind>(editing?.kind ?? 'single');
  const [ownName, setOwnName] = useState(!!editing && editing.name !== editing.template); // a typed name is never replaced
  const [busy, setBusy] = useState(false);
  const [submitted, setSubmitted] = useState(false);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const { data: subtypes, error, loading, reload } = useQuery<Subtype[]>(slot.course_id ? `/courses/${slot.course_id}/subtypes` : null);
  const choices = subtypes?.filter((s) => s.is_active || s.id === editing?.course_subtype_id) ?? [];
  const set = <K extends keyof typeof blankBatch>(key: K, value: (typeof blankBatch)[K]) => { setSlot((x) => ({ ...x, [key]: value })); setErrors({}); };

  const setTimes = (start_time: string, end_time: string) => {
    const name = findTemplate(options?.batch_templates, start_time, end_time)?.name;
    setSlot((x) => ({ ...x, start_time, end_time, name: ownName ? x.name : name ?? '' }));
    setErrors({});
  };
  const changeKind = (k: BatchKind) => {
    setKind(k);
    if (k === 'custom') return; // keep the times, they can be typed now
    // the same start in the other length; 9-10 PM has no double batch, so there the timing is chosen again
    const t = options?.batch_templates.find((x) => x.kind === k && x.start_time === slot.start_time);
    setTimes(t?.start_time ?? '', t?.end_time ?? '');
  };

  const validTimes = validInstituteSlot(slot.start_time, slot.end_time);
  const capacity = Number(slot.capacity);
  const problems = {
    course_id: slot.course_id ? '' : 'Select a course',
    start_time: validTimes ? '' : kind === 'custom' ? 'Between 8:00 AM and 10:00 PM, and the end after the start' : 'Select a timing',
    name: slot.name.trim() ? '' : 'Enter a batch name',
    capacity: Number.isInteger(capacity) && capacity >= 1 && capacity <= 1000 ? '' : 'Enter a number from 1 to 1000',
    days: slot.days.trim() ? '' : 'Enter the days',
  };
  const err = (k: string) => errors[k] || (submitted ? problems[k as keyof typeof problems] : '') || '';
  const save = async (event: React.FormEvent) => {
    event.preventDefault();
    setSubmitted(true);
    if (Object.values(problems).some(Boolean) || busy) return;
    setBusy(true);
    const { course_id, course_subtype_id, ...details } = slot;
    const body = { ...details, course_subtype_id: course_subtype_id ? Number(course_subtype_id) : null };
    try {
      if (editing) await write(api(`/time-slots/${editing.id}`, { method: 'PATCH', body }));
      else await write(api('/time-slots', { method: 'POST', body: { ...body, course_id: Number(course_id) } }));
      toast('success', editing ? 'Batch updated' : 'Batch added', slot.name);
      onClose();
    } catch (e) {
      setErrors(fieldsOf(e));
      toast('error', errText(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Drawer open onClose={onClose} title={editing ? 'Edit batch' : 'Add batch'} sub={editing ? editing.course?.name : 'It can take students as soon as it is saved'}
      foot={<><button className="btn btn-secondary" onClick={onClose}>Cancel</button>
        <button type="submit" form="batch-form" className="btn btn-primary" disabled={busy}>{busy && <span className="spinner" />}Save batch</button></>}>
      <form id="batch-form" className="form-grid" onSubmit={save} noValidate>
        <Field label="Course" required htmlFor="b-course" error={err('course_id')}>
          <select id="b-course" className="select" value={slot.course_id} disabled={!!editing} onChange={(e) => { setSlot((x) => ({ ...x, course_id: e.target.value, course_subtype_id: '' })); setErrors({}); }}>
            <option value="">Select course</option>
            {courses.filter((c) => c.is_active || c.id === editing?.course_id).map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
          </select>
        </Field>
        <Field label="Sub-course" htmlFor="b-subtype" error={err('course_subtype_id')}
          hint={error ? <button type="button" className="btn btn-ghost btn-sm" onClick={reload}>Could not load sub-courses. Retry</button> : loading ? 'Loading…' : undefined}>
          <select id="b-subtype" className="select" value={slot.course_subtype_id} disabled={!slot.course_id || loading || !!error} onChange={(e) => set('course_subtype_id', e.target.value)}>
            <option value="">Whole course</option>
            {choices.map((s) => <option key={s.id} value={s.id}>{s.name}{s.is_active ? '' : ' (inactive)'}</option>)}
          </select>
        </Field>
        <Field label="Duration" className="span-2">
          <Segmented<BatchKind> block value={kind} onChange={changeKind} options={(Object.keys(KIND_LABEL) as BatchKind[]).map((value) => ({ value, label: KIND_LABEL[value] }))} />
        </Field>
        {kind === 'custom' ? (
          <>
            <Field label="Start" required htmlFor="b-start" error={err('start_time')}><input id="b-start" className="input" type="time" min="08:00" max="22:00" value={slot.start_time} onChange={(e) => setTimes(e.target.value, slot.end_time)} /></Field>
            <Field label="End" required htmlFor="b-end"><input id="b-end" className="input" type="time" min="08:00" max="22:00" value={slot.end_time} onChange={(e) => setTimes(slot.start_time, e.target.value)} /></Field>
          </>
        ) : (
          <Field label="Timing" required className="span-2" htmlFor="b-timing" error={err('start_time')}
            hint={optionsError ? <button type="button" className="btn btn-ghost btn-sm" onClick={reloadOptions}>Could not load timings. Retry</button>
              : validTimes ? `Starts and ends automatically: ${formatInstituteSlot(slot.start_time, slot.end_time)}` : undefined}>
            <select id="b-timing" className="select" value={validTimes ? `${slot.start_time}-${slot.end_time}` : ''} disabled={!options}
              onChange={(e) => { const [s = '', t = ''] = e.target.value.split('-'); setTimes(s, t); }}>
              <option value="">Select timing</option>
              {templatesByPart(options?.batch_templates, kind).map((g) => (
                <optgroup key={g.part} label={g.part}>{g.items.map((t) => <option key={t.name} value={`${t.start_time}-${t.end_time}`}>{t.timing}</option>)}</optgroup>
              ))}
            </select>
          </Field>
        )}
        {validTimes && <HourSeatsInfo hours={hoursOf(slot.start_time, slot.end_time)} />}
        <Field label="Batch name" required className="span-2" htmlFor="b-name" error={err('name')}>
          <input id="b-name" className="input" maxLength={120} value={slot.name} onChange={(e) => { setOwnName(!!e.target.value); set('name', e.target.value); }} />
        </Field>
        <Field label="Batch capacity" required htmlFor="b-capacity" error={err('capacity')} hint="Most students in this batch">
          <input id="b-capacity" className="input" type="number" min="1" max="1000" value={slot.capacity} onChange={(e) => set('capacity', e.target.value === '' ? '' : Number(e.target.value))} />
        </Field>
        <Field label="Days" required htmlFor="b-days" error={err('days')}><input id="b-days" className="input" maxLength={100} value={slot.days} onChange={(e) => set('days', e.target.value)} /></Field>
        <Field label="Faculty" className="span-2" htmlFor="b-faculty" error={err('faculty')}><input id="b-faculty" className="input" value={slot.faculty} onChange={(e) => set('faculty', e.target.value)} /></Field>
      </form>
    </Drawer>
  );
}

/** Seats already shared with other batches in the hours of the chosen timing. */
function HourSeatsInfo({ hours }: { hours: number[] }) {
  const { data: all } = useQuery<SeatOverview>('/seats', {});
  if (!all) return null;
  const text = (h?: HourSeats) => (!h ? '' : h.seats === null ? `${h.used} student${h.used === 1 ? '' : 's'}, computers not set` : `${h.left} of ${h.seats} computers free`);
  return (
    <div className="summary-box span-2">
      <div className="muted" style={{ fontSize: 12 }}>Computers in these hours, all courses together</div>
      {hours.map((hour) => {
        const h = all.hours.find((x) => x.hour === hour);
        return <div className="kv" key={hour}><span>{h?.label}</span><strong>{text(h)}</strong></div>;
      })}
    </div>
  );
}

/** Admin only: the institute's computers in each hour, shared by every course and day. */
function SeatsDrawer({ onClose }: { onClose: () => void }) {
  const { toast } = useApp();
  const { data: loaded, error, reload } = useQuery<SeatOverview>('/seats', {});
  const [values, setValues] = useState<Record<number, string>>({});
  const [all, setAll] = useState('');
  const [busy, setBusy] = useState(false);
  useEffect(() => { if (loaded) setValues(Object.fromEntries(loaded.hours.map((h) => [h.hour, h.seats === null ? '' : String(h.seats)]))); }, [loaded]);
  const bad = (v: string) => v !== '' && !(/^\d{1,4}$/.test(v) && Number(v) <= 1000);
  const invalid = Object.values(values).some(bad);
  const below = loaded?.hours.filter((h) => values[h.hour] && !bad(values[h.hour]) && Number(values[h.hour]) < h.used) ?? [];
  const save = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!loaded || invalid || busy) return;
    setBusy(true);
    try {
      await write(api('/seats', { method: 'PUT', body: { hours: loaded.hours.map((h) => ({ hour: h.hour, seats: values[h.hour] ? Number(values[h.hour]) : null })) } }));
      toast('success', 'Computers per hour saved');
      onClose();
    } catch (x) {
      toast('error', errText(x));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Drawer open onClose={onClose} title="Computers per hour" sub="One pool for the whole institute: every course and every day share it"
      foot={<><button className="btn btn-secondary" onClick={onClose}>Cancel</button>
        <button type="submit" form="seats-form" className="btn btn-primary" disabled={!loaded || invalid || busy}>{busy && <span className="spinner" />}Save</button></>}>
      <form id="seats-form" className="stack" onSubmit={save}>
        <p className="muted" style={{ margin: 0 }}>Enter the computers students can use in each hour. A batch takes no new student when an hour it uses is full.</p>
        {error ? <LoadError error={error} retry={reload} /> : !loaded ? <p className="muted">Loading seats…</p> : (
          <>
            <div className="row">
              <input className="input num" style={{ width: 110 }} inputMode="numeric" placeholder="Computers" aria-label="Computers for every hour" value={all} onChange={(e) => setAll(e.target.value.trim())} />
              <button type="button" className="btn btn-secondary" disabled={!all || bad(all)} onClick={() => setValues(Object.fromEntries(loaded.hours.map((h) => [h.hour, all])))}>Use for every hour</button>
            </div>
            <div className="seat-rows">
              {loaded.hours.map((h) => (
                <label key={h.hour}>
                  <span>{h.label}</span>
                  <small className="muted">{h.used} used</small>
                  <input className={`input num ${bad(values[h.hour] ?? '') ? 'has-error' : ''}`} inputMode="numeric" placeholder="Not set" aria-label={`Computers ${h.label}`} value={values[h.hour] ?? ''} onChange={(e) => setValues((x) => ({ ...x, [h.hour]: e.target.value.trim() }))} />
                </label>
              ))}
            </div>
            {invalid && <p className="field__error" role="alert">Enter whole numbers from 0 to 1000. An empty box means not set: only batch capacities count in that hour.</p>}
            {!!below.length && <div className="callout warning"><AlertTriangle /> <span>Fewer computers than students in {below.map((h) => h.label).join(', ')}. Nobody is moved, but these hours take no new student.</span></div>}
          </>
        )}
      </form>
    </Drawer>
  );
}
