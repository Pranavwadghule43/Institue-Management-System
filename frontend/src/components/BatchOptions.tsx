import type { TimeSlot } from '../api/types';
import { groupByKind, seatsText } from '../lib/batches';

/** Options of a batch select box: grouped, with timing and free seats. A full batch is shown but can't be chosen. */
export function BatchOptions({ slots }: { slots: TimeSlot[] | undefined }) {
  return (
    <>
      {groupByKind(slots).map((g) => (
        <optgroup key={g.label} label={g.label}>
          {g.items.map((b) => (
            <option key={b.id} value={b.id} disabled={b.is_full}>
              {b.timing} · {seatsText(b)} · {b.name}{b.course_subtype ? ` · ${b.course_subtype.name}` : ''}
            </option>
          ))}
        </optgroup>
      ))}
    </>
  );
}
