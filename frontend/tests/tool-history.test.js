import { expect, it, vi } from 'vitest';
import { jsonResponse, makeWorkspace, sse } from './helpers.js';

const call = (id, name, args = {}) => ({ role: 'tool_call', content: [
  { tool_call_id: id, tool_name: name, arguments: args },
] });
const callback = (id, name, result, status = 'success') => ({ role: 'tool_callback', content: [
  { tool_call_id: id, tool_name: name, status, result: { type: 'json', content: result } },
] });
const conversation = (runId, tools = []) => ({ run_id: runId,
  user: { content: [{ type: 'text', text: `问题 ${runId}` }] },
  assistant: { content: [{ type: 'text', text: `回答 ${runId}` }] }, tool_messages: tools,
});

it('restores parallel tool arguments, results, failures and unfinished calls in conversation order', async () => {
  const app = makeWorkspace({ routes: {
    '/_ui/v1/threads/chat/messages': () => jsonResponse({ run_status: 'completed', messages: [
      conversation('r2', [call('same-id', 'read_file'), callback('same-id', 'read_file', '第二轮结果')]),
      conversation('r1', [
        call('same-id', 'bocha_search', { query: '测试' }), call('read', 'read_file', { file_path: '/missing' }),
        callback('read', 'read_file', '文件不存在', 'error'),
        callback('same-id', 'bocha_search', { results: [{ title: '搜索结果' }] }),
        call('unfinished', 'generate_image'),
        call('plan', 'write_todos'), callback('plan', 'write_todos', 'ok'),
      ]),
    ] }),
  } });
  await app.workspace.start(); await app.workspace.openThread({ thread_id: 'chat' });
  const messages = app.state().messages;
  expect(messages.map((message) => message.role)).toEqual([
    'user', 'tool', 'tool', 'tool', 'assistant', 'user', 'tool', 'assistant',
  ]);
  expect(messages[0].text).toBe('问题 r1');
  expect(messages[1]).toMatchObject({ runId: 'r1', status: 'completed', data: {
    arguments: { query: '测试' }, result: { results: [{ title: '搜索结果' }] },
  } });
  expect(messages[2]).toMatchObject({ status: 'failed', data: {
    arguments: { file_path: '/missing' }, error: { message: '文件不存在' },
  } });
  expect(messages[3].status).toBe('interrupted');
  expect(messages[6]).toMatchObject({ runId: 'r2', status: 'completed', data: { result: '第二轮结果' } });
  expect(app.state().busy).toBe(false);
});

it('restores callbacks with no saved start and accepts older history without tool_messages', async () => {
  const old = conversation('old'); delete old.tool_messages;
  const app = makeWorkspace({ routes: {
    '/_ui/v1/threads/chat/messages': () => jsonResponse({ messages: [
      conversation('new', [callback('orphan', 'read_file', '已读取')]), old,
    ] }),
  } });
  await app.workspace.start(); await app.workspace.openThread({ thread_id: 'chat' });
  expect(app.state().messages.map((message) => message.role)).toEqual(['user', 'assistant', 'user', 'tool', 'assistant']);
  expect(app.state().messages[3]).toMatchObject({ status: 'completed', data: { result: '已读取' } });
});

it.each(['completed', 'failed', 'cancelled'])('replays the live transcript exactly after %s', async (status) => {
  const tool = { tool_type: 'execute', tool_call_id: 'cmd' };
  const events = [
    ['message.delta', { text: '先' }], ['message.delta', { text: '检查' }],
    ['tool.call.started', { ...tool, arguments: { command: 'ls' } }],
    ['tool.call.started', { tool_type: 'read_file', tool_call_id: 'other' }],
    ['tool.call.failed', { ...tool, error: { message: '失败' } }],
    ['message.delta', { text: '继续生成' }],
    ['tool.call.started', { tool_type: 'write_todos', tool_call_id: 'plan' }],
    ['artifact.created', { artifact: { type: 'image', url: '/image' } }],
    ['message.delta', { text: '隐藏的图片说明' }],
    ['artifact.created', { artifact: { type: 'file', url: '/report' } }],
    ['message.delta', { text: '报告就绪' }],
  ];
  const terminal = ['run.' + status, { run_id: 'r1', error: { message: '服务中断' } }];
  const app = makeWorkspace({ routes: {
    '/_ui/v1/runs/r1/events': () => new Response([...events, terminal].map(([e, d]) => sse(e, d)).join('')),
    '/_ui/v1/runs': () => jsonResponse({ run_id: 'r1', thread_id: 'chat', status: 'running' }, 202),
    '/_ui/v1/threads/chat/messages': () => jsonResponse({ run_status: status, messages: [{
      ...conversation('r1', [call('duplicate', 'execute')]),
      events: (status === 'failed' ? [...events, terminal] : events).map(([event, data]) => ({ event, data })),
    }] }),
  } });
  await app.workspace.start();
  app.workspace.configure({ prompt: '问题 r1' });
  await app.workspace.send();
  const transcript = () => app.state().messages.slice(1).map(({ id, ...message }) => message);
  const live = transcript();
  expect(live.slice(0, 7).map(m => m.text || m.status || m.artifacts[0].type))
    .toEqual(['先检查', 'failed', 'interrupted', '继续生成', 'image', 'file', '报告就绪']);
  await app.workspace.openThread({ thread_id: 'chat' });
  expect(transcript()).toEqual(live);
});

it('reopens the selected conversation on refresh for its owner only', async () => {
  const routes = {
    '/_ui/v1/threads/mine': () => jsonResponse({ threads: [{ thread_id: 'reload-chat' }] }),
    '/_ui/v1/threads/reload-chat/messages': () => jsonResponse({ messages: [conversation('saved')] }),
  };
  const first = makeWorkspace({ routes });
  await first.workspace.start();
  await first.workspace.openThread({ thread_id: 'reload-chat' });
  first.workspace.dispose();
  const other = makeWorkspace({ routes, currentUser: { user_id: 'other' } });
  await other.workspace.start();
  expect(other.state().threadId).toBe('');
  const refreshed = makeWorkspace({ routes });
  await refreshed.workspace.start();
  await vi.waitFor(() => expect(refreshed.state().messages.at(-1)?.text).toBe('回答 saved'));
  expect(refreshed.state().threadId).toBe('reload-chat');
  refreshed.workspace.newThread();
  expect(window.history.state.selectedConversation).toBeNull();
});
