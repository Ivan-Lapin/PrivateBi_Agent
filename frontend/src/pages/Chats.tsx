import React, { useEffect, useRef, useState } from 'react';
import {
  Bar, BarChart, CartesianGrid, Cell, Line, LineChart, Pie, PieChart,
  ResponsiveContainer, Tooltip, XAxis, YAxis,
} from 'recharts';
import { del, download, get, patch, post } from '../api';

const COLORS = ['#2563eb', '#16a34a', '#f59e0b', '#dc2626', '#7c3aed', '#0891b2', '#be185d', '#4d7c0f'];

export default function Chats({ me }: { me: any }) {
  const [chats, setChats] = useState<any[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [chat, setChat] = useState<any | null>(null);
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState('');
  const [question, setQuestion] = useState('');
  const [busy, setBusy] = useState(false);
  const bottomRef = useRef<HTMLDivElement | null>(null);

  async function loadChats() {
    try { setChats(await get('/api/chats')); } catch (e: any) { setError(e.message); }
  }
  async function loadChat(id: string) {
    try { setChat(await get(`/api/chats/${id}`)); } catch (e: any) { setError(e.message); }
  }
  useEffect(() => { loadChats(); }, []);
  useEffect(() => { setError(''); if (activeId) loadChat(activeId); else setChat(null); }, [activeId]);
  useEffect(() => { bottomRef.current?.scrollIntoView({ behavior: 'smooth' }); }, [chat?.messages?.length, busy]);

  async function send() {
    const q = question.trim();
    if (!q || !activeId || busy) return;
    setBusy(true);
    setError('');
    setQuestion('');
    try {
      await post(`/api/chats/${activeId}/messages`, { question: q });
      await loadChat(activeId);
      await loadChats();
    } catch (e: any) {
      setError(e.message);
      setQuestion(q);
    }
    setBusy(false);
  }

  async function renameChat(id: string, current: string) {
    const title = window.prompt('Название чата', current);
    if (!title || !title.trim()) return;
    try {
      await patch(`/api/chats/${id}`, { title: title.trim() });
      await loadChats();
      if (id === activeId) loadChat(id);
    } catch (e: any) { setError(e.message); }
  }

  async function removeChat(id: string) {
    if (!window.confirm('Удалить чат и его историю?')) return;
    try {
      await del(`/api/chats/${id}`);
      if (id === activeId) setActiveId(null);
      await loadChats();
    } catch (e: any) { setError(e.message); }
  }

  return (
    <div className="chats-layout">
      <aside className="chats-side">
        <button className="primary full" onClick={() => setCreating(true)}>+ Новый чат</button>
        {chats.map((c) => (
          <div key={c.id} className={'chat-item' + (c.id === activeId ? ' active' : '')}
            onClick={() => setActiveId(c.id)}>
            <div className="chat-title">{c.title}</div>
            <div className="chat-sub">{c.target_name}{c.target_available === false ? ' (источник удалён)' : ''} · сообщений: {c.message_count}</div>
          </div>
        ))}
        {chats.length === 0 && <div className="muted pad">Чатов пока нет. Создайте новый чат и выберите источник.</div>}
      </aside>

      <section className="chats-main">
        {error && <div className="banner error">{error}</div>}
        {creating && (
          <NewChat onCancel={() => setCreating(false)}
            onCreated={async (id: string) => { setCreating(false); setActiveId(id); await loadChats(); }} />
        )}
        {!creating && !chat && (
          <div className="empty">
            <h2>PrivateBI Agent</h2>
            <p className="muted">Задайте вопрос к данным на русском языке. Выберите чат слева или создайте новый.</p>
          </div>
        )}
        {!creating && chat && (
          <>
            <header className="chat-head">
              <div>
                <div className="chat-head-title">{chat.title}</div>
                <div className="muted small">Источник: {chat.target_name} · диалект: {chat.dialect}</div>
              </div>
              <div className="row gap">
                <button onClick={() => renameChat(chat.id, chat.title)}>Переименовать</button>
                <button className="danger" onClick={() => removeChat(chat.id)}>Удалить</button>
              </div>
            </header>
            {chat.target_available === false && (
              <div className="banner warn">Источник этого чата удалён. История сохранена, новые вопросы недоступны.</div>
            )}
            <div className="messages">
              {chat.messages.map((m: any) => (
                <MessageCard key={m.id} msg={m} chatId={chat.id}
                  canEditSql={(me.permissions || []).includes('edit_sql')}
                  onChanged={async () => { await loadChat(chat.id); await loadChats(); }} />
              ))}
              {busy && <div className="card thinking">Модель формирует запрос и проверяет SQL… Обычно это 15–60 секунд.</div>}
              <div ref={bottomRef} />
            </div>
            <footer className="composer">
              <textarea rows={3}
                placeholder="Например: сколько заказов и какая сумма выручки по регионам?"
                value={question} onChange={(e) => setQuestion(e.target.value)}
                onKeyDown={(e) => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) send(); }}
                disabled={busy || chat.target_available === false} />
              <button className="primary" disabled={busy || !question.trim() || chat.target_available === false} onClick={send}>
                {busy ? 'Выполняется…' : 'Спросить'}
              </button>
            </footer>
          </>
        )}
      </section>
    </div>
  );
}

function NewChat({ onCancel, onCreated }: any) {
  const [sources, setSources] = useState<any[]>([]);
  const [datasets, setDatasets] = useState<any[]>([]);
  const [value, setValue] = useState('');
  const [title, setTitle] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    (async () => {
      try {
        const [s, d] = await Promise.all([get('/api/sources'), get('/api/datasets')]);
        setSources(s.filter((x: any) => x.objects_enabled === undefined || x.objects_enabled > 0));
        setDatasets(d.filter((x: any) => x.status === 'ready'));
      } catch (e: any) { setError(e.message); }
    })();
  }, []);

  async function create() {
    if (!value) { setError('Выберите источник данных'); return; }
    const [type, id] = value.split(':');
    setBusy(true);
    setError('');
    try {
      const c = await post('/api/chats', { target_type: type, target_id: id, title: title || null });
      await onCreated(c.id);
    } catch (e: any) { setError(e.message); setBusy(false); }
  }

  return (
    <div className="card new-chat">
      <h2>Новый чат</h2>
      {error && <div className="banner error">{error}</div>}
      <label>Источник данных (один на чат)
        <select value={value} onChange={(e) => setValue(e.target.value)}>
          <option value="">— выберите —</option>
          {sources.length > 0 && (
            <optgroup label="Подключения PostgreSQL">
              {sources.map((s) => <option key={s.id} value={'source:' + s.id}>{s.name}</option>)}
            </optgroup>
          )}
          {datasets.length > 0 && (
            <optgroup label="Импортированные наборы">
              {datasets.map((d) => <option key={d.id} value={'dataset:' + d.id}>{d.name}</option>)}
            </optgroup>
          )}
        </select>
      </label>
      {sources.length === 0 && datasets.length === 0 && (
        <div className="muted">Нет доступных источников: подключите PostgreSQL или загрузите CSV/XLSX.</div>
      )}
      <label>Название (необязательно)
        <input value={title} onChange={(e) => setTitle(e.target.value)} placeholder="Например: Выручка по регионам" />
      </label>
      <div className="row gap">
        <button className="primary" disabled={busy || !value} onClick={create}>Создать чат</button>
        <button onClick={onCancel}>Отмена</button>
      </div>
    </div>
  );
}

function MessageCard({ msg, chatId, canEditSql, onChanged }: any) {
  const [tab, setTab] = useState('answer');
  const [sqlText, setSqlText] = useState(msg.sql_final || '');
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  const [copied, setCopied] = useState(false);

  useEffect(() => { setSqlText(msg.sql_final || ''); setEditing(false); setErr(''); }, [msg.id, msg.sql_final]);

  const ok = msg.status === 'ok';
  const cols: string[] = msg.columns || [];
  const rows: any[][] = msg.rows || [];
  const chart = msg.chart;

  async function runSql() {
    setBusy(true);
    setErr('');
    try {
      await post(`/api/chats/${chatId}/messages/${msg.id}/sql`, { sql: sqlText });
      setEditing(false);
      await onChanged();
    } catch (e: any) { setErr(e.message); }
    setBusy(false);
  }
  async function rerun() {
    setBusy(true);
    setErr('');
    try {
      await post(`/api/chats/${chatId}/messages/${msg.id}/rerun`);
      await onChanged();
    } catch (e: any) { setErr(e.message); }
    setBusy(false);
  }
  async function copySql() {
    try {
      await navigator.clipboard.writeText(msg.sql_final || '');
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {}
  }

  const tabBtn = (id: string, label: string, show: boolean) => show ? (
    <button key={id} className={'tab' + (tab === id ? ' active' : '')} onClick={() => setTab(id)}>{label}</button>
  ) : null;

  return (
    <div className="card message">
      <div className="msg-q">
        <span className="muted small">Вопрос {msg.seq} · {new Date(msg.created_at).toLocaleString('ru-RU')}</span>
        <div>{msg.question}</div>
      </div>

      {msg.status === 'clarify' && (
        <div className="banner info"><b>Нужно уточнение:</b> {msg.clarifying_question}</div>
      )}
      {msg.status === 'refused' && (
        <div className="banner warn"><b>Запрос не выполнен:</b> {msg.refusal_reason}</div>
      )}
      {msg.status === 'error' && (
        <div className="banner error">
          <b>Ошибка:</b> {(msg.error && msg.error.message) || 'неизвестная ошибка'}
          {msg.error && msg.error.code && <span className="code"> ({msg.error.code})</span>}
        </div>
      )}

      {ok && (
        <>
          <div className="tabs">
            {tabBtn('answer', 'Ответ', true)}
            {tabBtn('table', 'Таблица', cols.length > 0)}
            {tabBtn('chart', 'График', !!(chart && chart.points && chart.points.length))}
            {tabBtn('sql', 'SQL', !!msg.sql_final)}
            {tabBtn('rules', 'Использованные правила', true)}
          </div>

          {tab === 'answer' && (
            <div className="tab-body">
              <div className="answer-text">{msg.answer}</div>
              {(msg.assumptions || []).length > 0 && (
                <div className="banner info">
                  <b>Предположения:</b>
                  <ul>{msg.assumptions.map((a: string, i: number) => <li key={i}>{a}</li>)}</ul>
                </div>
              )}
              {(msg.warnings || []).map((w: string, i: number) => <div key={i} className="banner warn">{w}</div>)}
              {msg.truncated && <div className="banner warn">Выборка усечена по лимиту — результат неполный.</div>}
              <div className="muted small">
                Модель: {(msg.llm && msg.llm.model) || '—'} · попыток: {(msg.llm && msg.llm.attempts) ?? '—'} ·
                LLM {Math.round(((msg.durations && msg.durations.llm_ms) || 0) / 1000)} с ·
                SQL {(msg.durations && msg.durations.sql_ms) ?? '—'} мс ·
                всего {Math.round(((msg.durations && msg.durations.total_ms) || 0) / 1000)} с
              </div>
            </div>
          )}

          {tab === 'table' && (
            <div className="tab-body table-wrap">
              {msg.rows === null ? (
                <div className="muted">Строки результата не сохранены политикой хранения чата.</div>
              ) : (
                <table>
                  <thead><tr>{cols.map((c) => <th key={c}>{c}</th>)}</tr></thead>
                  <tbody>
                    {rows.slice(0, 500).map((r, i) => (
                      <tr key={i}>
                        {r.map((v, j) => <td key={j}>{v === null || v === undefined ? '—' : String(v)}</td>)}
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
              {rows.length > 500 && <div className="muted small">Показаны первые 500 строк из {msg.row_count}. Полный результат — в экспорте.</div>}
            </div>
          )}

          {tab === 'chart' && chart && chart.points && (
            <div className="tab-body">
              <ChartView chart={chart} />
              <div className="muted small">Тип: {chart.type}, ось X: {chart.x}, ось Y: {chart.y}</div>
            </div>
          )}

          {tab === 'sql' && (
            <div className="tab-body">
              <pre className="sql">{msg.sql_final}</pre>
              <div className="row gap wrap">
                <button onClick={copySql}>{copied ? 'Скопировано' : 'Копировать SQL'}</button>
                {canEditSql && !editing && <button onClick={() => setEditing(true)}>Редактировать SQL</button>}
                <button onClick={rerun} disabled={busy}>Повторить вопрос</button>
                <span className="spacer" />
                <button onClick={() => download(`/api/chats/${chatId}/messages/${msg.id}/export?format=sql`, `answer_${msg.seq}.sql`)}>Экспорт .sql</button>
                {msg.rows !== null && (
                  <>
                    <button onClick={() => download(`/api/chats/${chatId}/messages/${msg.id}/export?format=csv`, `answer_${msg.seq}.csv`)}>Экспорт .csv</button>
                    <button onClick={() => download(`/api/chats/${chatId}/messages/${msg.id}/export?format=xlsx`, `answer_${msg.seq}.xlsx`)}>Экспорт .xlsx</button>
                  </>
                )}
                <button onClick={() => download(`/api/chats/${chatId}/messages/${msg.id}/export?format=html`, `answer_${msg.seq}.html`)}>Экспорт .html</button>
              </div>
              {editing && (
                <div className="sql-edit">
                  <div className="muted small">Отредактированный SQL проходит ту же проверку безопасности. Разрешён только SELECT / WITH.</div>
                  <textarea rows={5} value={sqlText} onChange={(e) => setSqlText(e.target.value)} />
                  <div className="row gap">
                    <button className="primary" onClick={runSql} disabled={busy || !sqlText.trim()}>
                      {busy ? 'Выполняется…' : 'Применить и запустить'}
                    </button>
                    <button onClick={() => { setEditing(false); setSqlText(msg.sql_final || ''); setErr(''); }}>Отмена</button>
                  </div>
                </div>
              )}
              {msg.sql_source === 'user' && <div className="muted small">SQL отредактирован пользователем.</div>}
              {msg.sql_candidate && msg.sql_source === 'user' && (
                <details>
                  <summary className="small">SQL-кандидат модели</summary>
                  <pre className="sql">{msg.sql_candidate}</pre>
                </details>
              )}
              {err && <div className="banner error">{err}</div>}
            </div>
          )}

          {tab === 'rules' && (
            <div className="tab-body">
              {(msg.rules || []).length === 0 ? (
                <div className="muted">Модель не ссылалась на правила и метрики базы знаний.</div>
              ) : (
                <ul>
                  {msg.rules.map((r: any) => (
                    <li key={r.kind + r.key}><b>{r.title}</b> — <span className="code">{r.kind}:{r.key}</span>, версия {r.version}</li>
                  ))}
                </ul>
              )}
              {msg.meta && msg.meta.kb_snapshot && msg.meta.kb_snapshot.taken_at && (
                <div className="muted small">Снимок БЗ: {msg.meta.kb_snapshot.taken_at}, активных записей: {(msg.meta.kb_snapshot.active_entries || []).length}</div>
              )}
            </div>
          )}
        </>
      )}
    </div>
  );
}

function ChartView({ chart }: any) {
  const data = (chart.points || []).map((p: any) => ({ name: String(p[0]), value: Number(p[1]) || 0 }));
  if (chart.type === 'line') {
    return (
      <ResponsiveContainer width="100%" height={320}>
        <LineChart data={data} margin={{ top: 10, right: 20, bottom: 10, left: 10 }}>
          <CartesianGrid strokeDasharray="3 3" />
          <XAxis dataKey="name" />
          <YAxis />
          <Tooltip />
          <Line type="monotone" dataKey="value" name={chart.y} stroke="#2563eb" strokeWidth={2} dot={false} />
        </LineChart>
      </ResponsiveContainer>
    );
  }
  if (chart.type === 'pie') {
    return (
      <ResponsiveContainer width="100%" height={320}>
        <PieChart>
          <Pie data={data} dataKey="value" nameKey="name" label>
            {data.map((_: any, i: number) => <Cell key={i} fill={COLORS[i % COLORS.length]} />)}
          </Pie>
          <Tooltip />
        </PieChart>
      </ResponsiveContainer>
    );
  }
  return (
    <ResponsiveContainer width="100%" height={320}>
      <BarChart data={data} margin={{ top: 10, right: 20, bottom: 10, left: 10 }}>
        <CartesianGrid strokeDasharray="3 3" />
        <XAxis dataKey="name" />
        <YAxis />
        <Tooltip />
        <Bar dataKey="value" name={chart.y} fill="#2563eb" />
      </BarChart>
    </ResponsiveContainer>
  );
}
