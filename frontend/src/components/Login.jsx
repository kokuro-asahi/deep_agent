import React, { useEffect, useRef, useState } from 'react';
import { useModal } from './Modal.jsx';

export default function Login({ state, workspace }) {
  const [username, setUsername] = useState(''), [password, setPassword] = useState('');
  const usernameRef = useRef(null), passwordRef = useRef(null), modal = useModal();
  const busy = state.checking || state.loginBusy;
  useEffect(() => { if (!busy) usernameRef.current?.focus(); }, [state.checking]);
  async function submit(event) {
    event.preventDefault();
    if (busy) return;
    const submittedPassword = password;
    setPassword('');
    await workspace.login(username, submittedPassword);
    passwordRef.current?.focus();
  }
  return <div id="loginOverlay" className="login-overlay" role="dialog" aria-modal="true" aria-labelledby="loginTitle" ref={modal}>
    <form id="loginForm" className="login-card" aria-busy={busy} onSubmit={submit}>
      <div className="orb-mark"><i /><i /><i /></div><p>ORBiS WORKSPACE</p>
      <h1 id="loginTitle">登录你的工作区</h1><span>使用账号和密码登录，继续你的 Agent 对话。</span>
      <label htmlFor="loginUsername">账号<input id="loginUsername" name="username" ref={usernameRef} required maxLength="100"
        value={username} onChange={(event) => setUsername(event.target.value)} placeholder="请输入账号" autoComplete="username"
        autoCapitalize="none" spellCheck="false" disabled={busy} /></label>
      <label htmlFor="loginPassword">密码<input id="loginPassword" name="password" ref={passwordRef} type="password" required maxLength="1024"
        value={password} onChange={(event) => setPassword(event.target.value)} placeholder="请输入密码" autoComplete="current-password" disabled={busy} /></label>
      {state.loginError && <div className="login-error" role="alert">{state.loginError}</div>}
      <div className="login-status" role="status">{state.checking ? '正在检查登录状态…' : state.loginBusy ? '正在验证账号…' : ''}</div>
      <button type="submit" disabled={busy}><span>{state.checking ? '正在检查…' : state.loginBusy ? '正在登录…' : '登录工作区'}</span><b aria-hidden="true">→</b></button>
    </form>
  </div>;
}
