import { expect, it } from 'vitest';
import { jsonResponse, makeWorkspace } from './helpers.js';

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
