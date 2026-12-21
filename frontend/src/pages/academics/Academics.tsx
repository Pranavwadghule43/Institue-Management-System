import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { AlertTriangle, BookOpen, Pencil, Plus, Search, Trash2 } from 'lucide-react';
import { errText, useApp } from '../../app/AppContext';
import { Confirm, Drawer, Empty, Field, LoadError, Menu, MoneyInput, PageHeader, SkeletonRows, Switch } from '../../components/ui';
import { ApiError, api, useQuery, write } from '../../api/client';
import type { AcademicOptions, Course, Subtype } from '../../api/types';
import { money, n } from '../../lib/format';
import { durationOptions, months } from '../../lib/batches';

const blankCourse = { name: '', duration_months: '' as number | '', fee: '' as number | '', description: '' };

export function Courses() {
  const { can, toast } = useApp();
  const [edit, setEdit] = useState<Course | 'new' | null>(null);
  const [del, setDel] = useState<Course | null>(null);
  const [subCourse, setSubCourse] = useState<Course | null>(null);
  const [q, setQ] = useState('');
  const [status, setStatus] = useState('');
  const { data: courses, error, loading, reload } = useQuery<Course[]>('/courses');
  const rows = courses?.filter((c) => (!status || c.is_active === (status === 'active')) &&
    [c.name, c.description, ...(c.subtypes ?? []).map((s) => s.name)].join(' ').toLowerCase().includes(q.trim().toLowerCase())) ?? [];

  const toggle = async (c: Course, v: boolean) => {
    try {
      await write(api(`/courses/${c.id}/${v ? 'activate' : 'deactivate'}`, { method: 'POST' }));
      toast('success', v ? 'Course activated' : 'Course deactivated', v ? `${c.name} is available for admissions` : `${c.name} is hidden from new admissions; existing students are unaffected`);
    } catch (e) {
      toast('error', errText(e));
    }
  };

  return (
    <>
      <PageHeader
        title="Courses"
        sub="Fees set here are copied to each enrolment — editing a course never changes existing students’ fees."
        crumbs={[['Academics'], ['Courses']]}
        actions={<button className="btn btn-primary" onClick={() => setEdit('new')}><Plus /> Add course</button>}
      />
      <section className="panel">
        {error ? <LoadError error={error} retry={reload} /> : loading ? <SkeletonRows rows={5} cols={6} /> : !courses!.length ? (
          <Empty icon={<BookOpen />} title="No courses yet" body="Add the first course to start taking admissions." action={<button className="btn btn-primary" onClick={() => setEdit('new')}><Plus /> Add course</button>} />
        ) : (
          <>
          <div className="table-toolbar">
            <div className="input-group"><Search /><input className="input" placeholder="Course or sub-course" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Search courses" /></div>
            <select className="select" value={status} onChange={(e) => setStatus(e.target.value)} aria-label="Status">
              <option value="">Active and inactive</option><option value="active">Active</option><option value="inactive">Inactive</option>
            </select>
          </div>
          {!rows.length ? <Empty icon={<BookOpen />} title="No course matches" body="Change the search or the status." /> : <div className="table-wrap">
            <table className="table">
              <thead>
                <tr>
                  <th>Course</th>
                  <th>Sub-courses</th>
                  <th>Duration</th>
                  <th className="ta-r">Fee</th>
                  <th className="ta-r">Students</th>
                  <th className="ta-r">Batches</th>
                  <th>Active</th>
                  <th className="ta-r" />
                </tr>
              </thead>
              <tbody>
                {rows.map((c) => (
                  <tr key={c.id} style={!c.is_active ? { opacity: 0.6 } : undefined}>
                    <td>
                      <div className="row">
                        <span className="feed-item__ico" style={{ background: 'var(--primary-50)', color: 'var(--primary-600)' }}><BookOpen /></span>
                        <div style={{ whiteSpace: 'normal', maxWidth: 420 }}>
                          <div style={{ fontWeight: 600 }}>{c.name}</div>
                          <div className="muted" style={{ fontSize: 12 }}>{c.description}</div>
                        </div>
                      </div>
                    </td>
                    <td style={{ whiteSpace: 'normal' }}>
                      {c.subtypes?.map((s) => <span className="tag" key={s.id} style={{ marginRight: 4 }}>{s.name}{s.fee !== null && <span className="muted"> · {money(s.fee)}</span>}</span>)}
                      <button className="btn btn-ghost btn-sm" onClick={() => setSubCourse(c)}><Plus /> Manage</button>
                    </td>
                    <td>{months(c.duration_months)}</td>
                    <td className="ta-r num" style={{ fontWeight: 700 }}>{money(c.fee)}</td>
                    <td className="ta-r num"><Link to={`/students?course=${c.id}`}>{c.active_students}</Link></td>
                    <td className="ta-r num"><Link to={`/academics/batches?course=${c.id}`}>{c.time_slots}</Link></td>
                    <td><Switch on={c.is_active} label={`${c.name} active`} onChange={(v) => toggle(c, v)} /></td>
                    <td className="ta-r">
                      <Menu>
                        <button className="menu__item" onClick={() => setEdit(c)}><Pencil /> Edit course</button>
                        <div className="menu__sep" />
                        <button className="menu__item danger" onClick={() => setDel(c)}><Trash2 /> Delete course</button>
                      </Menu>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>}
          </>
        )}
      </section>

      <SubtypeDrawer course={subCourse} canManage={can('courses.manage')} onClose={() => setSubCourse(null)} />
      {edit && <CourseDrawer course={edit} courses={courses ?? []} onClose={() => setEdit(null)} />}

      <Confirm
        open={!!del}
        onClose={() => setDel(null)}
        tone="danger"
        icon={<Trash2 />}
        title="Delete this course?"
        body={del && del.active_students ? 'This course has enrolled students, so it can only be deactivated.' : 'Only a course without students and enquiries can be deleted. Otherwise deactivate it: it stays in the history but takes no new admission.'}
        confirmLabel={del && del.active_students ? 'Deactivate instead' : 'Delete course'}
        onConfirm={async () => {
          const c = del!;
          try {
            if (c.active_students) await write(api(`/courses/${c.id}/deactivate`, { method: 'POST' }));
            else await write(api(`/courses/${c.id}`, { method: 'DELETE' }));
            toast('success', c.active_students ? 'Course deactivated' : 'Course deleted', c.name);
          } catch (e) {
            toast('error', errText(e));
          }
          setDel(null);
        }}
      />
    </>
  );
}

/** The client's course names, or any other name. Names that are already used are shown but can't be chosen again. */
function NameFields({ id, label, value, onChange, taken, error, maxLength }: {
  id: string; label: string; value: string; onChange: (v: string) => void; taken: string[]; error?: string; maxLength: number;
}) {
  const { data } = useQuery<AcademicOptions>('/academics/options');
  const names = data?.course_names ?? [];
  const [custom, setCustom] = useState(!!value);
  const own = custom && !names.includes(value);
  const used = new Set(taken.map((t) => t.toLowerCase()));
  return (
    <>
      <Field label={label} required className="span-2" htmlFor={id} error={own ? undefined : error}>
        <select id={id} className="select" value={own ? 'custom' : value} onChange={(e) => {
          const isCustom = e.target.value === 'custom';
          setCustom(isCustom);
          onChange(isCustom ? '' : e.target.value);
        }}>
          <option value="">Select a name</option>
          {names.map((x) => <option key={x} value={x} disabled={used.has(x.toLowerCase())}>{x}{used.has(x.toLowerCase()) ? ' (already added)' : ''}</option>)}
          <option value="custom">Custom Course</option>
        </select>
      </Field>
      {own && (
        <Field label="Custom name" required className="span-2" htmlFor={`${id}-own`} error={error}>
          <input id={`${id}-own`} className="input" maxLength={maxLength} value={value} onChange={(e) => onChange(e.target.value)} />
        </Field>
      )}
    </>
  );
}

function CourseDrawer({ course, courses, onClose }: { course: Course | 'new'; courses: Course[]; onClose: () => void }) {
  const { toast } = useApp();
  const current = course === 'new' ? null : course;
  const [form, setForm] = useState(current
    ? { name: current.name, duration_months: current.duration_months ?? ('' as const), fee: n(current.fee) as number | '', description: current.description ?? '' } : blankCourse);
  const [submitted, setSubmitted] = useState(false);
  const [busy, setBusy] = useState(false);
  const [serverErrors, setServerErrors] = useState<Record<string, string>>({});
  const [similar, setSimilar] = useState<string[]>([]);
  const errs = { name: !form.name.trim() ? 'Course name is required' : '', duration: !form.duration_months ? 'Select the duration' : '', fee: form.fee === '' ? 'Enter the course fee' : '' };
  const save = async (confirmSimilar = false) => {
    setSubmitted(true);
    if (errs.name || errs.duration || errs.fee) return;
    setBusy(true);
    setServerErrors({});
    setSimilar([]);
    try {
      const body = { ...form, name: form.name.trim(), fee: String(form.fee), confirm_similar: confirmSimilar };
      if (current) await write(api(`/courses/${current.id}`, { method: 'PATCH', body }));
      else await write(api('/courses', { method: 'POST', body }));
      toast('success', current ? 'Course updated' : 'Course added', form.name);
      onClose();
    } catch (e) {
      if (e instanceof ApiError && e.code === 'COURSE_NAME_SIMILAR') setSimilar((e.details?.similar as string[]) ?? []);
      else {
        setServerErrors((e as { fields?: Record<string, string> }).fields ?? {});
        toast('error', errText(e));
      }
    } finally {
      setBusy(false);
    }
  };
  return (
    <Drawer open onClose={onClose} title={current ? 'Edit course' : 'Add course'} sub={current ? 'Fee and duration changes apply to new admissions only' : 'Visible in admissions once saved'}
      foot={<><button className="btn btn-secondary" onClick={onClose}>Cancel</button><button className="btn btn-primary" disabled={busy} onClick={() => save()}>{busy && <span className="spinner" />}Save course</button></>}>
      <div className="form-grid">
        <NameFields id="cn" label="Course name" maxLength={160} value={form.name} taken={courses.filter((c) => c.id !== current?.id).map((c) => c.name)}
          onChange={(name) => { setForm((x) => ({ ...x, name })); setSimilar([]); setServerErrors({}); }} error={serverErrors.name || (submitted ? errs.name : '')} />
        {!!similar.length && (
          <div className="callout warning span-2" role="alert">
            <AlertTriangle />
            <div>
              This name is very close to <strong>{similar.join(', ')}</strong>. Correct it if it is the same course.
              <div style={{ marginTop: 8 }}><button type="button" className="btn btn-secondary btn-sm" disabled={busy} onClick={() => save(true)}>It is a different course, save it</button></div>
            </div>
          </div>
        )}
        <Field label="Duration" required htmlFor="cd" error={submitted ? errs.duration : ''}>
          <select id="cd" className="select" value={form.duration_months} onChange={(e) => setForm({ ...form, duration_months: e.target.value ? Number(e.target.value) : '' })}>
            <option value="">Select duration</option>
            {durationOptions(current?.duration_months).map((m) => <option key={m} value={m}>{months(m)}</option>)}
          </select>
        </Field>
        <Field label="Course fee" required error={serverErrors.fee || (submitted ? errs.fee : '')} htmlFor="cfee">
          <MoneyInput id="cfee" value={form.fee} onChange={(v) => setForm({ ...form, fee: v })} />
        </Field>
        <Field label="Description" className="span-2" htmlFor="cdesc">
          <textarea id="cdesc" className="textarea" value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} />
        </Field>
      </div>
    </Drawer>
  );
}

function SubtypeDrawer({ course, canManage, onClose }: { course: Course | null; canManage: boolean; onClose: () => void }) {
  const { toast } = useApp();
  const [editing, setEditing] = useState<Subtype | 'new' | null>(null);
  const [name, setName] = useState('');
  const [fee, setFee] = useState('');
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const { data: subtypes, error, loading, reload } = useQuery<Subtype[]>(course ? `/courses/${course.id}/subtypes` : null);
  useEffect(() => { setEditing(null); }, [course?.id]);

  const openForm = (value: Subtype | 'new') => {
    setEditing(value);
    setName(value === 'new' ? '' : value.name);
    setFee(value === 'new' ? '' : value.fee ?? '');
    setErrors({});
  };
  const save = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!course || !editing || busy) return;
    const cleanedFee = fee.trim();
    const invalid: Record<string, string> = {};
    if (!name.trim()) invalid.name = 'Enter a sub-course name.';
    if (cleanedFee && !/^\d{1,10}(?:\.\d{1,2})?$/.test(cleanedFee)) {
      invalid.fee = 'Enter a non-negative amount with up to 10 digits and 2 decimal places.';
    }
    setErrors(invalid);
    if (Object.keys(invalid).length) return;
    setBusy(true);
    try {
      const path = editing === 'new' ? `/courses/${course.id}/subtypes` : `/course-subtypes/${editing.id}`;
      await write(api(path, { method: editing === 'new' ? 'POST' : 'PATCH', body: { name: name.trim(), fee: cleanedFee || null } }));
      toast('success', editing === 'new' ? 'Sub-course added' : 'Sub-course updated');
      setEditing(null);
    } catch (e) {
      setErrors((e as { fields?: Record<string, string> }).fields ?? {});
      toast('error', errText(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Drawer open={!!course} onClose={onClose}
      title={editing === 'new' ? 'Add sub-course' : editing ? 'Edit sub-course' : 'Sub-courses'}
      sub={course?.name ?? ''}
      foot={editing ? <>
        <button className="btn btn-secondary" disabled={busy} onClick={() => setEditing(null)}>Cancel</button>
        <button type="submit" form="course-subtype-form" className="btn btn-primary" disabled={busy}>Save sub-course</button>
      </> : <button className="btn btn-secondary" onClick={onClose}>Done</button>}>
      {editing ? (
        <form id="course-subtype-form" className="stack" onSubmit={save}>
          <Field label="Parent course" htmlFor="sub-course"><input id="sub-course" className="input" value={course?.name ?? ''} readOnly /></Field>
          <NameFields id="sub-name" label="Sub-course name" maxLength={150} value={name} error={errors.name}
            taken={subtypes?.filter((s) => editing === 'new' || s.id !== editing.id).map((s) => s.name) ?? []} onChange={(v) => { setName(v); setErrors({}); }} />
          <Field label="Sub-course fee (₹)" htmlFor="sub-fee" error={errors.fee} hint="Leave blank when the course fee applies.">
            <input id="sub-fee" className="input num" inputMode="decimal" value={fee} onChange={(e) => setFee(e.target.value)} />
          </Field>
        </form>
      ) : (
        <div className="stack">
          {error ? <LoadError error={error} retry={reload} /> : loading ? <p className="muted">Loading sub-courses…</p> :
            subtypes?.length === 0 ? <p className="muted">This course has no sub-courses.</p> : subtypes?.map((s) => (
              <div className="row-between" key={s.id}>
                <div><strong>{s.name}</strong> {!s.is_active && <span className="muted">(inactive)</span>}
                  <div className="muted">{s.fee == null ? 'Fee not set' : money(s.fee)}</div>
                </div>
                {canManage && <div className="row">
                  <button className="btn btn-ghost btn-sm" onClick={() => openForm(s)} aria-label={`Edit sub-course ${s.name}`}><Pencil /> Edit</button>
                  <button className="btn btn-ghost btn-sm" onClick={() => write(api(`/course-subtypes/${s.id}/${s.is_active ? 'deactivate' : 'activate'}`, { method: 'POST' })).catch((e) => toast('error', errText(e)))}>
                    {s.is_active ? 'Deactivate' : 'Activate'}
                  </button>
                </div>}
              </div>
            ))}
          {canManage && <button className="btn btn-primary" onClick={() => openForm('new')}><Plus /> Add sub-course</button>}
        </div>
      )}
    </Drawer>
  );
}
