import { describe, expect, it, vi } from 'vitest';
import { normalizeTodos, planSummary } from '../src/workspace.js';
import { deferred, jsonResponse, makeWorkspace, sse, streamResponse, user } from './helpers.js';

describe('cookie sessions and privacy', () => {
  it('checks authentication before requesting any protected data', async () => {
    const me = deferred();
    const app = makeWorkspace({ routes: { '/_ui/v1/auth/me': () => me.promise } });
    const started = app.workspace.start();
    expect(app.fetchImpl.mock.calls.map(([path]) => path)).toEqual(['/_ui/v1/auth/me']);
    me.resolve(jsonResponse({}, 401)); await started;
    expect(app.state().user).toBeNull(); expect(app.state().checking).toBe(false);
    expect(app.fetchImpl).toHaveBeenCalledTimes(1);
  });
  it('restores a session and requests only the authenticated account’s threads', async () => {
    const app = makeWorkspace(); await app.workspace.start();
    expect(app.state().user).toEqual(user);
    expect(app.state().agentRole).toBe('general_assistant'); expect(app.state().selectedSkills).toEqual([]);
    const [, options] = app.fetchImpl.mock.calls.find(([path]) => path === '/_ui/v1/threads/mine');
    expect(options.credentials).toBe('same-origin'); expect(options.cache).toBe('no-store');
    expect(app.fetchImpl.mock.calls.some(([path]) => path.includes('user_id'))).toBe(false);
  });
  it('logs in with a cookie and never stores the returned access token', async () => {
    const app = makeWorkspace({ currentUser: null }); await app.workspace.start();
    await app.workspace.login(' alice ', 'secret');
    const [, options] = app.fetchImpl.mock.calls.find(([path]) => path === '/_ui/v1/auth/login');
    expect(JSON.parse(options.body)).toEqual({ username: 'alice', password: 'secret' });
    expect(options.credentials).toBe('same-origin'); expect(app.state().user).toEqual(user);
    expect(JSON.stringify(app.state())).not.toContain('secret');
  });
  it('keeps an invalid login on the login form', async () => {
    const app = makeWorkspace({ currentUser: null, routes: {
      '/_ui/v1/auth/login': () => jsonResponse({ error: { message: '账号或密码错误' } }, 401),
    } });
    await app.workspace.start(); await app.workspace.login('alice', 'wrong');
    expect(app.state().loginError).toBe('账号或密码错误'); expect(app.state().loginBusy).toBe(false);
    expect(app.fetchImpl.mock.calls.some(([path]) => path === '/_ui/v1/threads/mine')).toBe(false);
  });
  it('logs out, aborts an active run and clears private state', async () => {
    const output = streamResponse(); let signal;
    const app = makeWorkspace({ routes: { '/_ui/v1/runs': (_, options) => { signal = options.signal; return output.response; } } });
    await app.workspace.start(); app.workspace.configure({ prompt: 'private', agentPrompt: 'private instructions' });
    const running = app.workspace.send(); await vi.waitFor(() => expect(signal).toBeDefined());
    await app.workspace.logout();
    expect(signal.aborted).toBe(true); expect(app.state().messages).toEqual([]);
    expect(app.state().user).toBeNull(); expect(app.state().agentPrompt).toBe('');
    output.close(); await running;
    expect(app.state().messages).toEqual([]);
  });
  it('keeps the session usable when logout fails', async () => {
    const app = makeWorkspace({ routes: { '/_ui/v1/auth/logout': () => jsonResponse({ error: { message: 'try again' } }, 503) } });
    await app.workspace.start(); await app.workspace.logout();
    expect(app.state().user).toEqual(user); expect(app.state().loggingOut).toBe(false);
    expect(app.state().messages.at(-1).text).toContain('退出失败');
  });
  it.each([200, 401])('discards a late response from the previous session (HTTP %s)', async (status) => {
    const pending = deferred(); let calls = 0;
    const app = makeWorkspace({ routes: { '/_ui/v1/threads/mine': () => ++calls === 1 ? pending.promise : jsonResponse({ threads: [] }) } });
    const started = app.workspace.start();
    await vi.waitFor(() => expect(calls).toBe(1));
    await app.workspace.logout(); await app.workspace.login('alice', 'new-secret');
    pending.resolve(jsonResponse({ threads: [{ title: 'private old history' }] }, status)); await started;
    expect(app.state().user).toEqual(user); expect(app.state().threads).toEqual([]);
  });
  it('rejects a response body that finishes after logout', async () => {
    const pending = deferred();
    const app = makeWorkspace({ routes: { '/_ui/v1/threads/mine': () => ({ ok: true, status: 200, text: () => pending.promise }) } });
    const started = app.workspace.start(); await vi.waitFor(() => expect(app.state().user).toEqual(user));
    await app.workspace.logout(); pending.resolve(JSON.stringify({ threads: [{ title: 'private' }] })); await started;
    expect(app.state().threads).toEqual([]);
  });
  it('clears private data on an expired session', async () => {
    let expired = false;
    const app = makeWorkspace({ routes: { '/_ui/v1/threads/mine': () => jsonResponse({}, expired ? 401 : 200) } });
    await app.workspace.start(); app.workspace.configure({ prompt: 'private', selectedSkills: ['ppt-generation'] });
    app.workspace.openAdmin(); expired = true; await app.workspace.loadThreads();
    expect(app.state()).toMatchObject({ user: null, prompt: '', selectedSkills: [], messages: [], threads: [] });
    expect(app.state().loginError).toContain('过期');
  });
});

describe('streaming conversations', () => {
  async function begin() {
    const output = streamResponse();
    const app = makeWorkspace({ routes: { '/_ui/v1/runs': () => output.response } });
    await app.workspace.start(); app.workspace.configure({ prompt: 'question' });
    const running = app.workspace.send();
    await vi.waitFor(() => expect(app.state().busy).toBe(true));
    return { ...app, output, running };
  }
  it('batches deltas per animation frame and flushes narration at tool boundaries', async () => {
    const app = await begin();
    app.output.push(sse('run.started', { thread_id: 'thread-1' }) + sse('message.delta', { text: '## ' }) + sse('message.delta', { text: '回答' }));
    await vi.waitFor(() => expect(app.frames.size).toBe(1));
    expect(app.state().messages).toHaveLength(1); app.tick();
    expect(app.state().messages.at(-1).text).toBe('## 回答');
    app.output.push(sse('message.delta', { text: '之前' }) + sse('tool.call.started', { tool_type: 'bocha_search', tool_call_id: 'search' }));
    await vi.waitFor(() => expect(app.state().messages.at(-1).role).toBe('tool'));
    expect(app.state().messages[1].text).toBe('## 回答之前'); expect(app.frames.size).toBe(0);
    app.output.push(sse('message.delta', { text: '之后' }) + sse('run.completed'));
    app.output.close(); await app.running;
    expect(app.state().messages.at(-1).text).toBe('之后'); expect(app.state().busy).toBe(false);
  });
  it.each(['run.completed', 'run.failed'])('flushes the final delta on %s', async (event) => {
    const app = await begin(); app.output.push(sse('message.delta', { text: '最后一段' }) + sse(event));
    app.output.close(); await app.running;
    expect(app.frames.size).toBe(0); expect(app.state().messages.some((message) => message.text === '最后一段')).toBe(true);
    expect(app.state().status).toBe(event.split('.')[1]);
  });
  it('handles split UTF-8 bytes, CRLF, multiline data and a final unterminated event', async () => {
    const data = sse('message.delta', { text: '你好' }).replaceAll('\n', '\r\n')
      + 'event: run.completed\r\ndata: {\r\ndata: "status": "completed"\r\ndata: }';
    const bytes = new TextEncoder().encode(data);
    const app = makeWorkspace({ routes: { '/_ui/v1/runs': () => new Response(new ReadableStream({ start(controller) {
      for (const byte of bytes) controller.enqueue(new Uint8Array([byte])); controller.close();
    } })) } });
    await app.workspace.start(); app.workspace.configure({ prompt: 'hello' }); await app.workspace.send();
    expect(app.state().messages.at(-1).text).toBe('你好'); expect(app.state().status).toBe('completed');
  });
  it('retains actual unfinished plan steps and ignores a different thread’s plan', async () => {
    const app = await begin();
    app.output.push(sse('run.started', { thread_id: 'current' }) + sse('plan.updated', { thread_id: 'other', todos: [{ content: 'wrong', status: 'pending' }] })
      + sse('plan.updated', { thread_id: 'current', todos: [{ content: '<img src=x>', status: 'in_progress' }] }) + sse('run.completed'));
    app.output.close(); await app.running;
    expect(app.state().plan.todos).toEqual([{ content: '<img src=x>', status: 'in_progress' }]);
    expect(planSummary(app.state().plan)).toBe('回答已结束 · 已确认完成 0/1');
  });
  it('tracks parallel tools until every running tool finishes', async () => {
    const app = await begin(); app.output.push(sse('run.started')
      + sse('tool.call.started', { tool_type: 'bocha_search', tool_call_id: 'search' })
      + sse('tool.call.started', { tool_type: 'generate_image', tool_call_id: 'image' })
      + sse('tool.call.completed', { tool_type: 'bocha_search', tool_call_id: 'search' }));
    await vi.waitFor(() => expect(app.state().plan.label).toBe('正在生成配图…'));
    expect(app.state().plan.todos).toEqual([]);
    app.output.push(sse('run.completed')); app.output.close(); await app.running;
  });
  it('suppresses duplicate image delivery text and restores narration for PPT generation', async () => {
    const app = await begin(); app.output.push(sse('artifact.created', { artifact: { type: 'image', metadata: { url: 'https://example.com/image.png' } } })
      + sse('message.delta', { text: 'duplicate' }) + sse('tool.call.started', { tool_type: 'publish_sandbox_files', tool_call_id: 'ppt' })
      + sse('message.delta', { text: 'PPT 完成' }) + sse('run.completed'));
    app.output.close(); await app.running;
    expect(app.state().messages.some((message) => message.text?.includes('duplicate'))).toBe(false);
    expect(app.state().messages.at(-1).text).toBe('PPT 完成');
  });
  it('keeps a submitted task running when its progress connection is interrupted', async () => {
    for (const text of [sse('message.delta', { text: 'partial' }), 'event: message.delta\ndata: {broken}\n\n']) {
      const app = await begin(); app.output.push(text); app.output.close(); await app.running;
      expect(app.state().status).toBe('running'); expect(app.state().busy).toBe(true);
      expect(app.state().streamError).toContain('任务状态');
    }
  });
  it.each(['network error', 'terminated', 'Load failed'])('preserves partial output and background task state after %s', async (message) => {
    const app = await begin();
    app.output.push(sse('run.started', { thread_id: 'current', run_id: 'run-1' })
      + sse('tool.call.started', { tool_type: 'read_file', tool_call_id: 'finished' })
      + sse('tool.call.completed', { tool_type: 'read_file', tool_call_id: 'finished', result: 'saved' })
      + sse('tool.call.started', { tool_type: 'generate_image', tool_call_id: 'pending' })
      + sse('message.delta', { text: '已经返回的内容' }));
    await vi.waitFor(() => expect(app.frames.size).toBe(1));
    app.output.fail(new TypeError(message)); await app.running;
    expect(app.state()).toMatchObject({ busy: true, status: 'running', runId: 'run-1', threadId: 'current' });
    expect(app.state().messages.find((item) => item.toolKey === 'finished')).toMatchObject({ status: 'completed', data: { result: 'saved' } });
    expect(app.state().messages.find((item) => item.toolKey === 'pending').status).toBe('running');
    expect(app.state().messages.some((item) => item.text === '已经返回的内容')).toBe(true);
    expect(app.state().streamError).toContain('关闭页面不会停止后台任务');
    expect(app.state().messages.at(-1).text).not.toContain(message);
    expect(app.fetchImpl.mock.calls.filter(([path]) => path === '/_ui/v1/runs')).toHaveLength(1);
  });
  it('does not mark background tools as stopped when only the subscription ends', async () => {
    const app = await begin();
    app.output.push(sse('tool.call.started', { tool_type: 'bocha_search', tool_call_id: 'search' }));
    app.output.close(); await app.running;
    expect(app.state().messages.find((item) => item.toolKey === 'search').status).toBe('running');
    expect(app.state().streamError).toContain('关闭页面不会停止后台任务');
  });
  it.each(['run.completed', 'run.failed'])('keeps %s authoritative when the connection then breaks', async (event) => {
    const app = await begin();
    app.output.push(sse('message.delta', { text: '最终内容' }) + sse(event, { error: { message: '模型失败详情' } }));
    await vi.waitFor(() => expect(app.state().status).toBe(event.split('.')[1]));
    app.output.fail(new TypeError('network error')); await app.running;
    expect(app.state().status).toBe(event.split('.')[1]);
    expect(app.state().messages.filter((item) => item.role === 'error').map((item) => item.text))
      .toEqual(event === 'run.failed' ? ['模型失败详情'] : []);
    expect(app.state().busy).toBe(false);
  });
  it('explains a connection failure before response headers without resubmitting the run', async () => {
    const app = makeWorkspace({ routes: { '/_ui/v1/runs': () => { throw new TypeError('Failed to fetch'); } } });
    await app.workspace.start(); app.workspace.configure({ prompt: 'question' }); await app.workspace.send();
    expect(app.state()).toMatchObject({ status: 'failed', busy: false });
    expect(app.state().messages.at(-1).text).toBe('无法连接服务，请重新打开对话确认任务是否已提交。');
    expect(app.fetchImpl.mock.calls.filter(([path]) => path === '/_ui/v1/runs')).toHaveLength(1);
  });
  it('starts new chats with role and skill selection, then reuses the saved thread', async () => {
    const bodies = [];
    const app = makeWorkspace({ routes: { '/_ui/v1/runs': (_, options) => {
      bodies.push(JSON.parse(options.body)); return new Response(sse('run.started', { thread_id: 'saved' }) + sse('run.completed'));
    } } });
    await app.workspace.start(); app.workspace.configure({ agentRole: '', agentPrompt: 'system', selectedSkills: ['ppt-generation'], prompt: 'first', imageUrl: 'https://example.com/a.png' });
    await app.workspace.send(); app.workspace.configure({ prompt: 'next' }); await app.workspace.send();
    expect(bodies[0]).toMatchObject({ agent_role: null, agent_prompt: 'system', active_skill_ids: ['ppt-generation'] });
    expect(bodies[0].content).toHaveLength(2);
    expect(bodies[1]).toEqual({ thread_id: 'saved', model: 'qwen-plus', stream: true, content: [{ type: 'text', text: 'next' }] });
    app.workspace.newThread(); expect(app.state().agentRole).toBe('general_assistant'); expect(app.state().selectedSkills).toEqual([]);
  });
  it('validates a custom prompt before sending', async () => {
    const app = makeWorkspace(); await app.workspace.start(); app.workspace.configure({ agentRole: '', prompt: 'hi' });
    await app.workspace.send(); expect(app.state().messages.at(-1).role).toBe('error');
    expect(app.fetchImpl.mock.calls.some(([path]) => path === '/_ui/v1/runs')).toBe(false);
  });
  it('prevents a late stream from entering a new conversation', async () => {
    const app = await begin(); app.workspace.newThread();
    app.output.push(sse('message.delta', { text: 'old private response' })); app.output.close(); await app.running;
    expect(app.state().messages).toEqual([]); expect(app.frames.size).toBe(0);
  });
});

describe('history and account management', () => {
  it('rejects stale history and restores structured messages and saved plans', async () => {
    const old = deferred();
    const app = makeWorkspace({ routes: { '/_ui/v1/threads/': (path) => path.includes('/old/') ? old.promise : jsonResponse({
      messages: [{ user: { content: [{ type: 'text', text: 'question' }] }, assistant: { content: [
        { type: 'text', text: 'PPT 完成' }, { type: 'file', metadata: { url: 'https://example.com/a.pptx' } },
      ] } }], todos: [{ content: '核对', status: 'completed' }], run_status: 'completed',
    }) } });
    await app.workspace.start(); const first = app.workspace.openThread({ thread_id: 'old' });
    await app.workspace.openThread({ thread_id: 'new', agent_role: 'director' }); old.resolve(jsonResponse({ messages: [], todos: [] })); await first;
    expect(app.state().threadId).toBe('new'); expect(app.state().messages).toHaveLength(2);
    expect(app.state().messages[1].artifacts[0].type).toBe('file'); expect(planSummary(app.state().plan)).toBe('任务已完成 · 已完成 1/1');
  });
  it('allows only administrators to load accounts', async () => {
    const app = makeWorkspace(); await app.workspace.start(); app.workspace.openAdmin();
    expect(app.state().admin.open).toBe(false);
    expect(app.fetchImpl.mock.calls.some(([path]) => path.startsWith('/_ui/v1/admin'))).toBe(false);
  });
  it('creates and updates accounts using stable user IDs', async () => {
    const app = makeWorkspace({ currentUser: { ...user, is_admin: true } }); await app.workspace.start(); app.workspace.openAdmin();
    await vi.waitFor(() => expect(app.state().admin.loading).toBe(false));
    await app.workspace.saveAccount({ username: 'bob', password: 'secret', access_level: 2, is_admin: false, is_active: true });
    await app.workspace.saveAccount({ username: 'robert', access_level: 3, is_admin: false, is_active: true }, 'bob-id');
    const writes = app.fetchImpl.mock.calls.filter(([, options]) => ['POST', 'PATCH'].includes(options?.method));
    expect(writes[0][0]).toBe('/_ui/v1/admin/users'); expect(writes[1][0]).toBe('/_ui/v1/admin/users/bob-id');
    expect(JSON.parse(writes[1][1].body).password).toBeUndefined(); expect(app.state().admin.notice).toBe('账号已更新。');
  });
  it('returns to login after changing the current administrator’s password', async () => {
    const app = makeWorkspace({ currentUser: { ...user, is_admin: true }, routes: {
      '/_ui/v1/admin/users': (_, options) => options.method === 'PATCH' ? jsonResponse(user) : jsonResponse({ users: [], total: 0 }),
    } });
    await app.workspace.start(); app.workspace.openAdmin(); await vi.waitFor(() => expect(app.state().admin.loading).toBe(false));
    await app.workspace.saveAccount({ username: 'alice', password: 'new-secret' }, user.user_id);
    expect(app.state().user).toBeNull(); expect(app.state().admin.users).toEqual([]); expect(app.state().admin.open).toBe(false);
    expect(app.state().loginError).toContain('密码已更新');
  });
  it('discards pending account lists when the dialog closes', async () => {
    const pending = deferred();
    const app = makeWorkspace({ currentUser: { ...user, is_admin: true }, routes: { '/_ui/v1/admin/users': () => pending.promise } });
    await app.workspace.start(); app.workspace.openAdmin(); app.workspace.closeAdmin();
    pending.resolve(jsonResponse({ users: [{ username: 'private' }], total: 1 }));
    await Promise.resolve(); await Promise.resolve();
    expect(app.state().admin).toMatchObject({ open: false, users: [], total: 0 });
  });
  it('closes account management when administrator privileges are revoked', async () => {
    const app = makeWorkspace({ currentUser: { ...user, is_admin: true }, routes: {
      '/_ui/v1/admin/users': () => jsonResponse({ error: { code: 'ACCESS_DENIED', message: 'revoked' } }, 403),
    } });
    await app.workspace.start(); app.workspace.openAdmin(); await vi.waitFor(() => expect(app.state().admin.open).toBe(false));
    expect(app.state().user.is_admin).toBe(false); expect(app.state().messages.at(-1).text).toContain('管理员权限已取消');
  });
  it('filters malformed plan items and reports interruption without inventing completion', () => {
    expect(normalizeTodos([null, { content: 'ok', status: 'pending' }, { content: 'bad', status: 'unknown' }])).toEqual([{ content: 'ok', status: 'pending' }]);
    expect(planSummary({ todos: [{ content: 'work', status: 'in_progress' }], status: 'failed' })).toBe('运行中断 · 已完成 0/1');
  });
});
