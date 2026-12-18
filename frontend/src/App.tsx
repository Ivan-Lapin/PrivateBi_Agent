import React, { useEffect, useState } from 'react';
import { get, post } from './api';
import Chats from './pages/Chats';
import Sources from './pages/Sources';
import Datasets from './pages/Datasets';
import Knowledge from './pages/Knowledge';
import Settings from './pages/Settings';
import Users from './pages/Users';
import Journal from './pages/Journal';

const SECTIONS: any[] = [
  { id: 'chats', label: 'Чаты' },
  { id: 'sources', label: 'Источники данных' },
  { id: 'datasets', label: 'Импортированные наборы' },
  { id: 'knowledge', label: 'База знаний' },
  { id: 'settings', label: 'Настройки модели и системы', perms: ['manage_llm', 'manage_settings'] },
  { id: 'users', label: 'Пользователи и роли', perms: ['manage_users'] },
  { id: 'journal', label: 'Журнал/диагностика', perms: ['view_audit'] },
];

export default function App() {
  const [loading, setLoading] = useState(true);
  const [needsSetup, setNeedsSetup] = useState(false);
  const [me, setMe] = useState<any>(null);
  const [page, setPage] = useState('chats');
  const [fatal, setFatal] = useState('');

  async function refresh() {
    setLoading(true);
    try {
      const st = await get('/api/setup/status');
      let user = null;
      try { user = await get('/api/auth/me'); } catch { user = null; }
      setNeedsSetup(!!st.needs_setup);
      setMe(user);
      setFatal('');
    } catch (e: any) {
      setFatal(e.message || 'Сервер недоступен');
    }
    setLoading(false);
  }
  useEffect(() => { refresh(); }, []);

  if (loading) return <div className="center">Загрузка…</div>;
  if (fatal) return <div className="center"><div className="banner error">{fatal}</div></div>;
  if (needsSetup) return <AuthScreen mode="setup" onDone={refresh} />;
  if (!me) return <AuthScreen mode="login" onDone={refresh} />;

  const perms: string[] = me.permissions || [];
  const visible = SECTIONS.filter((s) => !s.perms || s.perms.some((p) => perms.includes(p)));
  const current = visible.some((s) => s.id === page) ? page : 'chats';

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">PrivateBI <span>Agent</span></div>
        <nav className="nav">
          {visible.map((s) => (
            <button key={s.id} className={'nav-btn' + (current === s.id ? ' active' : '')} onClick={() => setPage(s.id)}>{s.label}</button>
          ))}
        </nav>
        <div className="userbox">
          <span>{me.full_name || me.email}</span>
          <span className="role-chip">{(me.roles || []).join(', ')}</span>
          <button onClick={async () => { try { await post('/api/auth/logout'); } catch {} setMe(null); }}>Выйти</button>
        </div>
      </header>
      <main className="content">
        {current === 'chats' && <Chats me={me} />}
        {current === 'sources' && <Sources perms={perms} />}
        {current === 'datasets' && <Datasets perms={perms} />}
        {current === 'knowledge' && <Knowledge perms={perms} />}
        {current === 'settings' && <Settings />}
        {current === 'users' && <Users />}
        {current === 'journal' && <Journal />}
      </main>
    </div>
  );
}

function AuthScreen({ mode, onDone }: { mode: 'setup' | 'login'; onDone: () => void }) {
  const [email, setEmail] = useState('');
  const [fullName, setFullName] = useState('Администратор');
  const [password, setPassword] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true); setError('');
    try {
      if (mode === 'setup') {
        await post('/api/setup/init', { email, full_name: fullName, password });
      }
      await post('/api/auth/login', { email, password });
      await onDone();
    } catch (err: any) {
      setError(err.message);
      setBusy(false);
    }
  }

  return (
    <div className="center">
      <form className="card auth" onSubmit={submit}>
        <h1>PrivateBI Agent</h1>
        <p className="muted">{mode === 'setup' ? 'Первичная настройка: создайте администратора.' : 'Вход в систему'}</p>
        {error && <div className="banner error">{error}</div>}
        <label>Email<input type="email" value={email} onChange={(e) => setEmail(e.target.value)} required /></label>
        {mode === 'setup' && <label>Имя<input value={fullName} onChange={(e) => setFullName(e.target.value)} /></label>}
        <label>Пароль<input type="password" value={password} onChange={(e) => setPassword(e.target.value)} required /></label>
        {mode === 'setup' && <div className="muted small">Не короче 10 символов, заглавные и строчные буквы, цифра.</div>}
        <div style={{ marginTop: 14 }}>
          <button className="primary full" disabled={busy}>{busy ? '…' : mode === 'setup' ? 'Создать и войти' : 'Войти'}</button>
        </div>
      </form>
    </div>
  );
}
