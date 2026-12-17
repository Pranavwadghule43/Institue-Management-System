// Module 03: optional student photo. It is behind sign-in, so it is fetched with the token and shown from memory.
import { useEffect, useRef, useState } from 'react';
import { Camera, Trash2 } from 'lucide-react';
import { apiBlob } from '../api/client';
import { PHOTO_MAX_MB, PHOTO_SIDE, PICTURE_TYPES, photoProblem, preparePicture } from '../lib/picture';
import { Avatar } from './ui';

export interface PickedPhoto { file: File; url: string }

export function useStudentPhoto(code: string, version: number | null): string | undefined {
  const [pic, setPic] = useState<{ key: string; url: string }>();
  const key = version ? `${code}/${version}` : '';
  useEffect(() => {
    if (!key) return;
    let live = true;
    let url = '';
    apiBlob(`/students/${code}/photo`).then((blob) => {
      if (!live) return;
      url = URL.createObjectURL(blob);
      setPic({ key, url });
    }).catch(() => {}); // the initials stay
    return () => {
      live = false;
      if (url) URL.revokeObjectURL(url);
    };
  }, [code, key]);
  return key && pic?.key === key ? pic.url : undefined;
}

export function StudentPhoto({ code, name, version }: { code: string; name: string; version: number | null }) {
  const url = useStudentPhoto(code, version);
  return url ? <img className="avatar xl student-photo" src={url} alt={`Photo of ${name}`} /> : <Avatar name={name} size="xl" />;
}

/** Choose, preview, replace or remove. Nothing is sent before the form is saved. */
export function PhotoPicker({ url, name, onChange, error }: { url?: string; name: string; onChange: (p: PickedPhoto | null) => void; error?: string }) {
  const input = useRef<HTMLInputElement>(null);
  const [problem, setProblem] = useState('');
  const [busy, setBusy] = useState(false);
  const pick = async (file?: File) => {
    if (input.current) input.current.value = ''; // the same file can be chosen again
    if (!file) return;
    const wrong = photoProblem(file);
    setProblem(wrong);
    if (wrong) return;
    setBusy(true);
    try {
      const ready = await preparePicture(file, PHOTO_SIDE);
      onChange({ file: ready, url: URL.createObjectURL(ready) });
    } catch (e) {
      setProblem((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const shown = problem || error;
  return (
    <div className={`field span-2 photo-picker ${shown ? 'has-error' : ''}`}>
      <span className="field__label">Student photo <span className="muted" style={{ fontWeight: 400 }}>— optional</span></span>
      <div className="row" style={{ gap: 14 }}>
        {url ? <img className="avatar xl student-photo" src={url} alt="Photo preview" /> : name.trim() ? <Avatar name={name} size="xl" /> : <span className="avatar xl" style={{ background: 'var(--surface-3)' }} />}
        <div className="stack" style={{ gap: 6 }}>
          <div className="row" style={{ gap: 8 }}>
            <button type="button" className="btn btn-secondary btn-sm" disabled={busy} onClick={() => input.current?.click()}>
              {busy ? <span className="spinner" /> : <Camera />} {url ? 'Replace photo' : 'Choose photo'}
            </button>
            {url && <button type="button" className="btn btn-ghost btn-sm" onClick={() => { setProblem(''); onChange(null); }}><Trash2 /> Remove</button>}
          </div>
          {shown ? <span className="field__error" role="alert">{shown}</span> : <span className="field__hint">JPG, PNG or WebP, up to {PHOTO_MAX_MB} MB. Only signed-in staff can see it.</span>}
        </div>
      </div>
      <input ref={input} type="file" accept={PICTURE_TYPES} hidden aria-label="Student photo" onChange={(e) => pick(e.target.files?.[0])} />
    </div>
  );
}
