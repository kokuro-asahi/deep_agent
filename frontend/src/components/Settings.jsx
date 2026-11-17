import React from 'react';
import { EXAMPLE_PROMPT, ROLES } from '../workspace.js';

export function RoleOptions() {
  return ROLES.map(([value, label]) => <option key={value} value={value}>{label}</option>);
}

export default function Settings({ state, workspace }) {
  const locked = !state.user || state.loggingOut || state.admin.open;
  const disabled = locked || state.busy;
  const hasThread = !!state.threadId.trim();
  const promptDisabled = disabled || hasThread || !!state.agentRole;
  return <>
    <aside id="settingsPanel" className={`sidebar settings-sidebar${state.settingsOpen ? ' open' : ''}`} aria-label="Agent 配置"
      aria-hidden={!state.settingsOpen} inert={locked || !state.settingsOpen}>
      <header className="settings-header"><div><span>WORKSPACE</span><h1>Agent 配置</h1></div>
        <button className="close-settings" type="button" aria-label="关闭设置" onClick={() => workspace.configure({ settingsOpen: false })}>×</button></header>
      <section className="settings-intro"><div className="agent-orb"><span>✦</span></div><div><strong>通用 Agent</strong><p>可按任务配置角色、指令和技能。</p></div></section>
      <section className="panel">
        <label><span>User ID</span><input placeholder="请先登录" readOnly autoComplete="off" value={state.user?.user_id || ''} /></label>
        <label><span>Thread ID</span><input placeholder="新对话会自动创建" autoComplete="off" value={state.threadId}
          disabled={disabled} onChange={(event) => workspace.configure({ threadId: event.target.value })} /></label>
        <label><span>Agent Role</span><select value={state.agentRole} disabled={disabled || hasThread}
          onChange={(event) => workspace.configure({ agentRole: event.target.value })}><RoleOptions /></select></label>
        <label className={promptDisabled ? 'disabled' : ''}><span>系统指令</span><textarea rows="5" value={state.agentPrompt}
          disabled={promptDisabled} placeholder={hasThread ? '已有 Thread ID 时沿用创建会话时的系统提示词'
            : state.agentRole ? '选择 custom prompt 后可填写' : '这里会作为新会话的系统提示词'}
          onChange={(event) => workspace.configure({ agentPrompt: event.target.value })} /></label>
      </section>
      <section className="panel skill-picker" aria-labelledby="skillPickerLabel"><div className="section-label"><span id="skillPickerLabel">启用技能</span><small>只在新建对话时可选</small></div>
        <div className={`skill-options${hasThread ? ' disabled' : ''}`}>
          {!state.user ? '登录后加载技能列表' : state.skillsError || (!state.skills.length && '当前没有可用技能。')}
          {state.skills.map((skill) => <label className="skill-option" key={skill.id}><input type="checkbox" value={skill.id}
            checked={state.selectedSkills.includes(skill.id)} disabled={disabled || hasThread} onChange={(event) => workspace.configure({ selectedSkills:
              event.target.checked ? [...state.selectedSkills, skill.id] : state.selectedSkills.filter((id) => id !== skill.id) })} />
            <span><strong>{skill.name}</strong><small>{skill.description}</small></span></label>)}
        </div>
      </section>
      <section className="panel actions"><button type="button" disabled={locked} onClick={workspace.newThread}>开始新的对话</button>
        <button className="secondary-button" type="button" disabled={disabled || hasThread} onClick={() => workspace.configure({
          agentRole: '', agentPrompt: EXAMPLE_PROMPT })}>使用示例指令</button></section>
      <section className="panel meta"><div><span>Run</span><strong>{state.runId}</strong></div><div><span>状态</span><strong>{state.status}</strong></div></section>
    </aside>
    <div className={`settings-backdrop${state.settingsOpen ? ' show' : ''}`} onClick={() => workspace.configure({ settingsOpen: false })} />
  </>;
}
