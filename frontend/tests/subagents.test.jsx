import ExecutionWorkspace from '../src/components/ExecutionWorkspace.jsx';
import React from 'react';
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import Subagents from '../src/components/Subagents.jsx';
import App from '../src/App.jsx';
import { deferred, jsonResponse, makeWorkspace, sse, user } from './helpers.js';

afterEach(cleanup);
const task = { task_id: 'sub_1', agent_name: 'writer', instructions: '写作任务', status: 'running',
  progress: '正在撰写', todos: [], artifacts: [], result: '' };

it('keeps child details collapsed and exposes safe results and artifacts on demand', async () => {
  const workspace = { refreshSubtasks: vi.fn() };
  const state = { user, threadId: 'chat', subagentsEnabled: true, subagentTypes: [{ id: 'writer', name: '内容撰写' }],
    subtasks: [task, { ...task, task_id: 'sub_2', status: 'completed', result: '<script>unsafe</script>',
      artifacts: [{ type: 'file', metadata: { url: 'https://example.com/result.pptx', file_name: '成果.pptx' } }] }], prompt: '', imageUrl: '' };
  const { container } = render(<Subagents state={state} workspace={workspace} />);
  expect(screen.getByText('子 agent 任务 · 1 项进行中')).toBeTruthy();
  expect(container.querySelectorAll('.subtask-card[open]')).toHaveLength(0);
  const events = userEvent.setup();
  await events.click(container.querySelectorAll('.subtask-heading')[1]);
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
  const app = makeWorkspace({ routes: { '/_ui/v1/threads/old/subtasks': () => pending.promise,
    '/_ui/v1/threads/new/subtasks': () => jsonResponse({ tasks: [task] }) } });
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
  const app = makeWorkspace({ routes: { '/_ui/v1/threads/chat/subtasks': () => ++polls === 2
    ? pending.promise : jsonResponse({ tasks: [polls > 2 ? completed : task] }) } });
  await app.workspace.start(); app.workspace.configure({ threadId: 'chat' });
  await app.workspace.refreshSubtasks(); const oldPoll = app.workspace.refreshSubtasks();
  await app.workspace.refreshSubtasks();
  pending.resolve(jsonResponse({ tasks: [task] })); await oldPoll;
  expect(app.state().subtasks).toEqual([completed]);
  expect(app.workspace.cancelSubtask).toBeUndefined();
});

it('ignores an older failed poll after a newer task response succeeds', async () => {
  const pending = deferred(); let polls = 0;
  const app = makeWorkspace({ routes: { '/_ui/v1/threads/chat/subtasks': () => ++polls === 1
    ? pending.promise : jsonResponse({ tasks: [task] }) } });
  await app.workspace.start(); app.workspace.configure({ threadId: 'chat' });
  const oldPoll = app.workspace.refreshSubtasks();
  await app.workspace.refreshSubtasks();
  pending.reject(new TypeError('Failed to fetch')); await oldPoll;
  expect(app.state().subtaskError).toBe('');
  expect(app.state().subtasks).toEqual([task]);
});

it('keeps an empty conversation free of execution chrome', async () => {
  const app = makeWorkspace({ routes: {
    '/_ui/v1/threads/chat/messages': () => jsonResponse({ messages: [], run_status: 'idle' }),
  } });
  const { container } = render(<App workspace={app.workspace} />);
  await screen.findByRole('button', { name: '退出登录' });
  await app.workspace.openThread({ thread_id: 'chat' });
  expect(container.querySelector('.execution-summary')).toBeNull();
  expect(screen.queryByRole('complementary', { name: '执行详情' })).toBeNull();
});

it('separates the execution sidebar from the conversation and keeps polling when collapsed', async () => {
  const app = makeWorkspace({ routes: {
    '/_ui/v1/subagents': () => jsonResponse({ enabled: true, agents: [{ id: 'writer', name: '内容撰写' }] }),
    '/_ui/v1/threads/chat/subtasks': () => jsonResponse({ tasks: [task] }),
  } });
  const { container } = render(<App workspace={app.workspace} />);
  await screen.findByRole('button', { name: '退出登录' });
  await app.workspace.openThread({ thread_id: 'chat' });
  await screen.findByLabelText('子 agent 任务');
  const events = userEvent.setup();
  const main = container.querySelector('.conversation-main');
  expect(main.querySelector('.messages')).toBeTruthy();
  expect(main.querySelector('.composer')).toBeTruthy();
  expect(main.querySelector('.subagents-panel')).toBeNull();
  expect(screen.getByRole('complementary', { name: '执行详情' }).querySelector('.subagents-panel')).toBeTruthy();
  await events.click(screen.getByRole('button', { name: '收起执行详情' }));
  expect(screen.queryByRole('complementary', { name: '执行详情' })).toBeNull();
  expect(main.querySelector('.composer')).toBeTruthy();
  await events.click(screen.getByRole('button', { name: /执行详情/ }));
  expect(screen.getByRole('complementary', { name: '执行详情' })).toBeTruthy();
  expect(screen.queryByRole('button', { name: '分派任务' })).toBeNull();
});

it('shows a recoverable sync warning without marking cached tasks as failed', async () => {
  const workspace = { refreshSubtasks: vi.fn() };
  render(<Subagents workspace={workspace} state={{ user, threadId: 'chat', subagentsEnabled: true,
    subagentTypes: [], subtasks: [task], subtaskError: 'Failed to fetch' }} />);
  expect(screen.getByRole('alert').textContent).toContain('已保留上次同步的任务');
  expect(screen.getByText('执行中')).toBeTruthy();
  await userEvent.click(screen.getByRole('button', { name: '立即重试' }));
  expect(workspace.refreshSubtasks).toHaveBeenCalledTimes(2);
});

it('groups tool operations in the transcript and opens their records in the sidebar', async () => {
  const app = makeWorkspace({ routes: { '/_ui/v1/runs': () => new Response(
    sse('run.started', { thread_id: 'chat' })
    + sse('tool.call.started', { tool_type: 'read_file', tool_call_id: 'read', arguments: { file_path: '/workspace/notes.md' } })
    + sse('tool.call.completed', { tool_type: 'read_file', tool_call_id: 'read', result: '资料内容' })
    + sse('tool.call.started', { tool_type: 'task', tool_call_id: 'child' })
    + sse('tool.call.completed', { tool_type: 'task', tool_call_id: 'child' })
    + sse('message.delta', { text: '正文汇总' }) + sse('run.completed')) } });
  render(<App workspace={app.workspace} />);
  await screen.findByRole('button', { name: '退出登录' });
  app.workspace.configure({ prompt: '整理内容' }); await app.workspace.send();
  const transcript = screen.getByLabelText('对话消息');
  await within(transcript).findByText('正文汇总');
  expect(transcript.querySelector('.tool-operation')).toBeNull();
  await userEvent.click(within(transcript).getByRole('button', { name: /已执行 2 项操作/ }));
  expect(screen.getByRole('tab', { name: /工具记录/ }).getAttribute('aria-selected')).toBe('true');
  expect(within(screen.getByRole('tabpanel')).getByText('读取文件')).toBeTruthy();
  const tabs = screen.getAllByRole('tab');
  tabs[2].focus(); await userEvent.keyboard('{ArrowRight}');
  expect(tabs[0].getAttribute('aria-selected')).toBe('true');
  await userEvent.keyboard('{Escape}');
  expect(screen.queryByRole('complementary', { name: '执行详情' })).toBeNull();
});

it('keeps the automatic parent summary after a child returns image artifacts', async () => {
  const app = makeWorkspace({ routes: { '/_ui/v1/runs': () => new Response(
    sse('run.started', { thread_id: 'chat' })
    + sse('tool.call.started', { tool_type: 'task', tool_call_id: 'child' })
    + sse('tool.call.completed', { tool_type: 'task', tool_call_id: 'child', result: { status: 'completed' } })
    + sse('artifact.created', { tool_call_id: 'child', artifact: { type: 'image', metadata: { url: 'https://example.com/image.png' } } })
    + sse('message.delta', { text: '这是所有子任务完成后的汇总。' }) + sse('run.completed')) } });
  await app.workspace.start(); app.workspace.configure({ prompt: '创作并汇总' });
  await app.workspace.send();
  expect(app.state().messages.some((message) => message.text === '这是所有子任务完成后的汇总。')).toBe(true);
});

const monitor = { phase: 'waiting', started_at_ms: 1000, observed_at_ms: 51000, model_calls: 2,
  model_started_at_ms: 11000, tool_calls: 3, tool_limit: 10, lease_valid: true, chunks: 0 };
function monitoredTask(overrides) {
  return <Subagents workspace={{ refreshSubtasks: vi.fn() }} state={{
    user, threadId: 'chat', subagentsEnabled: true, subagentTypes: [],
    subtasks: [{ ...task, instructions: '{"objective":"提取情节点"}', monitor, ...overrides }],
  }} />;
}

it('distinguishes a live worker waiting for output from streamed chunks and settled usage', () => {
  const { rerender } = render(monitoredTask());
  expect(screen.getByText('提取情节点')).toBeTruthy();
  const panel = within(screen.getByLabelText('运行监控'));
  expect(panel.getByText('仍在等待首个片段')).toBeTruthy();
  expect(panel.getByText('已连续 40 秒 未收到模型输出片段')).toBeTruthy();
  expect(panel.getByText('正常')).toBeTruthy();
  expect(panel.getByText('3 / 10')).toBeTruthy();
  rerender(monitoredTask({ usage: { output_tokens: 735 }, monitor: { ...monitor, phase: 'streaming',
    first_chunk_at_ms: 15000, last_chunk_at_ms: 49000, chunks: 38, last_tokens_per_second: 12.1 } }));
  expect(panel.getByText('接收模型输出')).toBeTruthy();
  expect(panel.getByText('2 秒前')).toBeTruthy();
  expect(panel.getByText('38')).toBeTruthy();
  expect(panel.getByText('735 tokens')).toBeTruthy();
  expect(panel.getByText('12.1 tokens/s')).toBeTruthy();
  expect(panel.queryByText(/未收到/)).toBeNull();
});

it('shows pending parallel tools and warns about a lost lease independently of model activity', () => {
  const tools = { ...monitor, phase: 'tools', tools: ['read_file', 'grep'], tools_started_at_ms: 48000, model_ended_at_ms: 47000 };
  const { rerender } = render(monitoredTask({ monitor: tools }));
  expect(screen.getByText('read_file、grep · 3 秒')).toBeTruthy();
  expect(screen.queryByText(/未收到/)).toBeNull();
  rerender(monitoredTask({ monitor: { ...tools, lease_valid: false } }));
  expect(screen.getByText('已过期')).toBeTruthy();
});

it('freezes the last snapshot on timeout and does not invent stream metrics for older tasks', () => {
  const failed = { status: 'failed', created_at: new Date(1000).toISOString(), completed_at: new Date(91000).toISOString() };
  const { rerender } = render(monitoredTask({ ...failed, monitor: { ...monitor, observed_at_ms: 9999999,
    phase: 'streaming', first_chunk_at_ms: 13000, last_chunk_at_ms: 31000, chunks: 124 } }));
  expect(screen.getByText('结束前连续 1 分 0 秒 未收到模型输出片段')).toBeTruthy();
  expect(screen.queryByText('进程心跳')).toBeNull();
  rerender(monitoredTask({ ...failed, monitor: undefined }));
  expect(screen.getByText('1 分 30 秒')).toBeTruthy();
  expect(screen.queryByLabelText('运行监控')).toBeNull();
});

it('counts concurrent writers separately from queued, finished and previous runs', async () => {
  const app = makeWorkspace();
  await app.workspace.start();
  const subtasks = ['running', 'running', 'pending', 'completed', 'completed'].map((status, i) =>
    ({ ...task, task_id: String(i), parent_run_id: i === 4 ? 'old' : 'current', status }));
  const state = { ...app.state(), runId: 'current', subagentsEnabled: true, subtasks };
  render(<ExecutionWorkspace state={state} workspace={app.workspace} />);
  expect(screen.getByText('本轮子任务 4 · 2 执行中 · 1 排队中')).toBeTruthy();
});
