import { expect, it, vi } from 'vitest';
import { jsonResponse, makeWorkspace, sse, streamResponse } from './helpers.js';

const event = (id, name, data) => `id: ${id}\n${sse(name, data)}`;
const accepted = () => jsonResponse({ run_id: 'r1', thread_id: 'chat', status: 'running' }, 202);

it.each(['run.failed', 'run.snapshot'])('preserves model failure guidance and run reference from %s', async (name) => {
  const error = { code: 'MODEL_PROVIDER_FAILED', message: '模型调用失败（HTTP 400）：请求参数无效。', retryable: false };
  const app = makeWorkspace({ routes: {
    '/_ui/v1/runs/r1/events': () => new Response(event(1, name, { run_id: 'r1', status: 'failed', error })),
    '/_ui/v1/runs': accepted,
  } });
  await app.workspace.start(); app.workspace.configure({ prompt: '问题' }); await app.workspace.send();
  expect(app.state()).toMatchObject({ status: 'failed', busy: false });
  expect(app.state().messages.at(-1)).toMatchObject({ role: 'error', text: error.message, error, runId: 'r1' });
});

it('submits once and reconnects with the last event ID without duplicating text', async () => {
  const first = streamResponse(); let subscriptions = 0;
  const app = makeWorkspace({ routes: {
    '/_ui/v1/runs/r1/events': (path) => {
      subscriptions += 1;
      if (subscriptions === 1) return first.response;
      expect(path).toContain('after=2');
      return new Response(event(2, 'message.delta', { text: '第一段' })
        + event(3, 'message.delta', { text: '第二段' }) + event(4, 'run.completed', { run_id: 'r1' }));
    },
    '/_ui/v1/runs': accepted,
  } });
  await app.workspace.start(); app.workspace.configure({ prompt: '生成长文' });
  const running = app.workspace.send();
  await vi.waitFor(() => expect(subscriptions).toBe(1));
  first.push(event(1, 'run.started', { run_id: 'r1', thread_id: 'chat' })
    + event(2, 'message.delta', { text: '第一段' }));
  await vi.waitFor(() => expect(app.frames.size).toBe(1));
  first.fail(new TypeError('connection lost'));
  await running;
  expect(app.state()).toMatchObject({ status: 'completed', busy: false, streamError: '' });
  expect(app.state().messages.filter((message) => message.role === 'assistant').map((message) => message.text).join(''))
    .toBe('第一段第二段');
  expect(app.fetchImpl.mock.calls.filter(([path, options]) => path === '/_ui/v1/runs' && options.method === 'POST')).toHaveLength(1);
  app.workspace.markFirstTextRendered('r1');
  app.workspace.markFirstTextRendered('r1');
  const timings = app.fetchImpl.mock.calls.filter(([path]) => path === '/_ui/v1/runs/r1/timing')
    .map(([, options]) => JSON.parse(options.body));
  expect(timings).toEqual([
    { event_name: 'browser.terminal_received', duration_ms: expect.any(Number) },
    { event_name: 'browser.first_text_rendered', duration_ms: expect.any(Number) },
  ]);
});

it('reopening an active conversation replays progress and restores its user attachment mapping', async () => {
  const output = streamResponse(); let subscribed = false;
  const app = makeWorkspace({ routes: {
    '/_ui/v1/threads/chat/messages': () => jsonResponse({ active_run_id: 'r1', run_status: 'running',
      messages: [{ run_id: 'r1', user: { content: [{ type: 'text', text: '原始问题' }] },
        tool_messages: [{ role: 'tool_call', content: [{ tool_call_id: 'read', tool_name: 'read_file', arguments: {} }] }],
        assistant: { content: [{ type: 'text', text: '已保存但尚未结束的内容' }] } }] }),
    '/_ui/v1/runs/r1/events': () => { subscribed = true; return output.response; },
  } });
  await app.workspace.start();
  const opening = app.workspace.openThread({ thread_id: 'chat' });
  await vi.waitFor(() => expect(subscribed).toBe(true));
  expect(app.state()).toMatchObject({ busy: true, runId: 'r1' });
  expect(app.state().messages.filter((message) => message.role === 'tool')).toHaveLength(0);
  output.push(event(1, 'run.started', { run_id: 'r1', thread_id: 'chat' })
    + sse('tool.call.started', { tool_call_id: 'read', tool_type: 'read_file' })
    + sse('tool.call.completed', { tool_call_id: 'read', tool_type: 'read_file', result: '内容' })
    + event(2, 'message.delta', { text: '重新回放的内容' })
    + event(3, 'run.completed', { run_id: 'r1' }));
  output.close(); await opening;
  expect(app.state().messages.filter((message) => message.role !== 'tool').map((message) => message.text))
    .toEqual(['原始问题', '重新回放的内容']);
  expect(app.state().messages.filter((message) => message.role === 'tool')).toHaveLength(1);
  expect(app.state().busy).toBe(false);
  expect(app.fetchImpl.mock.calls.some(([path]) => path === '/_ui/v1/runs')).toBe(false);
});

it('switching conversations aborts only the subscription and ignores its late result', async () => {
  const output = streamResponse(); let signal;
  const app = makeWorkspace({ routes: {
    '/_ui/v1/runs/r1/events': (_, options) => { signal = options.signal; return output.response; },
    '/_ui/v1/runs': accepted,
    '/_ui/v1/threads/other/messages': () => jsonResponse({ messages: [] }),
  } });
  await app.workspace.start(); app.workspace.configure({ prompt: '后台任务' });
  const running = app.workspace.send();
  await vi.waitFor(() => expect(signal).toBeDefined());
  await app.workspace.openThread({ thread_id: 'other' });
  expect(signal.aborted).toBe(true);
  output.push(event(1, 'run.completed', { run_id: 'r1', message: '旧会话结果' }));
  output.close(); await running;
  expect(app.state()).toMatchObject({ threadId: 'other', messages: [], busy: false });
  expect(app.fetchImpl.mock.calls.filter(([, options]) => options?.method === 'POST')).toHaveLength(1);
});

it('a terminal snapshot restores the saved result and artifacts once', async () => {
  const app = makeWorkspace({ routes: {
    '/_ui/v1/runs/r1/events': () => new Response(event(1, 'message.delta', { text: '部分内容' })
      + sse('run.snapshot', { run_id: 'r1', status: 'completed', message: '完整内容' })),
    '/_ui/v1/runs': accepted,
    '/_ui/v1/threads/chat/messages': () => jsonResponse({ run_status: 'completed', messages: [{ run_id: 'r1',
      tool_messages: [
        { role: 'tool_call', content: [{ tool_call_id: 'read', tool_name: 'read_file', arguments: { file_path: '/draft.md' } }] },
        { role: 'tool_callback', content: [{ tool_call_id: 'read', tool_name: 'read_file', status: 'success',
          result: { type: 'text', content: '文档内容' } }] },
      ],
      user: { content: [{ type: 'text', text: '问题' }] }, assistant: { content: [
        { type: 'text', text: '完整内容' }, { type: 'file', file_name: 'draft.md', url: '/download' },
      ] } }] }),
  } });
  await app.workspace.start(); app.workspace.configure({ prompt: '问题' }); await app.workspace.send();
  expect(app.state()).toMatchObject({ status: 'completed', busy: false });
  const replies = app.state().messages.filter((message) => message.role === 'assistant');
  expect(replies).toHaveLength(1);
  expect(replies[0]).toMatchObject({ text: '完整内容', artifacts: [{ file_name: 'draft.md' }] });
  expect(app.state().messages.filter((message) => message.role === 'tool')).toMatchObject([
    { status: 'completed', data: { arguments: { file_path: '/draft.md' }, result: '文档内容' } },
  ]);
});

it('shows saved text before SSE arrives and continues the same reply exactly once', async () => {
  const output = streamResponse();
  let url;
  const app = makeWorkspace({ routes: {
    '/_ui/v1/threads/chat/messages': () => jsonResponse({
      active_run_id: 'r1', run_status: 'running', messages: [],
      active_run_events: [
        { sequence: 1, event: 'run.started', data: { run_id: 'r1' } },
        { sequence: 2, event: 'message.delta', data: { text: '前文' } },
      ],
    }),
    '/_ui/v1/runs/r1/events': (path) => { url = path; return output.response; },
  } });
  await app.workspace.start();
  const opening = app.workspace.openThread({ thread_id: 'chat' });
  await vi.waitFor(() => expect(url).toContain('after=2'));
  expect(app.state().messages.map(m => m.text)).toEqual(['前文']);
  output.push(event(2, 'message.delta', { text: '前文' })
    + event(3, 'message.delta', { text: '后文' }) + event(4, 'run.completed', {}));
  output.close();
  await opening;
  expect(app.state().messages.map(m => m.text)).toEqual(['前文后文']);
});
