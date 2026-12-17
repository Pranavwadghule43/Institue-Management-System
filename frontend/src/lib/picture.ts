/* Pictures chosen on this device (message templates, student photos). The API checks them again and has the last word. */

export const PICTURE_TYPES = 'image/jpeg,image/png,image/webp';
export const PHOTO_MAX_MB = 8; // the file as chosen; what is sent is redrawn and far smaller
export const PHOTO_SIDE = 800;

/** '' when the file can be used as a student photo, otherwise the message to show. */
export function photoProblem(file: { type: string; size: number }): string {
  if (!PICTURE_TYPES.split(',').includes(file.type)) return 'Choose a JPG, PNG or WebP photo.';
  if (file.size > PHOTO_MAX_MB * 1024 * 1024) return `Choose a photo smaller than ${PHOTO_MAX_MB} MB.`;
  return '';
}

/** Redraws the picture: smaller, upright, and without the hidden data of the camera (place, device). */
export async function preparePicture(file: File, maxSide = 1600): Promise<File> {
  if (!PICTURE_TYPES.split(',').includes(file.type)) throw new Error('Choose a JPG, PNG or WebP picture.');
  const img = await createImageBitmap(file).catch(() => { throw new Error('This picture can’t be read.'); });
  const scale = Math.min(1, maxSide / Math.max(img.width, img.height));
  const c = Object.assign(document.createElement('canvas'), { width: Math.round(img.width * scale), height: Math.round(img.height * scale) });
  const g = c.getContext('2d')!;
  g.fillStyle = '#fff';
  g.fillRect(0, 0, c.width, c.height);
  g.drawImage(img, 0, 0, c.width, c.height);
  const blob = await new Promise<Blob | null>((r) => c.toBlob(r, 'image/jpeg', 0.88));
  if (!blob) throw new Error('This picture can’t be read.');
  return new File([blob], `${file.name.replace(/\.[^.]+$/, '') || 'picture'}.jpg`, { type: 'image/jpeg' });
}
