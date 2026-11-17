import React from 'react';
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import Subagents from '../src/components/Subagents.jsx';
import App from '../src/App.jsx';
import { deferred, jsonResponse, makeWorkspace, sse, user } from './helpers.js';

afterEach(cleanup);
const task = { task_id: 'sub_1', agent_name: 'writer', instructions: '写作任务', status: 'running',
  progress: '正在撰写', todos: [], artifacts: [], result: '' };

it('renders task progress, safe results and artifacts without manual controls', () => {
  const workspace = { refreshSubtasks: vi.fn() };
  const state = { user, threadId: 'chat', subagentsEnabled: true, subagentTypes: [{ id: 'writer', name: '内容撰写' }],
    subtasks: [task, { ...task, task_id: 'sub_2', status: 'completed', result: '<script>unsafe</script>',
      artifacts: [{ type: 'file', metadata: { url: 'https://example.com/result.pptx', file_name: '成果.pptx' } }] }], prompt: '', imageUrl: '' };
  const { container } = render(<Subagents state={state} workspace={workspace} />);
  expect(screen.getByText('子 agent 任务 · 1 项进行中')).toBeTruthy();
  expect(screen.queryByRole('button', { name: /取消/ })).toBeNull();
  expect(container.querySelector('script')).toBeNull();
  expect(screen.getByRole('link', { name: '下载 PPT' }).href).toBe('https://example.com/result.pptx');
  expect(screen.queryByRole('button', { name: '汇总结果' })).toBeNull();
  expect(screen.queryByRole('button', { name: '分派任务' })).toBeNull();
  expect(screen.getByText('自动分派与汇总')).toBeTruthy();
});

it('keeps the task area hidden when there are no automatic tasks', () => {
  const workspace = { refreshSubtasks: vi.fn() };
  const { container } = render(<Subagents workspace={workspace} state={{ user, threadId: 'chat', subagentsEnabled: true,
    subagentTypes: [{ id: 'general-purpose', name: '通用执行' }, { id: 'writer', name: '内容撰写' }],
    subtasks: [], prompt: '', imageUrl: '' }} />);
  expect(container.children).toHaveLength(0);
  expect(workspace.refreshSubtasks).toHaveBeenCalledOnce();
});

it('discards a late task list after switching conversations and clears it at logout', async () => {
  const pending = deferred();
  const app = makeWorkspace({ routes: { '/v1/threads/old/subtasks': () => pending.promise,
    '/v1/threads/new/subtasks': () => jsonResponse({ tasks: [task] }) } });
  await app.workspace.start(); app.workspace.configure({ threadId: 'old' });
  const loading = app.workspace.refreshSubtasks();
  await app.workspace.openThread({ thread_id: 'new' }); await app.workspace.refreshSubtasks();
  pending.resolve(jsonResponse({ tasks: [{ ...task, instructions: '旧会话私有内容' }] })); await loading;
  expect(app.state().subtasks).toEqual([task]);
  await app.workspace.logout(); expect(app.state().subtasks).toEqual([]);
});

it('prevents an older poll from overwriting a newer task result', async () => {
  const pending = deferred(); let polls = 0;
  const completed = { ...task, status: 'completed', result: '完成结果' };
  const app = makeWorkspace({ routes: { '/v1/threads/chat/subtasks': () => ++polls === 2
    ? pending.promise : jsonResponse({ tasks: [polls > 2 ? completed : task] }) } });
  await app.workspace.start(); app.workspace.configure({ threadId: 'chat' });
  await app.workspace.refreshSubtasks(); const oldPoll = app.workspace.refreshSubtasks();
  await app.workspace.refreshSubtasks();
  pending.resolve(jsonResponse({ tasks: [task] })); await oldPoll;
  expect(app.state().subtasks).toEqual([completed]);
  expect(app.workspace.cancelSubtask).toBeUndefined();
});

it('keeps plans and subtasks in one grid row before the conversation and composer', async () => {
  const app = makeWorkspace({ routes: {
    '/v1/subagents': () => jsonResponse({ enabled: true, agents: [{ id: 'writer', name: '内容撰写' }] }),
    '/v1/threads/chat/subtasks': () => jsonResponse({ tasks: [task] }),
  } });
  const { container } = render(<App workspace={app.workspace} />);
  await screen.findByRole('button', { name: '退出登录' });
  await app.workspace.openThread({ thread_id: 'chat' });
  await screen.findByLabelText('子 agent 任务');
  const workspace = container.querySelector('.workspace');
  expect([...workspace.children].map((node) => node.className)).toEqual(['topbar', 'run-progress', 'messages', 'composer']);
  expect(workspace.querySelector('.run-progress .task-plan-slot')).toBeTruthy();
  expect(workspace.querySelector('.run-progress .subagents-panel')).toBeTruthy();
  expect(screen.queryByRole('button', { name: '分派任务' })).toBeNull();
});

it('keeps the automatic parent summary after a child returns image artifacts', async () => {
  const app = makeWorkspace({ routes: { '/v1/runs': () => new Response(
    sse('run.started', { thread_id: 'chat' })
    + sse('tool.call.started', { tool_type: 'task', tool_call_id: 'child' })
    + sse('tool.call.completed', { tool_type: 'task', tool_call_id: 'child', result: { status: 'completed' } })
    + sse('artifact.created', { tool_call_id: 'child', artifact: { type: 'image', metadata: { url: 'https://example.com/image.png' } } })
    + sse('message.delta', { text: '这是所有子任务完成后的汇总。' }) + sse('run.completed')) } });
  await app.workspace.start(); app.workspace.configure({ prompt: '创作并汇总' });
  await app.workspace.send();
  expect(app.state().messages.some((message) => message.text === '这是所有子任务完成后的汇总。')).toBe(true);
});
