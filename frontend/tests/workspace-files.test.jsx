import React from 'react';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it } from 'vitest';
import App from '../src/App.jsx';
import { deferred, jsonResponse, makeWorkspace, sse } from './helpers.js';

const listing = (entries = [], extra = {}) => ({ enabled: true, initialized: true, path: '/workspace',
  entries, next_cursor: null, ...extra });
const file = (name, path = '/workspace/' + name) => ({ name, path, kind: 'file', size_bytes: 2048,
  modified_at: '2026-11-19T08:00:00Z' });
afterEach(() => { cleanup(); window.localStorage.clear(); });

describe('workspace file panel', () => {
  it('opens a private MP4 player from the workspace file list', async () => {
    const app = makeWorkspace({ routes: {
      '/_ui/v1/threads/thread_a/files/preview': () => jsonResponse({ kind: 'video', mime_type: 'video/mp4' }),
      '/_ui/v1/threads/thread_a/files': () => jsonResponse(listing([file('video.mp4')])),
    } });
    const events = userEvent.setup();
    const { container } = render(<App workspace={app.workspace} />);
    await screen.findByRole('button', { name: '退出登录' });
    await act(() => app.workspace.openThread({ thread_id: 'thread_a' }));
    await events.click(screen.getByRole('button', { name: '工作区文件', exact: true }));
    await events.click(await screen.findByRole('button', { name: '预览文件 video.mp4' }));
    await waitFor(() => expect(container.querySelector('.workspace-file-preview video')).toBeTruthy());
    const player = container.querySelector('video');
    expect(player.getAttribute('src')).toBe('/_ui/v1/threads/thread_a/files/content?path=%2Fworkspace%2Fvideo.mp4');
    expect(player.hasAttribute('controls')).toBe(true);
    fireEvent.error(player);
    expect(await screen.findByRole('alert')).toHaveProperty('textContent', '视频加载失败，可重新打开预览或下载查看。');
  });
  it('resizes the file workspace itself and remembers its width independently of execution details', async () => {
    const app = makeWorkspace(), events = userEvent.setup();
    const view = render(<App workspace={app.workspace} />);
    await screen.findByRole('button', { name: '退出登录' });
    await events.click(screen.getByRole('button', { name: '工作区文件', exact: true }));
    const separator = screen.getByRole('separator', { name: '调整工作区文件栏宽度' });
    expect(separator.getAttribute('aria-valuenow')).toBe('328');
    fireEvent.keyDown(separator, { key: 'ArrowLeft', shiftKey: true });
    expect(view.container.querySelector('.chat-layout').style.getPropertyValue('--workspace-files-width')).toBe('376px');
    expect(window.localStorage.getItem('deepagent.workspace-files-width')).toBe('376');
    expect(window.localStorage.getItem('deepagent.execution-panel-width')).toBeNull();
    await events.click(screen.getByRole('button', { name: '收起工作区文件' }));
    fireEvent.doubleClick(screen.getByRole('separator', { name: '拖动展开工作区文件栏' }));
    expect(screen.getByRole('complementary', { name: '工作区文件侧栏' })).toBeTruthy();
    expect(screen.getByRole('separator', { name: '调整工作区文件栏宽度' }).getAttribute('aria-valuenow')).toBe('328');
  });

  it('opens Markdown previews, switches to source and returns to the file list with Escape', async () => {
    const app = makeWorkspace({ routes: {
      '/_ui/v1/threads/thread_a/files/preview': () => jsonResponse({ kind: 'text', text: '# 报告\n\n<script>unsafe</script>', truncated: false }),
      '/_ui/v1/threads/thread_a/files': () => jsonResponse(listing([file('报告.md')])),
    } });
    const events = userEvent.setup();
    const { container } = render(<App workspace={app.workspace} />);
    await screen.findByRole('button', { name: '退出登录' });
    await act(() => app.workspace.openThread({ thread_id: 'thread_a' }));
    await events.click(screen.getByRole('button', { name: '工作区文件', exact: true }));
    await events.click(await screen.findByRole('button', { name: '预览文件 报告.md' }));
    await screen.findByRole('heading', { name: '报告', exact: true });
    expect(container.querySelector('.workspace-file-preview script')).toBeNull();
    expect(within(screen.getByLabelText('文件预览')).getByRole('link', { name: '下载文件' }).getAttribute('href'))
      .toBe('/_ui/v1/threads/thread_a/files/content?path=%2Fworkspace%2F%E6%8A%A5%E5%91%8A.md&download=true');
    await events.click(screen.getByRole('button', { name: '查看源码' }));
    expect(container.querySelector('.workspace-preview-source').textContent).toContain('# 报告');
    screen.getByRole('button', { name: '文件列表' }).focus();
    await events.keyboard('{Escape}');
    expect(screen.queryByLabelText('文件预览')).toBeNull();
    expect(screen.getByRole('complementary', { name: '工作区文件侧栏' })).toBeTruthy();
    expect(screen.getByRole('button', { name: '预览文件 报告.md' })).toBeTruthy();
  });
  it('loads on expansion, browses folders, refreshes and keeps names as plain text', async () => {
    const app = makeWorkspace({ routes: {
      '/_ui/v1/threads/thread_a/files': (url) => {
        const path = new URL(url, 'https://test').searchParams.get('path');
        return jsonResponse(path === '/workspace/报表' ? listing([file('季度.csv', '/workspace/报表/季度.csv')], { path })
          : listing([{ name: '报表', path: '/workspace/报表', kind: 'directory' }, file('<img src=x>')]));
      },
    } });
    const events = userEvent.setup();
    const { container } = render(<App workspace={app.workspace} />);
    await screen.findByRole('button', { name: '退出登录' });
    await act(() => app.workspace.openThread({ thread_id: 'thread_a' }));
    const calls = () => app.fetchImpl.mock.calls.filter(([url]) => url.includes('/files?'));
    expect(calls()).toHaveLength(0);
    await events.click(screen.getByRole('button', { name: '工作区文件', exact: true }));
    await screen.findByRole('button', { name: '打开文件夹 报表' });
    const sidebar = screen.getByRole('complementary', { name: '工作区文件侧栏' });
    expect(sidebar.closest('.run-progress')).toBeNull();
    expect(container.querySelector('.workspace').contains(sidebar)).toBe(false);
    expect(screen.getByText('2.0 KB')).toBeTruthy();
    expect(screen.getByText('<img src=x>')).toBeTruthy();
    expect(container.querySelector('.workspace-files-sidebar img')).toBeNull();
    await events.click(screen.getByRole('button', { name: '打开文件夹 报表' }));
    await screen.findByText('季度.csv');
    expect(screen.queryByText('<img src=x>')).toBeNull();
    await events.click(screen.getByRole('button', { name: '工作区', exact: true }));
    await screen.findByText('<img src=x>');
    const before = calls().length;
    await events.click(screen.getByRole('button', { name: '刷新工作区文件' }));
    await waitFor(() => expect(calls()).toHaveLength(before + 1));
  });

  it('shows a new-conversation hint without requesting files', async () => {
    const app = makeWorkspace();
    const events = userEvent.setup();
    render(<App workspace={app.workspace} />);
    await screen.findByRole('button', { name: '退出登录' });
    await events.click(screen.getByRole('button', { name: '工作区文件', exact: true }));
    await screen.findByText('开始对话后，可在这里查看工作文件。');
    expect(app.fetchImpl.mock.calls.some(([url]) => url.includes('/files?'))).toBe(false);
  });

  it('closes with Escape and the close control, restoring focus to the entry button', async () => {
    const app = makeWorkspace();
    const events = userEvent.setup();
    render(<App workspace={app.workspace} />);
    await screen.findByRole('button', { name: '退出登录' });
    const entry = screen.getByRole('button', { name: '工作区文件', exact: true });
    await events.click(entry);
    expect(entry.getAttribute('aria-expanded')).toBe('true');
    expect(document.activeElement).toBe(screen.getByRole('button', { name: '收起工作区文件' }));
    await events.keyboard('{Escape}');
    expect(screen.queryByRole('complementary', { name: '工作区文件侧栏' })).toBeNull();
    expect(entry.getAttribute('aria-expanded')).toBe('false');
    expect(document.activeElement).toBe(entry);
    await events.click(entry);
    await events.click(screen.getByRole('button', { name: '收起工作区文件' }));
    expect(screen.queryByRole('complementary', { name: '工作区文件侧栏' })).toBeNull();
  });

  it('loads more pages without dropping earlier entries', async () => {
    const app = makeWorkspace({ routes: { '/_ui/v1/threads/thread_a/files': (url) => jsonResponse(url.includes('cursor=')
      ? listing([file('second.txt')]) : listing([file('first.txt')], { next_cursor: 'data/thread_a/first.txt' })) } });
    const events = userEvent.setup();
    render(<App workspace={app.workspace} />);
    await screen.findByRole('button', { name: '退出登录' });
    await act(() => app.workspace.openThread({ thread_id: 'thread_a' }));
    await events.click(screen.getByRole('button', { name: '工作区文件', exact: true }));
    await events.click(await screen.findByRole('button', { name: '加载更多文件' }));
    await screen.findByText('second.txt');
    expect(screen.getByText('first.txt')).toBeTruthy();
    expect(screen.queryByRole('button', { name: '加载更多文件' })).toBeNull();
  });

  it('shows failures and lets the user retry', async () => {
    let failed = true;
    const app = makeWorkspace({ routes: { '/_ui/v1/threads/thread_a/files': () => failed
      ? jsonResponse({ error: { message: '暂时无法读取文件' } }, 502) : jsonResponse(listing()) } });
    const events = userEvent.setup();
    render(<App workspace={app.workspace} />);
    await screen.findByRole('button', { name: '退出登录' });
    await act(() => app.workspace.openThread({ thread_id: 'thread_a' }));
    await events.click(screen.getByRole('button', { name: '工作区文件', exact: true }));
    expect((await screen.findByRole('alert')).textContent).toBe('暂时无法读取文件');
    failed = false;
    await events.click(screen.getByRole('button', { name: '刷新工作区文件' }));
    await screen.findByText('这个目录还没有文件。');
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('refreshes the expanded panel after a run finishes', async () => {
    let completed = false;
    const app = makeWorkspace({ routes: {
      '/_ui/v1/threads/thread_a/files': () => jsonResponse(listing(completed ? [file('new.txt')] : [])),
      '/_ui/v1/runs': () => { completed = true; return new Response(sse('run.started', { thread_id: 'thread_a' }) + sse('run.completed')); },
    } });
    const events = userEvent.setup();
    render(<App workspace={app.workspace} />);
    await screen.findByRole('button', { name: '退出登录' });
    await act(() => app.workspace.openThread({ thread_id: 'thread_a' }));
    await events.click(screen.getByRole('button', { name: '工作区文件', exact: true }));
    await screen.findByText('这个目录还没有文件。');
    await events.type(screen.getByRole('textbox', { name: '消息内容' }), '生成文件');
    await events.click(screen.getByRole('button', { name: '发送消息' }));
    await screen.findByText('new.txt');
    expect(app.state().busy).toBe(false);
  });
});

describe('workspace file response isolation', () => {
  it('discards late previews after another file opens, the panel closes or the conversation changes', async () => {
    const pending = [deferred(), deferred(), deferred()];
    let index = 0;
    const app = makeWorkspace({ routes: {
      '/_ui/v1/threads/thread_a/files/preview': (url) => url.includes('current.md')
        ? jsonResponse({ kind: 'text', text: '当前文件' }) : pending[index++].promise,
    } });
    await app.workspace.start(); await app.workspace.openThread({ thread_id: 'thread_a' });
    app.workspace.setWorkspaceFilesOpen(true);
    const old = app.workspace.openWorkspaceFile('/workspace/old.md');
    await app.workspace.openWorkspaceFile('/workspace/current.md');
    pending[0].resolve(jsonResponse({ kind: 'text', text: '旧内容' })); await old;
    expect(app.state().filePreview.data.text).toBe('当前文件');
    const closing = app.workspace.openWorkspaceFile('/workspace/old.md');
    app.workspace.setWorkspaceFilesOpen(false);
    pending[1].resolve(jsonResponse({ kind: 'text', text: '已关闭内容' })); await closing;
    expect(app.state().filePreview.path).toBe('');
    app.workspace.setWorkspaceFilesOpen(true);
    const changing = app.workspace.openWorkspaceFile('/workspace/old.md');
    await app.workspace.openThread({ thread_id: 'thread_b' });
    pending[2].resolve(jsonResponse({ kind: 'text', text: '其他会话内容' })); await changing;
    expect(app.state().filePreview).toMatchObject({ path: '', data: null, loading: false });
  });
  it.each([200, 502])('ignores a previous conversation response, including errors (%s)', async (status) => {
    const pending = deferred();
    const app = makeWorkspace({ routes: { '/_ui/v1/threads/thread_a/files': () => pending.promise } });
    await app.workspace.start(); await app.workspace.openThread({ thread_id: 'thread_a' });
    const loading = app.workspace.loadWorkspaceFiles();
    await app.workspace.openThread({ thread_id: 'thread_b' });
    pending.resolve(jsonResponse(status === 200 ? listing([file('private.txt')]) : { error: { message: 'old error' } }, status));
    await loading;
    expect(app.state().workspaceFiles).toMatchObject({ entries: [], error: '', loading: false });
  });

  it('ignores superseded directory results and clears files on logout', async () => {
    const pending = deferred();
    const app = makeWorkspace({ routes: { '/_ui/v1/threads/thread_a/files': (url) =>
      new URL(url, 'https://test').searchParams.get('path') === '/workspace/old' ? pending.promise
        : jsonResponse(listing([file('current.txt')])) } });
    await app.workspace.start(); await app.workspace.openThread({ thread_id: 'thread_a' });
    const old = app.workspace.loadWorkspaceFiles('/workspace/old');
    await app.workspace.loadWorkspaceFiles('/workspace');
    pending.resolve(jsonResponse(listing([file('old.txt')], { path: '/workspace/old' }))); await old;
    expect(app.state().workspaceFiles.entries.map((entry) => entry.name)).toEqual(['current.txt']);
    await app.workspace.logout();
    expect(app.state().workspaceFiles).toMatchObject({ entries: [], open: false, path: '/workspace' });
  });
});
