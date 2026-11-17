import React, { useEffect, useRef, useState } from 'react';
import { useModal } from './Modal.jsx';

const newAccount = () => ({ username: '', password: '', access_level: 1, is_admin: false, is_active: true });
const LEVELS = { 1: '初级', 2: '中级', 3: '高级' };

export default function AdminPanel({ state, workspace }) {
  const { admin, user } = state;
  const [editingId, setEditingId] = useState(null), [values, setValues] = useState(newAccount);
  const [search, setSearch] = useState(admin.query);
  const username = useRef(null), modal = useModal(() => workspace.closeAdmin());
  const self = editingId === user.user_id;
  function edit(account) {
    if (admin.saving) return;
    setEditingId(account?.user_id || null);
    setValues(account ? { username: account.username, password: '', access_level: account.access_level,
      is_admin: account.is_admin, is_active: account.is_active } : newAccount());
    username.current?.focus();
  }
  useEffect(() => { setEditingId(null); setValues(newAccount()); }, [admin.revision]);
  useEffect(() => { setSearch(admin.query); }, [admin.query, admin.revision]);
  const change = (key) => (event) => setValues({ ...values, [key]: event.target.type === 'checkbox' ? event.target.checked : event.target.value });
  async function submit(event) {
    event.preventDefault();
    const body = { ...values, username: values.username.trim(), access_level: Number(values.access_level) };
    if (!body.password) delete body.password;
    // Clear the password as soon as it has been submitted, including failures.
    setValues({ ...values, password: '' });
    await workspace.saveAccount(body, editingId);
  }
  return <div id="adminPanel" className="admin-panel" role="dialog" aria-modal="true" aria-labelledby="adminTitle" ref={modal}
    onClick={(event) => { if (event.target === event.currentTarget) workspace.closeAdmin(); }}>
    <section className="admin-card">
      <header className="admin-header"><div><h1 id="adminTitle">账户与权限管理</h1><p>管理登录账号、访问等级和账号状态。</p></div>
        <button className="close-settings" type="button" aria-label="关闭账户管理" disabled={admin.saving} onClick={workspace.closeAdmin}>×</button></header>
      <p className="admin-notice">访问等级目前仅保存配置，尚未限制知识库检索范围。</p>
      {admin.error && <div className="login-error" role="alert">{admin.error}</div>}
      <div className="admin-status" role="status">{admin.notice}</div>
      <div className="admin-layout">
        <section className="admin-list" aria-label="账号列表">
          <form className="admin-toolbar" onSubmit={(event) => { event.preventDefault(); void workspace.loadAccounts(0, search.trim()); }}>
            <input type="search" placeholder="搜索账号" aria-label="搜索账号" maxLength="100" value={search}
              onChange={(event) => setSearch(event.target.value)} disabled={admin.saving} />
            <button type="submit" disabled={admin.saving}>查询</button><button id="adminNew" type="button" disabled={admin.saving} onClick={() => edit()}>新增账号</button>
          </form>
          <div className="admin-table-wrap"><table className="admin-table"><thead><tr>{['账号', '访问等级', '身份', '状态', '最近登录', '操作'].map((label) => <th key={label}>{label}</th>)}</tr></thead>
            <tbody>{admin.users.length ? admin.users.map((account) => <tr key={account.user_id}>
              <td>{account.username}</td><td>{LEVELS[account.access_level]}</td><td>{account.is_admin ? '管理员' : '普通用户'}</td>
              <td>{account.is_active ? '启用' : '停用'}</td><td>{account.last_login_at ? new Date(account.last_login_at).toLocaleString('zh-CN', { hour12: false }) : '尚未登录'}</td>
              <td><button type="button" disabled={admin.saving} onClick={() => edit(account)}>编辑</button></td>
            </tr>) : <tr><td colSpan="6">没有匹配的账号</td></tr>}</tbody>
          </table></div>
          <div className="admin-pagination"><span>{admin.loading ? '正在加载账号…'
            : `共 ${admin.total} 个账号 · 第 ${Math.floor(admin.offset / 20) + 1}/${Math.max(1, Math.ceil(admin.total / 20))} 页`}</span>
            <div><button type="button" disabled={admin.saving || admin.loading || admin.offset === 0} onClick={() => workspace.loadAccounts(Math.max(0, admin.offset - 20))}>上一页</button>
              <button type="button" disabled={admin.saving || admin.loading || admin.offset + 20 >= admin.total} onClick={() => workspace.loadAccounts(admin.offset + 20)}>下一页</button></div>
          </div>
        </section>
        <form className="account-form" aria-labelledby="accountFormTitle" aria-busy={admin.saving} onSubmit={submit}>
          <h2 id="accountFormTitle">{editingId ? '编辑账号' : '新增账号'}</h2>
          <label>账号<input ref={username} name="username" required maxLength="100" autoComplete="off" placeholder="请输入登录账号"
            value={values.username} onChange={change('username')} disabled={admin.saving} /></label>
          <label>{editingId ? '重置密码（选填）' : '初始密码'}<input name="password" type="password" required={!editingId}
            maxLength="1024" autoComplete="new-password" placeholder={editingId ? '留空则保留原密码' : '请输入初始密码'}
            value={values.password} onChange={change('password')} disabled={admin.saving} /></label>
          <label>访问等级<select value={values.access_level} onChange={change('access_level')} disabled={admin.saving}>
            {Object.entries(LEVELS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>
          <label className="account-check"><input type="checkbox" checked={values.is_admin} onChange={change('is_admin')} disabled={admin.saving || self} />管理员</label>
          <label className="account-check"><input type="checkbox" checked={values.is_active} onChange={change('is_active')} disabled={admin.saving || self} />启用账号</label>
          <p className="account-hint">{self ? '不能停用当前账号或取消自己的管理员身份。重置自己的密码后需要重新登录。'
            : editingId ? '用户名修改后保留历史会话。重置密码或停用账号会注销该账号的登录状态。' : '新账号默认使用初级权限。'}</p>
          <div className="account-form-actions"><button type="submit" disabled={admin.saving || admin.loading}>
            {admin.saving ? '正在保存…' : editingId ? '保存修改' : '创建账号'}</button>
            <button type="button" disabled={admin.saving} onClick={() => edit()}>{editingId ? '取消编辑' : '清空'}</button></div>
        </form>
      </div>
    </section>
  </div>;
}
