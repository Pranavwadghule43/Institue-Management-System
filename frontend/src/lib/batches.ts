/* Module 04: course and batch form rules without any screen code, so they can be tested. The API checks everything again. */
import type { BatchTemplate, DayPart, TimeSlot } from '../api/types';

/** 1 to 12 months, 18 as before, and whatever an existing course already has. */
export const durationOptions = (current?: number | null): number[] =>
  [...new Set([...Array.from({ length: 12 }, (_, i) => i + 1), 18, ...(current ? [current] : [])])].sort((a, b) => a - b);

export const months = (m: number | null | undefined) => (m ? `${m} month${m === 1 ? '' : 's'}` : '—');

export const DAY_PARTS: DayPart[] = ['Morning', 'Afternoon', 'Evening', 'Night'];
export const KIND_LABEL = { single: 'Single hour', double: 'Double hour', custom: 'Other timing' } as const;
export type BatchKind = keyof typeof KIND_LABEL;

/** Every hour of the day the timing touches; 8:00-9:30 touches two. Same rule as hours_of() in the API. */
export function hoursOf(start: string, end: string): number[] {
  const [from] = start.split(':').map(Number);
  const [hour, minute] = end.split(':').map(Number);
  return Array.from({ length: Math.max(0, hour + (minute ? 1 : 0) - from) }, (_, i) => from + i);
}

export const templatesByPart = (templates: BatchTemplate[] | undefined, kind: BatchKind) =>
  DAY_PARTS.map((part) => ({ part, items: (templates ?? []).filter((t) => t.kind === kind && t.category === part) })).filter((g) => g.items.length);

export const findTemplate = (templates: BatchTemplate[] | undefined, start: string, end: string) =>
  templates?.find((t) => t.start_time === start && t.end_time === end);

export interface BatchFilters { q: string; course: string; kind: '' | BatchKind; part: '' | DayPart; status: 'current' | 'active' | 'inactive' | 'ended' | 'all'; seats: '' | 'free' | 'full' }
export const NO_FILTERS: BatchFilters = { q: '', course: '', kind: '', part: '', status: 'current', seats: '' };

export function filterBatches(slots: TimeSlot[], f: BatchFilters): TimeSlot[] {
  const words = f.q.trim().toLowerCase().split(/\s+/).filter(Boolean);
  return slots.filter((b) => {
    const ended = b.status === 'Completed';
    const text = [b.name, b.course?.name, b.course_subtype?.name, b.timing, b.days, b.faculty].filter(Boolean).join(' ').toLowerCase();
    return (!f.course || String(b.course_id) === f.course) && (!f.kind || b.kind === f.kind) && (!f.part || b.category === f.part) &&
      (f.status === 'all' || (f.status === 'ended' ? ended : !ended && (f.status === 'current' || b.is_active === (f.status === 'active')))) &&
      (!f.seats || (f.seats === 'full') === !!b.is_full) && words.every((w) => text.includes(w));
  });
}

/** Without the institute's computers for every hour, the number is only what the batch capacity allows; it says so. */
export const seatsText = (b: Pick<TimeSlot, 'is_full' | 'seats_left' | 'capacity_configured'>) =>
  b.is_full ? 'Full' : `${b.seats_left} seat${b.seats_left === 1 ? '' : 's'} free${b.capacity_configured === false ? ' in batch · computers not set' : ''}`;

/** Batches of one course for a select box, full ones included so that they can be shown as full. */
export const groupByKind = (slots: TimeSlot[] | undefined) =>
  (Object.keys(KIND_LABEL) as BatchKind[]).map((kind) => ({ label: KIND_LABEL[kind], items: (slots ?? []).filter((s) => s.kind === kind) })).filter((g) => g.items.length);

/** The batch to use: the chosen one, or the only one there is. Never a full one. */
export function pickBatch(eligible: TimeSlot[] | undefined, chosenId: string): TimeSlot | null {
  const b = eligible?.find((s) => String(s.id) === chosenId) ?? (eligible?.length === 1 ? eligible[0] : null);
  return b && !b.is_full ? b : null;
}
