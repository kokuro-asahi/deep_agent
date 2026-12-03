import React from 'react';
import { act, cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it } from 'vitest';
import App from '../src/App.jsx';
import { deferred, jsonResponse, makeWorkspace, sse, user } from './helpers.js';

const admin = { ...user, is_admin: true };
const entry = (id, version = 2, summary = '用户喜欢简洁回答。') => ({ checkpoint_id: id,
  context_version: version, summary, created_at: '2026-11-20T01:00:00Z', cutoff_index: 8,
  file_path: '/state/conversation_history/test.md' });
const listing = (summaries = [], next_cursor = null) => ({ current_context_version: 3, summaries, next_cursor });
afterEach(cleanup);

async function openPanel(app, events) {
  render(<App workspace={app.workspace} />);
  await screen.findByRole('button', { name: '退出登录' });
  await act(() => app.workspace.openThread({ thread_id: 'thread_a' }));
  await events.click(screen.getByRole('button', { name: '工作区文件', exact: true }));
  await events.click(screen.getByRole('button', { name: /对话摘要/ }));
}

describe.each([['ordinary user', user], ['administrator', admin]])('%s summary history', (_, currentUser) => {
  it('shows the panel and loads summaries only when expanded', async () => {
    const app = makeWorkspace({ currentUser, routes: {
      '/_ui/v1/threads/thread_a/summaries': () => jsonResponse(listing([entry('own', 1, '自己的对话摘要')])),
    } });
    const events = userEvent.setup();
    render(<App workspace={app.workspace} />);
    await screen.findByRole('button', { name: '退出登录' });
    await act(() => app.workspace.openThread({ thread_id: 'thread_a' }));
    await events.click(screen.getByRole('button', { name: '工作区文件', exact: true }));
    expect(screen.getByRole('button', { name: '对话摘要' })).toBeTruthy();
    expect(screen.queryByText('仅管理员')).toBeNull();
    expect(app.fetchImpl.mock.calls.some(([url]) => url.includes('/summaries'))).toBe(false);
    await events.click(screen.getByRole('button', { name: '对话摘要' }));
    await screen.findByText('自己的对话摘要');
  });

  it('shows summaries under workspace files, filters versions and paginates safely', async () => {
    const app = makeWorkspace({ currentUser, routes: {
      '/_ui/v1/threads/thread_a/summaries': (url) => {
        const params = new URL(url, 'https://test').searchParams;
        return jsonResponse(params.has('context_version') ? listing([entry('old', 1, '旧上下文摘要')])
          : params.has('cursor') ? listing([entry('earlier', 1, '更早的摘要')])
            : listing([entry('new', 3, '<img src=x onerror=alert(1)>')], 'next'));
      },
    } });
    const events = userEvent.setup();
    await openPanel(app, events);
    const summary = await screen.findByText('版本 3', { selector: 'strong' });
    expect(summary.closest('aside').id).toBe('workspaceFileSidebar');
    await events.click(summary.closest('summary'));
    expect(screen.getByText('<img src=x onerror=alert(1)>')).toBeTruthy();
    expect(document.querySelector('.summary-history img')).toBeNull();
    await events.click(screen.getByRole('button', { name: '加载更早摘要' }));
    await screen.findByText('更早的摘要');
    expect(screen.getByText('<img src=x onerror=alert(1)>')).toBeTruthy();
    await events.selectOptions(screen.getByRole('combobox', { name: '摘要上下文版本' }), '1');
    await screen.findByText('旧上下文摘要');
    expect(screen.queryByText('更早的摘要')).toBeNull();
    expect(screen.queryByText('<img src=x onerror=alert(1)>')).toBeNull();
  });

  it('shows empty/error states, retries and refreshes after a conversation run', async () => {
    let failed = true, completed = false;
    const app = makeWorkspace({ currentUser, routes: {
      '/_ui/v1/threads/thread_a/summaries': () => failed ? jsonResponse({ error: { message: '摘要读取失败' } }, 502)
        : jsonResponse(listing(completed ? [entry('new')] : [])),
      '/_ui/v1/runs': () => { completed = true; return new Response(sse('run.started', { thread_id: 'thread_a' }) + sse('run.completed')); },
    } });
    const events = userEvent.setup();
    await openPanel(app, events);
    await screen.findByText('摘要读取失败');
    failed = false;
    await events.click(screen.getByRole('button', { name: '刷新摘要' }));
    await screen.findByText('当前对话所有版本尚无压缩摘要。');
    await events.type(screen.getByRole('textbox', { name: '消息内容' }), '你好');
    await events.click(screen.getByRole('button', { name: '发送消息' }));
    await screen.findByText('用户喜欢简洁回答。');
  });
});

describe.each([['ordinary user', user], ['administrator', admin]])('%s summary response isolation', (_, currentUser) => {
  it.each([200, 502])('discards previous-thread results and errors (%s)', async (status) => {
    const pending = deferred();
    const app = makeWorkspace({ currentUser, routes: { '/_ui/v1/threads/thread_a/summaries': () => pending.promise } });
    await app.workspace.start(); await app.workspace.openThread({ thread_id: 'thread_a' });
    const loading = app.workspace.loadSummaryHistory();
    await app.workspace.openThread({ thread_id: 'thread_b' });
    pending.resolve(jsonResponse(status === 200 ? listing([entry('private')]) : { error: { message: '旧错误' } }, status));
    await loading;
    expect(app.state().summaryHistory).toMatchObject({ entries: [], loading: false, error: '' });
  });

  it('discards superseded filters and clears summaries after logout', async () => {
    const pending = deferred();
    const app = makeWorkspace({ currentUser, routes: {
      '/_ui/v1/threads/thread_a/summaries': (url) => url.includes('context_version=1') ? pending.promise
        : jsonResponse(listing([entry('latest')])),
    } });
    await app.workspace.start(); await app.workspace.openThread({ thread_id: 'thread_a' });
    const old = app.workspace.loadSummaryHistory('1');
    await app.workspace.loadSummaryHistory('');
    pending.resolve(jsonResponse(listing([entry('old')]))); await old;
    expect(app.state().summaryHistory.entries[0].checkpoint_id).toBe('latest');
    await app.workspace.logout();
    expect(app.state().summaryHistory).toMatchObject({ entries: [], open: false, loading: false });
  });
});
