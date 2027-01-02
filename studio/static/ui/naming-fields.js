// Shared date/time/seq formatting, validation, and preview-error helpers for inbox naming forms.

export const PREVIEW_FAILED_TEXT = '名字没算出来，再改一下试试';

export function formatIsoDate(raw) {
  const s = String(raw ?? '').trim();
  if (!s) return '';
  if (/^\d{4}-\d{2}-\d{2}$/.test(s)) return s;
  const digits = s.replace(/\D/g, '');
  if (digits.length === 8) return `${digits.slice(0, 4)}-${digits.slice(4, 6)}-${digits.slice(6, 8)}`;
  return s;
}

export function validateDateInput(raw) {
  const s = String(raw ?? '').trim();
  if (!s) return '';
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(s);
  if (!m) return '写成 2026-05-15 这样';
  const y = Number(m[1]), mo = Number(m[2]), d = Number(m[3]);
  const dt = new Date(Date.UTC(y, mo - 1, d));
  if (dt.getUTCFullYear() !== y || dt.getUTCMonth() + 1 !== mo || dt.getUTCDate() !== d) {
    return '这个拍摄日期不存在';
  }
  return '';
}

export function validateTimeInput(raw) {
  const s = String(raw ?? '').trim();
  if (!s) return '';
  const m = /^(\d{2}):(\d{2})$/.exec(s);
  if (!m) return '写成 08:30 这样';
  const h = Number(m[1]), mi = Number(m[2]);
  if (h < 0 || h > 23 || mi < 0 || mi > 59) return '这个拍摄时间不存在';
  return '';
}

export function validateSeqInput(raw) {
  const s = String(raw ?? '').trim();
  if (!s) return '';
  if (!/^\d+$/.test(s)) return '序号请填 1 到 999 的整数';
  const n = Number(s);
  if (n < 1 || n > 999) return '序号要在 1 到 999 之间';
  return '';
}

export function formatAppliedFieldValue(subKey, rawValue) {
  const s = String(rawValue ?? '').trim();
  if (subKey === 'date' || subKey === 'time') return s || null;
  if (subKey === 'seq') return s ? Number(s) : null;
  return s;
}

export function isAbortedError(err, signal) {
  if (signal?.aborted) return true;
  if (!err || typeof err !== 'object') return false;
  return err.name === 'AbortError' || err.code === 'aborted' || err.state === 'cancelled';
}
