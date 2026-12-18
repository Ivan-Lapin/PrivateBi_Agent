import React, { useEffect, useState } from 'react';
import { get } from '../api';

export default function Journal() {
  const [events, setEvents] = useState<any[]>([]);
  const [status, setStatus] = useState<any>(null);
  const [evType, setEvType] = useState('');
  const [outcome, setOutcome] = useState('');
  const [err, setErr] = useState('');

  async function load() {
    try {
      const qs = new URLSearchParams({ limit: '200' });
      if (evType.trim()) qs.set('event_type', evType.trim());
      if (outcome) qs.set('outcome', outcome);
      const [ev, st] = await Promise.all([get('/api/audit?' + qs.toString()), get('/api/system/status')]);
      setEvents(ev); setStatus(st);
    } catch (e: any) { setErr(e.message); }
  }
  useEffect(() => { load(); }, [outcome]);

  return (
    <div>
      {err && <div className="banner error">{err}</div>}
      {status && (
        <div className="card">
          <h2>Технические статусы</h2>
          <div className="row gap wrap">
            <span>Версия <b>{status.version}</b></span>
            <span>БД приложения: <b>{status.db}</b></span>
            <span>LLM: {status.llm.configured ? `настроена (${status.llm.model})` : 'не настроена'}, тест: {status.llm.last_test_ok === true ? 'OK' : status.llm.last_test_ok === false ? 'ошибка (' + status.llm.last_test_code + ')' : '—'}</span>
            <span>Событий: {status.counts.audit_events}</span>
          </div>
        </div>
      )}
      <div className="card">
        <h2>Журнал событий</h2>
        <div className="row gap wrap" style={{ alignItems: 'flex-end' }}>
          <label style={{ width: 200 }}>Тип события (префикс)<input value={evType} onChange={(e) => setEvType(e.target.value)} placeholder="sql.run, llm.ask, chat." /></label>
          <label style={{ width: 160 }}>Исход
            <select value={outcome} onChange={(e) => setOutcome(e.target.value)}>
              <option value="">все</option><option value="success">success</option><option value="failure">failure</option>
            </select>
          </label>
          <button className="primary" onClick={load}>Показать</button>
        </div>
        <div className="table-wrap" style={{ marginTop: 10 }}>
          <table>
            <thead><tr><th>Время</th><th>Тип</th><th>Исход</th><th>Код</th><th>Пользователь</th><th>Длит., мс</th><th>Детали</th></tr></thead>
            <tbody>
              {events.map((e: any) => (
                <tr key={e.id}>
                  <td className="small">{new Date(e.ts).toLocaleString('ru-RU')}</td>
                  <td><span className="code">{e.event_type}</span></td>
                  <td>{e.outcome === 'success' ? 'успех' : 'ошибка'}</td>
                  <td className="small">{e.error_code || '—'}</td>
                  <td className="small">{e.actor_email || '—'}</td>
                  <td className="small">{e.duration_ms ?? '—'}</td>
                  <td className="small"><details><summary>payload</summary><pre className="sql" style={{ maxHeight: 200 }}>{JSON.stringify(e.payload, null, 1)}</pre></details></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {events.length === 0 && <div className="muted pad">Событий нет.</div>}
      </div>
    </div>
  );
}
