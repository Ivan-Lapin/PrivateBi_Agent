import React, { useEffect, useState } from 'react';
import { get, patch, post } from '../api';

const ROLES = ['admin', 'analyst', 'business', 'support'];
const ROLE_LABEL: Record<string, string> = { admin: 'администратор заказчика', analyst: 'аналитик', business: 'бизнес-пользователь', support: 'поддержка PrivateBI' };

export default function Users() {
  const [list, setList] = useState<any[]>([]);
  const [form, setForm] = useState<any>({ email: '', full_name: '', password: '', roles: ['business'] });
  const [msg, setMsg] = useState('');
  const [err, setErr] = useState('');

  async function load() { try { setList(await get('/api/users')); } catch (e: any) { setErr(e.message); } }
  useEffect(() => { load(); }, []);

  function toggleRole(r: string) {
    setForm((f: any) => ({ ...f, roles: f.roles.includes(r) ? f.roles.filter((x: string) => x !== r) : [...f.roles, r] }));
  }
  async function create() {
    setErr(''); setMsg('');
    try {
      const u = await post('/api/users', { ...form, email: form.email.trim().toLowerCase() });
      setMsg(`Пользователь ${u.email} создан (${u.roles.join(', ')}); при первом входе попросите сменить пароль.`);
      setForm({ email: '', full_name: '', password: '', roles: ['business'] });
      await load();
    } catch (e: any) { setErr(e.message); }
  }
  async function toggleActive(u: any) {
    try { await patch(`/api/users/${u.id}`, { is_active: !u.is_active }); await load(); }
    catch (e: any) { setErr(e.message); }
  }
  async function resetPassword(u: any) {
    const pw = window.prompt(`Новый пароль для ${u.email} (не короче 10 символов, заглавные/строчные буквы и цифра)`);
    if (!pw) return;
    try { await patch(`/api/users/${u.id}`, { new_password: pw }); setMsg('Пароль изменён'); }
    catch (e: any) { setErr(e.message); }
  }
  async function editRoles(u: any) {
    const cur = (u.roles || []).join(', ');
    const next = window.prompt(`Роли для ${u.email} через запятую: ${ROLES.join(', ')}`, cur);
    if (!next) return;
    const roles = next.split(',').map((x) => x.trim()).filter(Boolean);
    try { await patch(`/api/users/${u.id}`, { roles }); await load(); setMsg('Роли обновлены'); }
    catch (e: any) { setErr(e.message); }
  }

  return (
    <div>
      {err && <div className="banner error">{err}</div>}
      {msg && <div className="banner info">{msg}</div>}
      <div className="card">
        <h2>Пользователи и роли</h2>
        <div className="table-wrap">
          <table>
            <thead><tr><th>Email</th><th>Имя</th><th>Роли</th><th>Активен</th><th>Права</th><th /></tr></thead>
            <tbody>
              {list.map((u: any) => (
                <tr key={u.id}>
                  <td>{u.email}</td>
                  <td>{u.full_name}</td>
                  <td>{u.roles.map((r: string) => ROLE_LABEL[r] || r).join(', ')}</td>
                  <td>{u.is_active ? 'да' : 'нет'}</td>
                  <td className="small muted">{(u.permissions || []).join(', ')}</td>
                  <td className="row gap wrap">
                    <button onClick={() => editRoles(u)}>Роли</button>
                    <button onClick={() => resetPassword(u)}>Сменить пароль</button>
                    <button className={u.is_active ? 'danger' : ''} onClick={() => toggleActive(u)}>{u.is_active ? 'Отключить' : 'Включить'}</button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
      <div className="card">
        <h2>Новый пользователь</h2>
        <div className="row gap wrap">
          <label style={{ flex: 1, minWidth: 200 }}>Email<input value={form.email} onChange={(e) => setForm({ ...form, email: e.target.value })} /></label>
          <label style={{ flex: 1, minWidth: 200 }}>Имя<input value={form.full_name} onChange={(e) => setForm({ ...form, full_name: e.target.value })} /></label>
          <label style={{ flex: 1, minWidth: 200 }}>Пароль<input type="password" value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} /></label>
        </div>
        <div className="row gap wrap" style={{ marginTop: 6 }}>
          {ROLES.map((r) => (
            <label key={r} className="row gap" style={{ margin: 0 }}>
              <input type="checkbox" style={{ width: 'auto' }} checked={form.roles.includes(r)} onChange={() => toggleRole(r)} />
              <span>{ROLE_LABEL[r]}</span>
            </label>
          ))}
        </div>
        <div className="muted small" style={{ marginTop: 4 }}>Пароль: не короче 10 символов, заглавные и строчные буквы, цифра. При первом входе пользователю будет предложено сменить пароль.</div>
        <div style={{ marginTop: 8 }}>
          <button className="primary" onClick={create} disabled={!form.email || !form.password || form.roles.length === 0}>Создать пользователя</button>
        </div>
      </div>
    </div>
  );
}
