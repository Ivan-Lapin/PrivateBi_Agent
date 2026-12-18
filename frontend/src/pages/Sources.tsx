import React, { useEffect, useState } from 'react';
import { del, get, patch, post } from '../api';

const EMPTY: any = { name: '', host: '', port: 5432, dbname: '', username: '', password: '', ssl_mode: 'prefer', connect_timeout: 10 };
const SSL_MODES = ['disable', 'allow', 'prefer', 'require', 'verify-ca', 'verify-full'];

function CheckBanner({ r }: { r: any }) {
  if (!r) return null;
  return (
    <div className={'banner ' + (r.ok ? 'info' : 'error')}>
      <b>{r.ok ? 'Подключение успешно' : 'Ошибка подключения'}:</b> {r.message} <span className="code">({r.code})</span>, {r.duration_ms} мс
    </div>
  );
}

export default function Sources({ perms }: { perms: string[] }) {
  const canManage = perms.includes('manage_sources');
  const [list, setList] = useState<any[]>([]);
  const [sel, setSel] = useState<any | null>(null);
  const [objects, setObjects] = useState<any[]>([]);
  const [showRemoved, setShowRemoved] = useState(false);
  const [creating, setCreating] = useState(false);
  const [form, setForm] = useState<any>({ ...EMPTY });
  const [check, setCheck] = useState<any | null>(null);
  const [diff, setDiff] = useState('');
  const [err, setErr] = useState('');
  const [busy, setBusy] = useState(false);

  async function load() { try { setList(await get('/api/sources')); } catch (e: any) { setErr(e.message); } }
  useEffect(() => { load(); }, []);

  async function loadObjects(id: string, removed = showRemoved) {
    try { setObjects(await get(`/api/sources/${id}/objects?include_removed=${removed}`)); }
    catch (e: any) { setErr(e.message); }
  }
  async function pick(s: any | null) {
    setErr(''); setDiff(''); setCheck(null); setCreating(false); setSel(s);
    if (s && canManage) await loadObjects(s.id); else setObjects([]);
  }

  const setF = (k: string, v: any) => setForm((f: any) => ({ ...f, [k]: v }));
  const payload = () => ({ ...form, port: Number(form.port) || 5432, connect_timeout: Number(form.connect_timeout) || 10 });

  async function testNew() {
    setBusy(true); setErr(''); setCheck(null);
    try { const body: any = payload(); delete body.name; setCheck(await post('/api/sources/test', body)); }
    catch (e: any) { setErr(e.message); }
    setBusy(false);
  }
  async function saveNew() {
    setBusy(true); setErr(''); setCheck(null);
    try {
      const s = await post('/api/sources', payload());
      setForm({ ...EMPTY }); setCreating(false); await load(); await pick(s);
    } catch (e: any) { setErr(e.message); }
    setBusy(false);
  }
  async function recheck() {
    if (!sel) return;
    setBusy(true); setErr(''); setCheck(null);
    try { const r = await post(`/api/sources/${sel.id}/test`); setCheck(r); setSel(await get(`/api/sources/${sel.id}`)); await load(); }
    catch (e: any) { setErr(e.message); }
    setBusy(false);
  }
  async function introspect() {
    if (!sel) return;
    setBusy(true); setErr(''); setCheck(null); setDiff('');
    try {
      const d = await post(`/api/sources/${sel.id}/introspect`);
      setDiff(`Схема обновлена: объектов ${d.total_objects}, добавлено ${d.added.length}, удалено ${d.removed.length}, изменено ${d.changed.length}, записей БЗ помечено «требует проверки»: ${d.kb_flagged} (${d.duration_ms} мс)`);
      setSel(await get(`/api/sources/${sel.id}`)); await load(); await loadObjects(sel.id);
    } catch (e: any) { setErr(e.message); }
    setBusy(false);
  }
  async function toggleObject(o: any) {
    if (!sel) return;
    try { await patch(`/api/sources/${sel.id}/objects/${o.id}`, { is_enabled: !o.is_enabled }); await loadObjects(sel.id); await load(); }
    catch (e: any) { setErr(e.message); }
  }
  async function bulk(schema: string, en: boolean) {
    if (!sel) return;
    try { await post(`/api/sources/${sel.id}/objects/bulk`, { schema_name: schema, is_enabled: en }); await loadObjects(sel.id); await load(); }
    catch (e: any) { setErr(e.message); }
  }
  async function removeSource(s: any) {
    if (!window.confirm(`Удалить источник «${s.name}»?`)) return;
    try { await del(`/api/sources/${s.id}`); setSel(null); setObjects([]); await load(); }
    catch (e: any) { setErr(e.message); }
  }

  const bySchema: Record<string, any[]> = {};
  objects.forEach((o) => { (bySchema[o.schema_name] = bySchema[o.schema_name] || []).push(o); });

  return (
    <div className="chats-layout">
      <aside className="chats-side">
        {canManage && <button className="primary full" onClick={() => { setCreating(true); setCheck(null); setErr(''); }}>+ Новое подключение</button>}
        {list.map((s: any) => (
          <div key={s.id} className={'chat-item' + (sel && sel.id === s.id ? ' active' : '')} onClick={() => pick(s)}>
            <div className="chat-title">{s.name}</div>
            <div className="chat-sub">{s.host ? `${s.host}:${s.port}/${s.dbname}` : 'только чтение'}{s.last_check_ok === true ? ' · подключение ок' : s.last_check_ok === false ? ' · ошибка' : ''}</div>
          </div>
        ))}
        {list.length === 0 && <div className="muted pad">Источников пока нет.</div>}
      </aside>
      <section className="chats-main">
        {err && <div className="banner error">{err}</div>}
        {creating && (
          <div className="card">
            <h2>Новое подключение PostgreSQL</h2>
            <div className="row gap wrap">
              <label style={{ flex: 2, minWidth: 200 }}>Имя подключения<input value={form.name} onChange={(e) => setF('name', e.target.value)} /></label>
              <label style={{ flex: 2, minWidth: 200 }}>Хост<input value={form.host} onChange={(e) => setF('host', e.target.value)} placeholder="demo-pg или IP" /></label>
              <label style={{ width: 90 }}>Порт<input value={form.port} onChange={(e) => setF('port', e.target.value)} /></label>
            </div>
            <div className="row gap wrap">
              <label style={{ flex: 1, minWidth: 160 }}>База данных<input value={form.dbname} onChange={(e) => setF('dbname', e.target.value)} /></label>
              <label style={{ flex: 1, minWidth: 160 }}>Пользователь<input value={form.username} onChange={(e) => setF('username', e.target.value)} /></label>
              <label style={{ flex: 1, minWidth: 160 }}>Пароль<input type="password" value={form.password} onChange={(e) => setF('password', e.target.value)} /></label>
            </div>
            <div className="row gap wrap">
              <label style={{ width: 170 }}>SSL/TLS<select value={form.ssl_mode} onChange={(e) => setF('ssl_mode', e.target.value)}>{SSL_MODES.map((m) => <option key={m} value={m}>{m}</option>)}</select></label>
              <label style={{ width: 160 }}>Таймаут, с<input value={form.connect_timeout} onChange={(e) => setF('connect_timeout', e.target.value)} /></label>
            </div>
            <CheckBanner r={check} />
            <div className="row gap" style={{ marginTop: 10 }}>
              <button onClick={testNew} disabled={busy || !form.host || !form.dbname || !form.username || !form.password}>Проверить подключение</button>
              <button className="primary" onClick={saveNew} disabled={busy || !form.name || !form.host || !form.dbname || !form.username || !form.password}>Сохранить подключение</button>
              <button onClick={() => { setCreating(false); setCheck(null); }}>Отмена</button>
            </div>
          </div>
        )}
        {sel && !creating && (
          <div className="card">
            <div className="chat-head">
              <div>
                <div className="chat-head-title">{sel.name}</div>
                <div className="muted small">{sel.host}:{sel.port} / {sel.dbname} · пользователь {sel.username} · SSL {sel.ssl_mode}</div>
                {sel.last_check_message && <div className="muted small">Последняя проверка: {sel.last_check_message} ({sel.last_check_code})</div>}
              </div>
              {canManage && (
                <div className="row gap wrap">
                  <button onClick={recheck} disabled={busy}>Проверить подключение</button>
                  <button className="primary" onClick={introspect} disabled={busy}>Обновить схему</button>
                  <button className="danger" onClick={() => removeSource(sel)}>Удалить</button>
                </div>
              )}
            </div>
            <CheckBanner r={check} />
            {diff && <div className="banner info">{diff}</div>}
            {!canManage && <div className="muted">Управление источниками доступно администратору заказчика.</div>}
            {canManage && (
              <>
                <label className="row gap" style={{ marginTop: 6 }}>
                  <input type="checkbox" style={{ width: 'auto' }} checked={showRemoved}
                    onChange={(e) => { setShowRemoved(e.target.checked); loadObjects(sel.id, e.target.checked); }} />
                  <span>Показывать удалённые из источника объекты</span>
                </label>
                {Object.keys(bySchema).length === 0 && <div className="muted pad">Схема ещё не загружена — нажмите «Обновить схему».</div>}
                {Object.keys(bySchema).sort().map((schema) => (
                  <div key={schema} style={{ marginTop: 14 }}>
                    <div className="row gap">
                      <b>Схема {schema}</b>
                      <span className="muted small">объектов {bySchema[schema].length}, включено {bySchema[schema].filter((o) => o.is_enabled).length}</span>
                      <span className="spacer" />
                      <button onClick={() => bulk(schema, true)}>Включить всю схему</button>
                      <button onClick={() => bulk(schema, false)}>Выключить всю схему</button>
                    </div>
                    {bySchema[schema].map((o: any) => (
                      <div key={o.id} style={{ padding: '6px 0', borderBottom: '1px solid #f1f5f9' }}>
                        <label className="row gap" style={{ margin: 0 }}>
                          <input type="checkbox" style={{ width: 'auto' }} checked={o.is_enabled} disabled={o.removed} onChange={() => toggleObject(o)} />
                          <span><b>{o.object_name}</b></span>
                          <span className="muted small">{o.object_type === 'view' ? 'представление' : o.object_type === 'matview' ? 'материализованное представление' : 'таблица'} · столбцов {o.columns.length}</span>
                          {o.removed && <span className="role-chip">удалён из источника</span>}
                        </label>
                        <details style={{ marginLeft: 24 }}>
                          <summary className="small">столбцы{o.primary_key.length ? ', PK: ' + o.primary_key.join(', ') : ''}{o.foreign_keys.length ? ', FK: ' + o.foreign_keys.length : ''}</summary>
                          <ul className="small">
                            {o.columns.map((c: any) => (
                              <li key={c.name}><span className="code">{c.name}</span> — {c.data_type}{c.is_nullable ? '' : ', NOT NULL'}{o.primary_key.includes(c.name) ? ', PK' : ''}</li>
                            ))}
                          </ul>
                        </details>
                      </div>
                    ))}
                  </div>
                ))}
              </>
            )}
          </div>
        )}
        {!sel && !creating && <div className="empty"><h2>Источники данных</h2><p className="muted">Выберите подключение слева или создайте новое.</p></div>}
      </section>
    </div>
  );
}
