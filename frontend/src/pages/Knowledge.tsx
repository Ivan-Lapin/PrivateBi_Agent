import React, { useEffect, useState } from 'react';
import { del, download, get, patch, post } from '../api';

const KINDS = ['metric', 'business_term', 'business_rule', 'restriction', 'relationship', 'synonym', 'column', 'dataset'];
const STATUSES = ['draft', 'active', 'archived'];
const KIND_LABEL: Record<string, string> = {
  metric: 'метрика', business_term: 'бизнес-термин', business_rule: 'бизнес-правило', restriction: 'ограничение',
  relationship: 'связь', synonym: 'синоним', column: 'столбец', dataset: 'набор/таблица',
};
const TEMPLATES: Record<string, any> = {
  metric: { description: 'Описание метрики', formula: 'SUM(sales.orders.amount)', unit: 'руб.' },
  business_term: { definition: 'Определение термина', synonyms: [], refs: [] },
  business_rule: { rule: 'Текст правила', scope: '' },
  restriction: { forbidden: ['пример запрета'], exceptions: [], reason: '' },
  relationship: { from_table: 'sales.orders', to_table: 'sales.customers', from_columns: ['customer_id'], to_columns: ['customer_id'], relation_type: 'many_to_one', direction: 'forward', confirmed: true },
  synonym: { phrases: ['синоним'], target: '' },
  column: { table: 'sales.orders', column: 'amount', description: '', unit: 'руб.' },
  dataset: { source: 'Демо-продажи', object: 'sales.orders', description: '' },
};
const emptyForm = () => ({ id: null, kind: 'metric', key: '', title: '', status: 'draft', text: JSON.stringify(TEMPLATES.metric, null, 2) });

export default function Knowledge({ perms }: { perms: string[] }) {
  const canEdit = perms.includes('manage_knowledge');
  const [list, setList] = useState<any[]>([]);
  const [fKind, setFKind] = useState('');
  const [fStatus, setFStatus] = useState('');
  const [q, setQ] = useState('');
  const [onlyReview, setOnlyReview] = useState(false);
  const [form, setForm] = useState<any>(emptyForm());
  const [revs, setRevs] = useState<any[] | null>(null);
  const [impFmt, setImpFmt] = useState('yaml');
  const [impText, setImpText] = useState('');
  const [impPrev, setImpPrev] = useState<any | null>(null);
  const [msg, setMsg] = useState('');
  const [err, setErr] = useState('');

  async function load() {
    try {
      const qs = new URLSearchParams();
      if (fKind) qs.set('kind', fKind);
      if (fStatus) qs.set('status', fStatus);
      if (q.trim()) qs.set('q', q.trim());
      if (onlyReview) qs.set('needs_review', 'true');
      setList(await get('/api/kb?' + qs.toString()));
    } catch (e: any) { setErr(e.message); }
  }
  useEffect(() => { load(); }, [fKind, fStatus, onlyReview]);

  function changeKind(k: string) {
    if (form.id) return;
    setForm({ ...form, kind: k, text: JSON.stringify(TEMPLATES[k] || {}, null, 2) });
  }
  async function edit(e: any) {
    setErr(''); setMsg('');
    setForm({ id: e.id, kind: e.kind, key: e.key, title: e.title, status: e.status, text: JSON.stringify(e.data, null, 2) });
    try { setRevs(await get(`/api/kb/${e.id}/revisions`)); } catch { setRevs(null); }
  }
  async function save() {
    setErr(''); setMsg('');
    let data: any;
    try { data = JSON.parse(form.text); } catch { setErr('Поле data — некорректный JSON'); return; }
    try {
      if (form.id) {
        const r = await patch(`/api/kb/${form.id}`, { title: form.title, status: form.status, data });
        setMsg(`Сохранено: ${r.kind}:${r.key}, версия ${r.version}`);
      } else {
        const r = await post('/api/kb', { kind: form.kind, key: form.key.trim(), title: form.title, status: form.status, data });
        setMsg(`Создано: ${r.kind}:${r.key}`);
        setForm(emptyForm());
      }
      await load();
    } catch (e: any) { setErr(e.message + (e.details ? ' — ' + JSON.stringify(e.details) : '')); }
  }
  async function archive(e: any) {
    if (!window.confirm(`Архивировать ${e.kind}:${e.key}?`)) return;
    try { await del(`/api/kb/${e.id}`); setMsg(`Запись ${e.kind}:${e.key} переведена в архив`); await load(); }
    catch (e2: any) { setErr(e2.message); }
  }
  async function impPreview() {
    setErr(''); setImpPrev(null); setMsg('');
    try { setImpPrev(await post('/api/kb/import/preview', { format: impFmt, content: impText })); }
    catch (e: any) { setErr(e.message); }
  }
  async function impApply() {
    setErr(''); setMsg('');
    try {
      const r = await post('/api/kb/import', { format: impFmt, content: impText });
      setMsg(`Импорт: создано ${r.created}, обновлено ${r.updated}, без изменений ${r.unchanged}`);
      setImpPrev(null); await load();
    } catch (e: any) { setErr(e.message + (e.details ? ' — ' + JSON.stringify(e.details) : '')); }
  }

  return (
    <div>
      {err && <div className="banner error">{err}</div>}
      {msg && <div className="banner info">{msg}</div>}
      <div className="card">
        <div className="row gap wrap" style={{ alignItems: 'flex-end' }}>
          <label style={{ width: 170 }}>Тип<select value={fKind} onChange={(e) => setFKind(e.target.value)}><option value="">все</option>{KINDS.map((k) => <option key={k} value={k}>{KIND_LABEL[k]}</option>)}</select></label>
          <label style={{ width: 130 }}>Статус<select value={fStatus} onChange={(e) => setFStatus(e.target.value)}><option value="">все</option>{STATUSES.map((s) => <option key={s} value={s}>{s}</option>)}</select></label>
          <label style={{ flex: 1, minWidth: 200, margin: 0 }}>Поиск<input value={q} onChange={(e) => setQ(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter') load(); }} placeholder="термин, ключ, текст определения" /></label>
          <button onClick={load}>Найти</button>
          <label className="row gap" style={{ margin: 0 }}><input type="checkbox" style={{ width: 'auto' }} checked={onlyReview} onChange={(e) => setOnlyReview(e.target.checked)} /><span>требует проверки</span></label>
          <span className="spacer" />
          <button onClick={() => download('/api/kb/export?format=yaml', 'privatebi_kb.yaml')}>Экспорт YAML</button>
          <button onClick={() => download('/api/kb/export?format=json', 'privatebi_kb.json')}>Экспорт JSON</button>
        </div>
        <div className="table-wrap" style={{ marginTop: 10 }}>
          <table>
            <thead><tr><th>Тип</th><th>Ключ</th><th>Название</th><th>Статус</th><th>Версия</th><th>Проверка</th><th /></tr></thead>
            <tbody>
              {list.map((e: any) => (
                <tr key={e.id}>
                  <td>{KIND_LABEL[e.kind] || e.kind}</td>
                  <td><span className="code">{e.key}</span></td>
                  <td>{e.title}{e.needs_review && <span className="role-chip" style={{ marginLeft: 6 }}>требует проверки</span>}</td>
                  <td>{e.status}</td>
                  <td>{e.version}</td>
                  <td className="small muted">{e.updated_by_email || ''}</td>
                  <td className="row gap">
                    {canEdit && <button onClick={() => edit(e)}>Открыть</button>}
                    {canEdit && e.status !== 'archived' && <button className="danger" onClick={() => archive(e)}>В архив</button>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {list.length === 0 && <div className="muted pad">Записей нет.</div>}
      </div>

      {canEdit && (
        <div className="card">
          <h2>{form.id ? `Редактирование ${form.kind}:${form.key}` : 'Новая запись'}</h2>
          <div className="row gap wrap">
            <label style={{ width: 160 }}>Тип<select value={form.kind} disabled={!!form.id} onChange={(e) => changeKind(e.target.value)}>{KINDS.map((k) => <option key={k} value={k}>{KIND_LABEL[k]}</option>)}</select></label>
            <label style={{ width: 200 }}>Ключ (латиница, цифры, _)<input value={form.key} disabled={!!form.id} onChange={(e) => setForm({ ...form, key: e.target.value })} /></label>
            <label style={{ flex: 1, minWidth: 220 }}>Название<input value={form.title} onChange={(e) => setForm({ ...form, title: e.target.value })} /></label>
            <label style={{ width: 120 }}>Статус<select value={form.status} onChange={(e) => setForm({ ...form, status: e.target.value })}>{STATUSES.map((s) => <option key={s} value={s}>{s}</option>)}</select></label>
          </div>
          <label>Данные (JSON по типу записи)
            <textarea rows={8} className="code" value={form.text} onChange={(e) => setForm({ ...form, text: e.target.value })} />
          </label>
          <div className="row gap">
            <button className="primary" onClick={save} disabled={!form.title || (!form.id && !form.key)}>Сохранить</button>
            <button onClick={() => { setForm(emptyForm()); setRevs(null); }}>Новая запись</button>
          </div>
          {revs && revs.length > 0 && (
            <details open style={{ marginTop: 10 }}>
              <summary>История изменений ({revs.length})</summary>
              <ul className="small">
                {revs.map((r: any, i: number) => <li key={i}>v{r.version} · {r.action} · {new Date(r.changed_at).toLocaleString('ru-RU')} · {r.changed_by_email || '—'}{r.note ? ' · ' + r.note : ''}</li>)}
              </ul>
            </details>
          )}
        </div>
      )}

      {canEdit && (
        <div className="card">
          <h2>Импорт базы знаний (YAML / JSON, schema_version: 1)</h2>
          <div className="row gap wrap">
            <label style={{ width: 120 }}>Формат<select value={impFmt} onChange={(e) => setImpFmt(e.target.value)}><option value="yaml">YAML</option><option value="json">JSON</option></select></label>
            <button onClick={() => setImpText('schema_version: 1\nentries:\n  - kind: metric\n    key: avg_check\n    title: Средний чек\n    status: active\n    data:\n      description: Средняя сумма заказа\n      formula: AVG(sales.orders.amount)\n      unit: руб.\n')}>Вставить пример</button>
            <button onClick={impPreview} disabled={!impText.trim()}>Проверить различия</button>
            <button className="primary" onClick={impApply} disabled={!impText.trim()}>Применить импорт</button>
          </div>
          <label>Документ<textarea rows={8} className="code" value={impText} onChange={(e) => setImpText(e.target.value)} /></label>
          {impPrev && (
            <div className={'banner ' + (impPrev.valid ? 'info' : 'error')}>
              <b>{impPrev.valid ? 'Документ валиден' : `Ошибок: ${impPrev.errors.length} — импорт будет отклонён целиком`}</b>
              {' '}· добавится {impPrev.added.length}, изменится {impPrev.changed.length}, без изменений {impPrev.unchanged}
              {impPrev.errors.length > 0 && <ul>{impPrev.errors.map((e: any, i: number) => <li key={i}>#{e.index} {e.kind || ''}:{e.key || ''} — {(e.messages || []).join('; ')}</li>)}</ul>}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
