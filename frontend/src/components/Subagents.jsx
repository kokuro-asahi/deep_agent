import React, { useEffect } from 'react';
import { Artifact } from './Messages.jsx';
import SubagentMonitor, { subtaskStatus } from './SubagentMonitor.jsx';
import { renderMarkdown } from '../markdown.js';

export const SUBTASK_LABELS = { pending: '排队中', running: '执行中', cancelling: '正在取消',
  completed: '已完成', failed: '失败', cancelled: '已取消' };

function taskPreview(instructions) {
  if (!instructions) return '自动分派任务';
  if (instructions.trimStart().startsWith('{')) {
    try {
      const { objective } = JSON.parse(instructions);
      if (typeof objective === 'string' && objective) return objective;
    } catch { /* Plain text instructions may also start with a brace. */ }
  }
  return instructions;
}

export default function Subagents({ state, workspace }) {
  useEffect(() => {
    if (!state.user || !state.threadId || !state.subagentsEnabled || state.loggingOut) return;
    let live = true, timer;
    async function tick() {
      await workspace.refreshSubtasks();
      if (live) timer = setTimeout(tick, 1000);
    }
    void tick();
    return () => { live = false; clearTimeout(timer); };
  }, [workspace, state.threadId, state.user?.user_id, state.subagentsEnabled, state.loggingOut]);
  if (!state.subagentsEnabled || !state.threadId || (!state.subtasks.length && !state.subtaskError)) return null;
  const active = state.subtasks.filter((task) => ['pending', 'running', 'cancelling'].includes(task.status)).length;
  const names = Object.fromEntries(state.subagentTypes.map((agent) => [agent.id, agent.name]));
  return <div className="subagents-slot"><section className="subagents-panel" aria-label="子 agent 任务">
    <header><strong>子 agent 任务{active ? ` · ${active} 项进行中` : ''}</strong>
      <span className="subtask-automation">自动分派与汇总</span></header>
    {state.subtaskError && <div className="subtask-sync-error" role="alert"><strong>子任务状态暂时无法更新</strong>
      <span>{state.subtasks.length ? '已保留上次同步的任务，正在自动重试。' : '正在自动重试，可继续查看对话。'}</span>
      <details><summary>错误详情</summary><p className="subtask-error">{state.subtaskError}</p></details>
      <button type="button" onClick={() => void workspace.refreshSubtasks()}>立即重试</button></div>}
    {!!state.subtasks.length && <div className="subtask-list">{state.subtasks.map((task, index) => <details className={`subtask-card ${task.status}`} key={task.task_id}>
        <summary className="subtask-heading"><span className="subtask-avatar" aria-hidden="true">{String(index + 1).padStart(2, '0')}</span>
          <span className="subtask-summary"><strong>{names[task.agent_name] || task.agent_name}</strong>
            <span className="subtask-preview">{taskPreview(task.instructions)}</span></span>
          <span className={`subtask-status ${task.status}`}>{subtaskStatus(task) || SUBTASK_LABELS[task.status] || task.status}</span><span className="subtask-chevron" aria-hidden="true">›</span></summary>
        <div className="subtask-detail">
        <SubagentMonitor task={task} />
        {task.progress && (!task.monitor || task.status !== 'running') && <p className="subtask-progress">{task.progress}</p>}
        {!!task.todos?.length && <ol className="subtask-todos">{task.todos.map((todo, index) => <li key={index}>
          {todo.status === 'completed' ? '✓' : todo.status === 'in_progress' ? '…' : '○'} {todo.content}</li>)}</ol>}
        {task.error && <p className="subtask-error">{task.error}</p>}
        <span className="subtask-detail-label">任务指令</span><p className="subtask-instructions">{task.instructions}</p>
        {task.result && <details><summary>查看结果</summary><div className="markdown" dangerouslySetInnerHTML={{ __html: renderMarkdown(task.result) }} /></details>}
        {task.artifacts?.map((artifact, index) => <Artifact key={artifact.artifact_id || index} block={artifact} />)}
        </div>
      </details>)}</div>}
  </section></div>;
}
