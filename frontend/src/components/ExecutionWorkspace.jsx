import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { Messages, TaskPlan, ToolMessage } from './Messages.jsx';
import Subagents from './Subagents.jsx';
import useExecutionResize from '../useExecutionResize.js';

export default function ExecutionWorkspace({ state, workspace, children }) {
  const [preference, setPreference] = useState(null);
  const [selectedTab, setSelectedTab] = useState(null);
  const [focusVersion, setFocusVersion] = useState(0);
  const [wide, setWide] = useState(() => typeof window.matchMedia !== 'function' || window.matchMedia('(min-width: 1200px)').matches);
  const toggle = useRef(null), panel = useRef(null), tabRefs = useRef([]);
  const tools = state.messages.filter((message) => message.role === 'tool');
  const tasks = state.subagentsEnabled ? state.subtasks : [];
  const completed = state.plan.todos.filter((todo) => todo.status === 'completed').length;
  const active = tasks.filter((task) => ['pending', 'running', 'cancelling'].includes(task.status)).length;
  const currentRun = state.runId && state.runId !== '-';
  const visibleTasks = currentRun ? tasks.filter(task => task.parent_run_id === state.runId) : tasks;
  const runningCount = visibleTasks.filter(task => task.status === 'running').length;
  const queuedCount = visibleTasks.filter(task => task.status === 'pending').length;
  const counts = [
    state.plan.todos.length && `${completed}/${state.plan.todos.length} 步`,
    visibleTasks.length && `${currentRun ? '本轮' : '会话'}子任务 ${visibleTasks.length}`,
    runningCount && `${runningCount} 执行中`,
    queuedCount && `${queuedCount} 排队中`,
  ].filter(Boolean).join(' · ');
  const hasDetails = !!(state.plan.todos.length || tasks.length || tools.length || state.subtaskError);
  const hasWork = hasDetails || ['running', 'cancelling', 'cancelled', 'failed'].includes(state.plan.status);
  const open = preference ?? (hasDetails && wide && !state.workspaceFiles.open);
  const resize = useExecutionResize(open, () => setPreference(true));
  const tab = selectedTab || (state.plan.todos.length || state.plan.status === 'running' ? 'plan' : tasks.length ? 'agents' : 'activity');
  const tabs = [{ id: 'plan', label: '执行计划', count: state.plan.todos.length },
    { id: 'agents', label: '子 Agent', count: tasks.length }, { id: 'activity', label: '工具记录', count: tools.length }];
  const failed = state.plan.status === 'failed' || tasks.some((task) => task.status === 'failed');
  const stopping = state.plan.status === 'cancelling', stopped = state.plan.status === 'cancelled';
  const running = !stopped && (state.busy || active > 0 || state.plan.status === 'running');
  const status = stopping ? '正在停止' : stopped ? '已停止' : running ? '执行中' : failed ? '运行中断' : state.plan.status === 'completed' ? '本轮已结束' : '执行记录';
  const current = state.plan.todos.find((todo) => todo.status === 'in_progress');
  const description = stopping ? '正在结束本轮任务及其子 Agent…' : stopped ? '已保留生成内容和文件' : running ? current?.content || state.plan.label : '查看计划、分工与工具记录';
  function close() { setPreference(false); toggle.current?.focus(); }
  useEffect(() => {
    if (typeof window.matchMedia !== 'function') return;
    const query = window.matchMedia('(min-width: 1200px)');
    const update = () => setWide(query.matches);
    query.addEventListener('change', update);
    return () => query.removeEventListener('change', update);
  }, []);
  useEffect(() => {
    if (!open) return;
    const escape = (event) => {
      if (event.key === 'Escape' && !state.settingsOpen && !state.admin.open && !state.workspaceFiles.open) {
        setPreference(false); toggle.current?.focus();
      }
    };
    document.addEventListener('keydown', escape);
    return () => document.removeEventListener('keydown', escape);
  }, [open, state.settingsOpen, state.admin.open, state.workspaceFiles.open]);
  function inspectActivity() {
    setSelectedTab('activity'); setPreference(true);
    setFocusVersion((version) => version + 1);
  }
  useLayoutEffect(() => { if (focusVersion) panel.current?.focus(); }, [focusVersion]);
  return <div className="execution-workspace">
    {hasWork && <div className="execution-summary">
      <button ref={toggle} className="execution-toggle" type="button" aria-expanded={open} aria-controls="executionPanel"
        onClick={() => setPreference(!open)}>
        <span className={`execution-indicator${running ? ' running' : failed && !stopped ? ' failed' : ''}`} aria-hidden="true">{running ? '' : stopped ? '■' : failed ? '!' : '✓'}</span>
        <strong>{status}</strong><span className="execution-summary-description">{description}</span>
        <span className="execution-summary-count">{counts}</span>
        <span className="execution-toggle-label">{open ? '收起详情' : '执行详情'} <span aria-hidden="true">{open ? '›' : '‹'}</span></span>
      </button>
    </div>}
    <div className={`conversation-stage${open ? ' execution-open' : ''}${resize.resizing ? ' execution-resizing' : ''}`}
      ref={resize.stageRef} style={{ '--execution-panel-width': `${resize.width}px` }}>
      <div className="conversation-main">
        <Messages messages={state.messages} threadId={state.threadId} onInspectActivity={inspectActivity}
          runId={state.runId} onFirstTextRendered={workspace.markFirstTextRendered} />
        {children}
      </div>
      {open && <button className="execution-backdrop" type="button" aria-label="关闭执行详情遮罩" onClick={close} />}
      {hasWork && <div className="execution-resize-handle" {...resize.separatorProps}><span aria-hidden="true" /></div>}
      <aside id="executionPanel" className="execution-panel" aria-label="执行详情" tabIndex="-1" ref={panel} hidden={!open}>
        <header className="execution-panel-header"><div><span className="execution-eyebrow">AGENT WORKSPACE</span><h2>执行详情</h2></div>
          <button type="button" className="execution-close" aria-label="收起执行详情" onClick={close}>×</button></header>
        <div className="execution-tabs" role="tablist" aria-label="执行详情分类">{tabs.map((item, index) => <button
          type="button" role="tab" key={item.id} id={`execution-tab-${item.id}`} aria-selected={tab === item.id}
          aria-controls={`execution-${item.id}`} tabIndex={tab === item.id ? 0 : -1} ref={(node) => { tabRefs.current[index] = node; }}
          onClick={() => setSelectedTab(item.id)} onKeyDown={(event) => {
            const next = event.key === 'ArrowRight' ? (index + 1) % tabs.length : event.key === 'ArrowLeft' ? (index + tabs.length - 1) % tabs.length
              : event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1 : -1;
            if (next < 0) return;
            event.preventDefault(); setSelectedTab(tabs[next].id); tabRefs.current[next]?.focus();
          }}>{item.label}<span>{item.count}</span></button>)}</div>
        <div className="execution-panel-body">
          <section id="execution-plan" role="tabpanel" aria-labelledby="execution-tab-plan" hidden={tab !== 'plan'}>
            {state.plan.todos.length || ['running', 'cancelling', 'cancelled'].includes(state.plan.status) ? <TaskPlan plan={state.plan} />
              : <p className="execution-empty">暂时没有执行计划，Agent 拆解任务后会显示在这里。</p>}
          </section>
          <section id="execution-agents" role="tabpanel" aria-labelledby="execution-tab-agents" hidden={tab !== 'agents'}>
            <Subagents state={state} workspace={workspace} />
            {!tasks.length && !state.subtaskError && <p className="execution-empty">{state.subagentsEnabled ? '需要协作时，Agent 会自动分派任务，并在完成后汇总结果。' : '当前未启用子 Agent。'}</p>}
          </section>
          <section id="execution-activity" role="tabpanel" aria-labelledby="execution-tab-activity" hidden={tab !== 'activity'}>
            {tools.length ? <div className="execution-activity-list">{tools.map((message) => <ToolMessage key={message.id} message={message} />)}</div>
              : <p className="execution-empty">工具调用和搜索结果会显示在这里。</p>}
          </section>
        </div>
        <footer className="execution-panel-footer"><span aria-hidden="true">✦</span> 执行过程实时更新，汇总结果显示在对话中</footer>
      </aside>
    </div>
  </div>;
}
