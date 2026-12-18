export class ApiFailure extends Error {
  code: string;
  details?: any;
  constructor(code: string, message: string, details?: any) {
    super(message);
    this.code = code;
    this.details = details;
  }
}

export async function api(path: string, opts: any = {}) {
  const headers: Record<string, string> = { ...(opts.headers || {}) };
  let body = opts.body;
  if (body !== undefined && !(body instanceof FormData) && typeof body !== 'string') {
    headers['Content-Type'] = 'application/json';
    body = JSON.stringify(body);
  }
  const res = await fetch(path, { credentials: 'include', ...opts, headers, body });
  const ct = res.headers.get('content-type') || '';
  const data = ct.includes('application/json') ? await res.json() : await res.text();
  if (!res.ok) {
    const e = data && typeof data === 'object' && data.error
      ? data.error : { code: 'HTTP_' + res.status, message: String(data) };
    throw new ApiFailure(e.code, e.message, e.details);
  }
  return data;
}

export const get = (p: string) => api(p);
export const post = (p: string, b?: any) => api(p, { method: 'POST', body: b ?? {} });
export const put = (p: string, b: any) => api(p, { method: 'PUT', body: b });
export const patch = (p: string, b: any) => api(p, { method: 'PATCH', body: b });
export const del = (p: string) => api(p, { method: 'DELETE' });

export async function download(path: string, filename: string) {
  const res = await fetch(path, { credentials: 'include' });
  if (!res.ok) {
    let msg = 'Ошибка скачивания';
    try { const d = await res.json(); msg = d?.error?.message || msg; } catch {}
    throw new Error(msg);
  }
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}
