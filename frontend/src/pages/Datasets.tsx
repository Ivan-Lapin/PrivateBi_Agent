import React, { useEffect, useState } from 'react';
import { del, get, patch, post } from '../api';

const TYPES = ['text', 'integer', 'number', 'boolean', 'date', 'timestamp'];

export default function Datasets({ perms }: { perms: string[] }) {
  const canManage = perms.includes('import_datasets');
  const [list, setList] = useState<any[]>([]);
  const [up, setUp] = useState<any | null>(null);
  const [header, setHeader] = useState(true);
  const [sheet, setSheet] = useState('');
  const [preview, setPreview] = useState<any | null>(null);
  const [cols, setCols] = useState<any[]>([]);
  const [name, setName] = useState('');
  const [checkedSheets, setCheckedSheets] = useState<string[]>([]);
  const [results, setResults] = useState<any[] | null>(null);
  const [detail, setDetail] = useState<any | null>(null);
  const [sample, setSample] = useState<any | null>(null);
  const [err, setErr] = useState('');
  const [busy, setBusy] = useState(false);

  async function load() { try { setList(await get('/api/datasets')); } catch (e: any) { setErr(e.message); } }
  useEffect(() => { load(); }, []);

  const stem = (fn: string) => fn.replace(/\.[^.]+$/, '');

  async function loadPreview(uid: string, sh: string, hd: boolean) {
    try {
      const qs = new URLSearchParams();
      if (sh) qs.set('sheet', sh);
      qs.set('header', String(hd));
      const p = await get(`/api/imports/${uid}/preview?${qs.toString()}`);
      setPreview(p);
      setCols((p.columns || []).map((c: any) => ({ source: c.source_name, name: c.name, type: c.inferred_type, inferred: c.inferred_type, on: true })));
    } catch (e: any) { setPreview(null); setErr(e.message); }
  }

  async function onFile(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files && e.target.files[0];
    if (!file) return;
    setErr(''); setUp(null); setPreview(null); setCols([]); setResults(null); setDetail(null); setSample(null); setBusy(true);
    try {
      const fd = new FormData();
      fd.append('file', file);
      const res = await post('/api/imports/upload', fd);
      setUp(res);
      const first = res.format === 'xlsx' && res.sheets.length ? res.sheets[0].name : '';
      setSheet(first);
      setCheckedSheets(res.format === 'xlsx' ? res.sheets.map((s: any) => s.name) : []);
      setName(res.format === 'xlsx' ? `${stem(res.filename)} — ${first}` : stem(res.filename));
      await loadPreview(res.upload_id, first, header);
    } catch (e2: any) { setErr(e2.message); }
    setBusy(false);
  }

  async function changeSheet(sh: string) {
    if (!up) return;
    setSheet(sh); setName(`${stem(up.filename)} — ${sh}`);
    await loadPreview(up.upload_id, sh, header);
  }
  async function changeHeader(hd: boolean) { setHeader(hd); if (up) await loadPreview(up.upload_id, sheet, hd); }

  async function importCurrent() {
    if (!up || !preview) return;
    if (!name.trim()) { setErr('Укажите название набора'); return; }
    setBusy(true); setErr(''); setResults(null);
    try {
      const spec: any = { name: name.trim() };
      if (up.format === 'xlsx') spec.sheet = preview.sheet;
      spec.columns = cols.filter((c) => c.on).map((c) => ({ source: c.source, name: c.name || undefined, type: c.type || undefined }));
      const res = await post(`/api/imports/${up.upload_id}/import`, { header, datasets: [spec] });
      setResults(res.results); await load();
    } catch (e: any) { setErr(e.message); }
    setBusy(false);
  }

  async function importSheets() {
    if (!up || up.format !== 'xlsx') return;
    if (checkedSheets.length === 0) { setErr('Отметьте хотя бы один лист'); return; }
    setBusy(true); setErr(''); setResults(null);
    try {
      const datasets = checkedSheets.map((s) => ({ sheet: s, name: `${stem(up.filename)} — ${s}` }));
      const res = await post(`/api/imports/${up.upload_id}/import`, { header, datasets });
      setResults(res.results); await load();
    } catch (e: any) { setErr(e.message); }
    setBusy(false);
  }

  async function open(d: any) {
    setErr(''); setDetail(null); setSample(null);
    try {
      setDetail(await get(`/api/datasets/${d.id}`));
      try { setSample(await get(`/api/datasets/${d.id}/sample?limit=20`)); } catch { setSample(null); }
    } catch (e: any) { setErr(e.message); }
  }
  async function rename(d: any) {
    const nm = window.prompt('Новое название набора', d.name);
    if (!nm || !nm.trim()) return;
    try { await patch(`/api/datasets/${d.id}`, { name: nm.trim() }); await load(); }
    catch (e: any) { setErr(e.message); }
  }
  async function remove(d: any) {
    if (!window.confirm(`Удалить набор «${d.name}»? Строки и метаданные будут удалены; чаты сохранят историю.`)) return;
    try { await del(`/api/datasets/${d.id}`); if (detail && detail.id === d.id) { setDetail(null); setSample(null); } await load(); }
    catch (e: any) { setErr(e.message); }
  }

  const setCol = (i: number, patchObj: any) => setCols((cs) => cs.map((c, j) => (j === i ? { ...c, ...patchObj } : c)));

  return (
    <div>
      {err && <div className="banner error">{err}</div>}
      {canManage && (
        <div className="card">
          <h2>Загрузка файла CSV / XLSX</h2>
          <div className="row gap wrap">
            <input type="file" accept=".csv,.xlsx" style={{ width: 'auto' }} onChange={onFile} disabled={busy} />
            <label className="row gap" style={{ margin: 0 }}><input type="checkbox" style={{ width: 'auto' }} checked={header} onChange={(e) => changeHeader(e.target.checked)} /><span>Первая строка — заголовок</span></label>
            {busy && <span className="thinking">Обрабатывается…</span>}
          </div>
          {up && <div className="muted small" style={{ marginTop: 6 }}>Файл: {up.filename} · {up.format} · {up.size_bytes} байт{up.encoding ? ` · кодировка ${up.encoding}` : ''}{up.delimiter ? ` · разделитель «${up.delimiter}»` : ''}</div>}
        </div>
      )}
      {up && preview && canManage && (
        <div className="card">
          <h2>Предпросмотр{preview.sheet ? ` — лист «${preview.sheet}»` : ''}</h2>
          {up.format === 'xlsx' && (
            <label>Лист для предпросмотра
              <select value={sheet} onChange={(e) => changeSheet(e.target.value)}>
                {up.sheets.map((s: any) => <option key={s.name} value={s.name}>{s.name} (строк ~{s.estimated_rows}, столбцов ~{s.estimated_columns})</option>)}
              </select>
            </label>
          )}
          {(preview.warnings || []).map((w: string, i: number) => <div key={i} className="banner warn">{w}</div>)}
          <div className="muted small">Строк данных: {preview.total_rows} · столбцов: {cols.length} · показано строк: {preview.rows.length}</div>
          <div className="table-wrap" style={{ marginTop: 8 }}>
            <table>
              <thead><tr><th>Вкл.</th><th>Столбец в файле</th><th>Имя в наборе</th><th>Тип</th><th>Примеры</th></tr></thead>
              <tbody>
                {cols.map((c, i) => (
                  <tr key={c.source + i}>
                    <td><input type="checkbox" style={{ width: 'auto' }} checked={c.on} onChange={(e) => setCol(i, { on: e.target.checked })} /></td>
                    <td><span className="code">{c.source}</span></td>
                    <td><input value={c.name} onChange={(e) => setCol(i, { name: e.target.value })} /></td>
                    <td>
                      <select value={c.type} onChange={(e) => setCol(i, { type: e.target.value })}>
                        {TYPES.map((t) => <option key={t} value={t}>{t}</option>)}
                      </select>
                      {c.type !== c.inferred && <div className="small muted">определено: {c.inferred}</div>}
                    </td>
                    <td className="small">{(preview.columns[i]?.sample_values || []).slice(0, 3).join(', ')}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="table-wrap" style={{ marginTop: 10 }}>
            <table>
              <thead><tr>{preview.columns.map((c: any) => <th key={c.source_name}>{c.source_name}</th>)}</tr></thead>
              <tbody>
                {preview.rows.slice(0, 10).map((r: any[], i: number) => (
                  <tr key={i}>{r.map((v: any, j: number) => <td key={j}>{v === '' ? '—' : String(v)}</td>)}</tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="row gap wrap" style={{ marginTop: 10, alignItems: 'flex-end' }}>
            <label style={{ flex: 1, minWidth: 240, margin: 0 }}>Название набора<input value={name} onChange={(e) => setName(e.target.value)} /></label>
            <button className="primary" disabled={busy} onClick={importCurrent}>Импортировать этот {up.format === 'xlsx' ? 'лист' : 'файл'}</button>
          </div>
          {up.format === 'xlsx' && (
            <div style={{ marginTop: 10 }}>
              <div className="muted small">Импортировать несколько листов сразу (каждый лист — отдельный набор, типы определяются автоматически):</div>
              <div className="row gap wrap" style={{ margin: '6px 0' }}>
                {up.sheets.map((s: any) => (
                  <label key={s.name} className="row gap" style={{ margin: 0 }}>
                    <input type="checkbox" style={{ width: 'auto' }} checked={checkedSheets.includes(s.name)}
                      onChange={(e) => setCheckedSheets((cs) => e.target.checked ? [...cs, s.name] : cs.filter((x) => x !== s.name))} />
                    <span>{s.name}</span>
                  </label>
                ))}
                <button onClick={importSheets} disabled={busy}>Импортировать отмеченные листы</button>
              </div>
            </div>
          )}
        </div>
      )}
      {results && (
        <div className="card">
          <h2>Результат импорта</h2>
          {results.map((r: any, i: number) => (
            r.status === 'ready'
              ? <div key={i} className="banner info">{r.name}: загружено строк {r.rows_loaded}, отклонено {r.rows_rejected}, столбцов {r.column_count}{(r.warnings || []).length ? ' · ' + r.warnings.join(' ') : ''}</div>
              : <div key={i} className="banner error">{r.name}: ошибка {r.error_code} — {r.error_message}</div>
          ))}
        </div>
      )}
      <div className="card">
        <h2>Импортированные наборы</h2>
        <div className="table-wrap">
          <table>
            <thead><tr><th>Название</th><th>Формат</th><th>Лист</th><th>Строк</th><th>Столбцов</th><th>Отклонено</th><th>Действия</th></tr></thead>
            <tbody>
              {list.map((d: any) => (
                <tr key={d.id}>
                  <td><a href="#" onClick={(e) => { e.preventDefault(); open(d); }}>{d.name}</a></td>
                  <td>{d.file_format}</td>
                  <td>{d.sheet_name || '—'}</td>
                  <td>{d.row_count}</td>
                  <td>{d.column_count}</td>
                  <td>{d.rejected_rows}</td>
                  <td className="row gap">
                    {canManage && <button onClick={() => rename(d)}>Переименовать</button>}
                    {canManage && <button className="danger" onClick={() => remove(d)}>Удалить</button>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {list.length === 0 && <div className="muted pad">Наборов пока нет.</div>}
      </div>
      {detail && (
        <div className="card">
          <div className="chat-head">
            <div>
              <div className="chat-head-title">{detail.name}</div>
              <div className="muted small">{detail.file_format} · {detail.original_filename}{detail.sheet_name ? ` · лист «${detail.sheet_name}»` : ''} · строк {detail.row_count}, столбцов {detail.column_count}, отклонено {detail.rejected_rows}</div>
            </div>
            {detail.has_error_report && <a href={`/api/datasets/${detail.id}/error-report`}><button>Скачать отчёт об ошибках</button></a>}
          </div>
          {(detail.warnings || []).map((w: string, i: number) => <div key={i} className="banner warn">{w}</div>)}
          <div className="muted small">Столбцы: {detail.columns.map((c: any) => `${c.name}:${c.type}`).join(', ')}</div>
          {sample ? (
            <div className="table-wrap" style={{ marginTop: 8 }}>
              <table>
                <thead><tr>{sample.columns.map((c: string) => <th key={c}>{c}</th>)}</tr></thead>
                <tbody>
                  {sample.rows.map((r: any[], i: number) => (
                    <tr key={i}>{r.map((v: any, j: number) => <td key={j}>{v === null || v === undefined ? '—' : String(v)}</td>)}</tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : <div className="muted small">Строки не сохранены политикой хранения.</div>}
        </div>
      )}
    </div>
  );
}
