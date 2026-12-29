import React from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import App from '../src/App.jsx';
import { Artifact, Messages, TaskPlan } from '../src/components/Messages.jsx';
import { renderMarkdown } from '../src/markdown.js';
import { isPdfPreview } from '../src/artifacts.js';
import { deferred, jsonResponse, makeWorkspace, sse, user } from './helpers.js';

afterEach(cleanup);

describe('Markdown, artifacts, and scrolling', () => {
  it('terminates on every prefix of a streamed Markdown answer, including partial markers', () => {
    const answer = ['## 审批结论', '', '**结论：** 需要按制度审批。', '- 提交申请', '1. 等待审批', '', '> 依据', '',
      '| 部门 | 审批人 |', '| --- | --- |', '| 财务部 | 负责人 |', '', '```text', 'code', '```', '', '---', '请核对来源。'].join('\n');
    for (let index = 0; index <= answer.length; index++) expect(typeof renderMarkdown(answer.slice(0, index))).toBe('string');
    for (const marker of ['# ', '## ', '###### ', '- ', '* ', '+ ', '1. ', '  -\t']) expect(renderMarkdown(marker)).toContain(marker);
    const html = renderMarkdown(answer);
    for (const tag of ['<h2>', '<strong>', '<ul>', '<ol>', '<blockquote>', '<table>', '<pre>', '<hr>']) expect(html).toContain(tag);
  });
  it('escapes model HTML and executable links', () => {
    const { container } = render(<Messages threadId="one" messages={[{ id: 1, role: 'assistant', text: '<script>alert(1)</script>\n\n[x](javascript:alert(1))' }]} />);
    expect(container.querySelector('script')).toBeNull(); expect(container.querySelector('a')).toBeNull();
    expect(container.textContent).toContain('<script>');
  });
  it('keeps task content as text and does not mark unfinished work completed', () => {
    const { container } = render(<TaskPlan plan={{ status: 'completed', todos: [{ content: '<img src=x>', status: 'in_progress' }] }} />);
    expect(container.querySelector('img')).toBeNull(); expect(screen.getByText('未确认完成')).toBeTruthy();
    expect(screen.getByText('<img src=x>')).toBeTruthy();
  });
  const artifactRoot = '/_ui/v1/artifacts/sandbox/payload.' + 'a'.repeat(64);
  const metadata = { url: `${artifactRoot}/presentation.pptx`, file_name: '演示.pptx', slide_count: 5, size_bytes: 2048,
    preview_status: 'ready', preview_mime_type: 'application/pdf', preview_url: `${artifactRoot}/presentation.pdf` };
  it('renders PPT downloads and loads the authenticated PDF preview only when opened', async () => {
    const { container } = render(<Artifact block={{ type: 'file', metadata }} />);
    const download = screen.getByRole('link', { name: '下载 PPT' });
    expect(download.getAttribute('href')).toBe(metadata.url); expect(container.textContent).toContain('5 页 · 2 KB');
    const frame = screen.getByTitle('演示.pptx 预览'); expect(frame.hasAttribute('src')).toBe(false);
    const details = container.querySelector('details'); details.open = true; fireEvent(details, new Event('toggle'));
    await waitFor(() => expect(frame.getAttribute('src')).toBe(`${metadata.preview_url}#view=FitH`));
  });
  it.each(['javascript:alert(1)', 'https://elsewhere.example/a.pdf', 'https://user:pass@bucket.example/a.pdf', 'https://bucket.example/a.html'])('rejects an unsafe PDF preview: %s', (preview_url) => {
    expect(isPdfPreview({ ...metadata, preview_url })).toBe(false);
  });
  it('rejects unsafe image and download URLs while retaining unavailable-preview downloads', () => {
    const { container, rerender } = render(<Artifact block={{ type: 'file', url: 'javascript:alert(1)' }} />);
    expect(container.children).toHaveLength(0);
    rerender(<Artifact block={{ type: 'image', url: 'javascript:alert(1)' }} />); expect(container.querySelector('img')).toBeNull();
    rerender(<Artifact block={{ type: 'file', metadata: { ...metadata, preview_status: 'unavailable' } }} />);
    expect(screen.getByRole('link', { name: '下载 PPT' })).toBeTruthy(); expect(screen.getByText('预览暂不可用，可下载 PPT 查看。')).toBeTruthy();
  });
  it('pauses following output when the reader scrolls up and resumes at the bottom', () => {
    const messages = [{ id: 1, role: 'assistant', text: 'start' }];
    const { rerender } = render(<Messages messages={messages} threadId="one" />);
    const area = screen.getByLabelText('对话消息');
    Object.defineProperties(area, { scrollHeight: { value: 1200, configurable: true }, clientHeight: { value: 400 } });
    rerender(<Messages messages={[...messages, { id: 2, role: 'assistant', text: 'next' }]} threadId="one" />);
    expect(area.scrollTop).toBe(800);
    area.scrollTop = 200; fireEvent.scroll(area);
    rerender(<Messages messages={[...messages, { id: 3, role: 'assistant', text: 'more' }]} threadId="one" />);
    expect(area.scrollTop).toBe(200);
    area.scrollTop = 800; fireEvent.scroll(area);
    Object.defineProperty(area, 'scrollHeight', { value: 1400 });
    rerender(<Messages messages={[...messages]} threadId="one" />); expect(area.scrollTop).toBe(1000);
  });
});

describe('React workspace interactions', () => {
  it('locks the workspace before login, clears the password, and unlocks after login', async () => {
    const app = makeWorkspace({ currentUser: null }); const events = userEvent.setup();
    render(<App workspace={app.workspace} />);
    await waitFor(() => expect(screen.getByLabelText('账号').disabled).toBe(false));
    expect(document.querySelector('.workspace').hasAttribute('inert')).toBe(true);
    await events.type(screen.getByLabelText('账号'), 'alice'); await events.type(screen.getByLabelText('密码'), 'secret');
    await events.click(screen.getByRole('button', { name: '登录工作区' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(screen.getByLabelText('消息内容').disabled).toBe(false); expect(screen.queryByDisplayValue('secret')).toBeNull();
    expect(document.activeElement).toBe(screen.getByLabelText('消息内容'));
  });
  it('renders errors on invalid credentials and clears the password field', async () => {
    const app = makeWorkspace({ currentUser: null, routes: { '/_ui/v1/auth/login': () => jsonResponse({ error: { message: '账号或密码错误' } }, 401) } });
    const events = userEvent.setup(); render(<App workspace={app.workspace} />);
    await waitFor(() => expect(screen.getByLabelText('密码').disabled).toBe(false));
    await events.type(screen.getByLabelText('账号'), 'alice'); await events.type(screen.getByLabelText('密码'), 'wrong');
    await events.click(screen.getByRole('button', { name: '登录工作区' }));
    await screen.findByText('账号或密码错误'); expect(screen.getByLabelText('密码').value).toBe('');
    expect(screen.getByLabelText('消息内容').disabled).toBe(true);
  });
  it('configures a custom role and skill, then streams messages and search results', async () => {
    const app = makeWorkspace({ routes: { '/_ui/v1/runs': () => new Response(
      sse('run.started', { thread_id: 'saved' }) + sse('tool.call.started', { tool_type: 'bocha_search', tool_call_id: 'a', arguments: { query: '<script>unsafe</script>' } })
      + sse('tool.call.completed', { tool_type: 'bocha_search', tool_call_id: 'a', result: { results: [{ title: '资料', url: 'javascript:alert(1)', snippet: '<img src=x>' }] } })
      + sse('message.delta', { text: '## 最终回答' }) + sse('run.completed')) } });
    const events = userEvent.setup(); const { container } = render(<App workspace={app.workspace} />);
    await screen.findByRole('button', { name: '退出登录' }); await events.click(screen.getByRole('button', { name: '配置 Agent' }));
    await events.selectOptions(screen.getByLabelText('选择 Agent 角色'), '');
    await events.type(screen.getByLabelText('系统指令'), 'helpful'); await events.click(screen.getByRole('checkbox', { name: /PPT 生成/ }));
    await events.click(screen.getByRole('button', { name: '关闭设置' }));
    await events.type(screen.getByLabelText('消息内容'), 'question'); await events.click(screen.getByRole('button', { name: '发送消息' }));
    await screen.findByRole('heading', { name: '最终回答' });
    const [, options] = app.fetchImpl.mock.calls.find(([path]) => path === '/_ui/v1/runs');
    expect(JSON.parse(options.body)).toMatchObject({ agent_role: null, agent_prompt: 'helpful', active_skill_ids: ['ppt-generation'] });
    const timings = app.fetchImpl.mock.calls.filter(([path]) => path.endsWith('/timing'))
      .map(([, request]) => JSON.parse(request.body).event_name);
    expect(timings).toContain('browser.first_text_rendered');
    expect(timings).toContain('browser.terminal_received');
    expect(container.querySelector('.tool-result img')).toBeNull(); expect(container.querySelector('.tool-result a')).toBeNull();
    expect(screen.getByLabelText('选择 Agent 角色').disabled).toBe(true);
  });
  it('shows account management only to administrators and preserves account IDs on edit', async () => {
    const account = { ...user, user_id: 'bob-id', username: 'bob', is_active: true };
    const app = makeWorkspace({ currentUser: { ...user, is_admin: true }, routes: {
      '/_ui/v1/admin/users': (_, options) => options.method === 'PATCH' ? jsonResponse(account) : jsonResponse({ users: [account], total: 1 }),
    } });
    const events = userEvent.setup(); render(<App workspace={app.workspace} />);
    await events.click(await screen.findByRole('button', { name: '账户管理' }));
    await events.click(await screen.findByRole('button', { name: '编辑' }));
    const form = screen.getByRole('form', { name: '编辑账号' });
    await events.clear(within(form).getByLabelText('账号')); await events.type(within(form).getByLabelText('账号'), 'robert');
    await events.click(within(form).getByRole('button', { name: '保存修改' }));
    await screen.findByText('账号已更新。');
    const [path, options] = app.fetchImpl.mock.calls.find(([, options]) => options?.method === 'PATCH');
    expect(path).toBe('/_ui/v1/admin/users/bob-id'); expect(JSON.parse(options.body)).toEqual({ username: 'robert', access_level: 1, is_admin: false, is_active: true });
    await events.click(screen.getByRole('button', { name: '关闭账户管理' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(document.activeElement).toBe(screen.getByRole('button', { name: '账户管理' }));
  });
  it('hides the administrator entry from ordinary users', async () => {
    const app = makeWorkspace(); render(<App workspace={app.workspace} />);
    await screen.findByRole('button', { name: '退出登录' });
    expect(screen.queryByRole('button', { name: '账户管理' })).toBeNull();
  });
  it('keeps focus inside the login dialog and closes settings with Escape', async () => {
    const app = makeWorkspace({ currentUser: null }); const events = userEvent.setup(); render(<App workspace={app.workspace} />);
    await waitFor(() => expect(screen.getByLabelText('账号').disabled).toBe(false));
    screen.getByRole('button', { name: '登录工作区' }).focus(); await events.tab();
    expect(document.activeElement).toBe(screen.getByLabelText('账号'));
    await events.type(screen.getByLabelText('账号'), 'alice'); await events.type(screen.getByLabelText('密码'), 'secret');
    await events.click(screen.getByRole('button', { name: '登录工作区' }));
    await events.click(await screen.findByRole('button', { name: '配置 Agent' })); await events.keyboard('{Escape}');
    expect(screen.getByRole('button', { name: '配置 Agent' }).getAttribute('aria-expanded')).toBe('false');
  });
});

it('keeps signed download paths intact and refuses a foreign artifact origin', () => {
  const path = '/v1/artifacts/sandbox/two_under_scores.' + 'a'.repeat(64) + '/report.pdf';
  const html = renderMarkdown('[下载](' + path + ') [错误](https://foreign.invalid' + path + ') [来源](https://example.com/a_b_c)');
  expect(html).toContain('href="/_ui' + path + '"');
  expect(html).not.toContain('foreign.invalid');
  expect(html).toContain('href="https://example.com/a_b_c"');
});
