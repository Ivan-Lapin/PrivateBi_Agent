import React, { useEffect, useState } from 'react';
import { get, post, put } from '../api';

const INT_FIELDS: [string, string][] = [
  ['import_max_file_mb', 'Макс. размер файла, МБ'],
  ['import_max_rows', 'Макс. строк в наборе'],
  ['import_max_columns', 'Макс. столбцов'],
  ['import_max_sheets', 'Макс. листов XLSX'],
  ['import_max_total_mb', 'Суммарный объём импортов, МБ'],
  ['sql_timeout_seconds', 'Таймаут SQL, с'],
  ['sql_max_rows', 'Макс. строк результата'],
  ['sql_max_result_mb', 'Макс. объём результата, МБ'],
  ['sql_max_concurrency', 'Параллельных SQL'],
  ['chat_history_turns', 'Реплик истории чата в контексте'],
];
const BOOL_FIELDS: [string, string][] = [
  ['business_can_edit_sql', 'Бизнес-пользователь может редактировать SQL'],
  ['allow_auto_execute', 'Автоматически выполнять безопасный SQL'],
  ['chat_store_rows', 'Хранить строки результата в чате'],
];

export default function Settings() {
  const [llm, setLlm] = useState<any>({ provider: 'ollama', base_url: '', model: '', temperature: 0.1, timeout_s: 120, max_tokens: 1024, api_key: '', clear_api_key: false, is_active: true });
  const [meta, setMeta] = useState<any>(null);
  const [test, setTest] = useState<any>(null);
  const [sys, setSys] = useState<any>(null);
  const [forbiddenText, setForbiddenText] = useState('');
  const [status, setStatus] = useState<any>(null);
  const [msg, setMsg] = useState('');
  const [err, setErr] = useState('');
  const [busy, setBusy] = useState(false);

  async function load() {
    try {
      const [c, s, st] = await Promise.all([get('/api/settings/llm'), get('/api/system/settings'), get('/api/system/status')]);
      setMeta(c); setSys(s); setStatus(st);
      setForbiddenText((s.sql_forbidden_functions || []).join(', '));
      setLlm((f: any) => ({ ...f, provider: c.provider, base_url: c.base_url, model: c.model, temperature: c.temperature, timeout_s: c.timeout_s, max_tokens: c.max_tokens, is_active: c.is_active, api_key: '', clear_api_key: false }));
    } catch (e: any) { setErr(e.message); }
  }
  useEffect(() => { load(); }, []);

  async function saveLlm() {
    setBusy(true); setErr(''); setMsg('');
    try {
      await put('/api/settings/llm', {
        provider: llm.provider, base_url: llm.base_url, model: llm.model,
        temperature: Number(llm.temperature), timeout_s: Number(llm.timeout_s), max_tokens: Number(llm.max_tokens),
        api_key: llm.api_key || null, clear_api_key: llm.clear_api_key, is_active: llm.is_active,
      });
      setMsg('Настройки модели сохранены. Нажмите «Проверить соединение».');
      await load();
    } catch (e: any) { setErr(e.message); }
    setBusy(false);
  }

  async function testLlm() {
    setBusy(true); setErr(''); setTest(null);
    try {
      setTest(await post('/api/settings/llm/test', {
        provider: llm.provider, base_url: llm.base_url, model: llm.model,
        timeout_s: Number(llm.timeout_s), api_key: llm.api_key || null,
      }));
      await load();
    } catch (e: any) { setErr(e.message); }
    setBusy(false);
  }

  async function saveSys() {
    setBusy(true); setErr(''); setMsg('');
    try {
      const body: any = {};
      INT_FIELDS.forEach(([k]) => { body[k] = Number(sys[k]); });
      BOOL_FIELDS.forEach(([k]) => { body[k] = !!sys[k]; });
      body.sql_forbidden_functions = forbiddenText.split(',').map((x) => x.trim().toLowerCase()).filter(Boolean);
      setSys(await put('/api/system/settings', body));
      setMsg('Параметры системы сохранены.');
    } catch (e: any) { setErr(e.message); }
    setBusy(false);
  }

  return (
    <div>
      {err && <div className="banner error">{err}</div>}
      {msg && <div className="banner info">{msg}</div>}

      <div className="card">
        <h2>Локальная LLM (Ollama / vLLM, OpenAI-совместимый endpoint)</h2>
        {meta && (
          <div className="muted small">
            {meta.configured ? 'Настроено' : 'Не настроено'} · ключ доступа: {meta.has_api_key ? 'сохранён' : 'нет'}
            {meta.last_test_ok === true && ` · последний тест: OK (${meta.last_test_code}, ${meta.last_test_ms} мс)`}
            {meta.last_test_ok === false && ` · последний тест: ошибка (${meta.last_test_code}: ${meta.last_test_message})`}
          </div>
        )}
        <div className="row gap wrap">
          <label style={{ width: 170 }}>Провайдер
            <select value={llm.provider} onChange={(e) => setLlm({ ...llm, provider: e.target.value })}>
              <option value="ollama">Ollama</option><option value="vllm">vLLM</option><option value="openai_compatible">OpenAI-совместимый</option>
            </select>
          </label>
          <label style={{ flex: 2, minWidth: 240 }}>Base URL<input value={llm.base_url} onChange={(e) => setLlm({ ...llm, base_url: e.target.value })} placeholder="http://host.docker.internal:11434" /></label>
          <label style={{ flex: 1, minWidth: 180 }}>Модель<input value={llm.model} onChange={(e) => setLlm({ ...llm, model: e.target.value })} placeholder="qwen2.5-coder:7b" /></label>
        </div>
        <div className="row gap wrap">
          <label style={{ width: 130 }}>temperature<input value={llm.temperature} onChange={(e) => setLlm({ ...llm, temperature: e.target.value })} /></label>
          <label style={{ width: 130 }}>таймаут, с<input value={llm.timeout_s} onChange={(e) => setLlm({ ...llm, timeout_s: e.target.value })} /></label>
          <label style={{ width: 130 }}>max_tokens<input value={llm.max_tokens} onChange={(e) => setLlm({ ...llm, max_tokens: e.target.value })} /></label>
          <label style={{ flex: 1, minWidth: 200 }}>Ключ доступа (необязательно)<input type="password" value={llm.api_key} onChange={(e) => setLlm({ ...llm, api_key: e.target.value })} placeholder={meta && meta.has_api_key ? 'сохранён — оставьте пустым' : 'не задан'} /></label>
        </div>
        <div className="row gap wrap">
          <label className="row gap" style={{ margin: 0 }}><input type="checkbox" style={{ width: 'auto' }} checked={llm.is_active} onChange={(e) => setLlm({ ...llm, is_active: e.target.checked })} /><span>Провайдер активен</span></label>
          {meta && meta.has_api_key && <label className="row gap" style={{ margin: 0 }}><input type="checkbox" style={{ width: 'auto' }} checked={llm.clear_api_key} onChange={(e) => setLlm({ ...llm, clear_api_key: e.target.checked })} /><span>удалить сохранённый ключ</span></label>}
        </div>
        {test && (
          <div className={'banner ' + (test.ok ? 'info' : 'error')}>
            <b>{test.ok ? 'Соединение установлено' : 'Ошибка соединения'}:</b> {test.message} <span className="code">({test.code})</span>, {test.duration_ms} мс
            {test.models && test.models.length > 0 && <div className="small">Модели на endpoint: {test.models.join(', ')}</div>}
          </div>
        )}
        <div className="row gap" style={{ marginTop: 8 }}>
          <button className="primary" onClick={saveLlm} disabled={busy || !llm.base_url || !llm.model}>Сохранить</button>
          <button onClick={testLlm} disabled={busy || !llm.base_url || !llm.model}>Проверить соединение</button>
        </div>
      </div>

      {sys && (
        <div className="card">
          <h2>Лимиты и параметры хранения</h2>
          <div className="row gap wrap">
            {INT_FIELDS.map(([k, label]) => (
              <label key={k} style={{ width: 230 }}>{label}<input value={sys[k]} onChange={(e) => setSys({ ...sys, [k]: e.target.value })} /></label>
            ))}
          </div>
          {BOOL_FIELDS.map(([k, label]) => (
            <label key={k} className="row gap" style={{ margin: '6px 0' }}><input type="checkbox" style={{ width: 'auto' }} checked={!!sys[k]} onChange={(e) => setSys({ ...sys, [k]: e.target.checked })} /><span>{label}</span></label>
          ))}
          <label>Дополнительно запрещённые функции SQL (через запятую)
            <input value={forbiddenText} onChange={(e) => setForbiddenText(e.target.value)} placeholder="например: dblink, lo_import" />
          </label>
          <button className="primary" onClick={saveSys} disabled={busy}>Сохранить параметры</button>
        </div>
      )}

      {status && (
        <div className="card">
          <h2>Технический статус</h2>
          <div className="row gap wrap">
            <span>Версия: <b>{status.version}</b></span>
            <span>БД приложения: <b>{status.db}</b></span>
            <span>LLM: <b>{status.llm.configured ? 'настроена' : 'не настроена'}</b> ({status.llm.model || '—'}), последний тест: {status.llm.last_test_ok === true ? 'OK' : status.llm.last_test_ok === false ? 'ошибка' : '—'}</span>
          </div>
          <div className="muted small" style={{ marginTop: 4 }}>
            Пользователей: {status.counts.users} · источников: {status.counts.sources} · наборов: {status.counts.datasets} · активных записей БЗ: {status.counts.kb_active} · событий журнала: {status.counts.audit_events}
          </div>
        </div>
      )}
    </div>
  );
}
