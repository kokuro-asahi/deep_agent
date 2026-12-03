import React from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import App from '../src/App.jsx';
import { deferred, jsonResponse, makeWorkspace, sse, streamResponse } from './helpers.js';

afterEach(cleanup);
const threads = [{ thread_id: 'chat-a', title: '第一段对话' }, { thread_id: 'chat-b', title: '第二段对话' }];
const noContent = () => new Response(null, { status: 204 });
function fixture(handler, extra = {}) {
  return makeWorkspace({ routes: {
    ...extra,
    '/_ui/v1/threads/mine': extra['/_ui/v1/threads/mine'] || (() => jsonResponse({ threads })),
    '/_ui/v1/threads/': (path, options) => options.method === 'DELETE' ? handler(path, options)
      : jsonResponse({ messages: [] }),
  } });
}

describe('thread deletion', () => {
  it('has a separate trash button, cancels without a request, then deletes the chosen thread', async () => {
    const remove = vi.fn(() => noContent());
    const app = fixture(remove);
    render(<App workspace={app.workspace} />);
    fireEvent.click(await screen.findByRole('button', { name: '删除对话：第二段对话' }));
    const dialog = screen.getByRole('dialog', { name: '删除这段对话？' });
    expect(within(dialog).getByText('第二段对话')).toBeTruthy();
    expect(app.state().threadId).toBe(''); // Trash never opens the conversation.
    fireEvent.click(within(dialog).getByRole('button', { name: '取消' }));
    expect(remove).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '删除对话：第二段对话' }));
    fireEvent.click(screen.getByRole('button', { name: '确认删除' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(remove).toHaveBeenCalledTimes(1);
    expect(remove.mock.calls[0][0]).toBe('/_ui/v1/threads/chat-b');
    expect(screen.queryByRole('button', { name: '第二段对话' })).toBeNull();
    expect(screen.getByRole('button', { name: '第一段对话' })).toBeTruthy();
  });

  it('clears the current conversation and rejects its late history response after deletion', async () => {
    const pending = deferred();
    const app = fixture(() => noContent(), {
      '/_ui/v1/threads/chat-a': (_, options) => options.method === 'DELETE' ? noContent() : pending.promise,
    });
    await app.workspace.start();
    const opening = app.workspace.openThread(threads[0]);
    app.workspace.configure({ prompt: 'draft in deleted conversation' });
    app.workspace.requestThreadDeletion(threads[0]);
    await app.workspace.deleteThread();
    expect(app.state()).toMatchObject({ threadId: '', prompt: '', messages: [], runId: '-', busy: false });
    pending.resolve(jsonResponse({ messages: [{ user: { content: [{ type: 'text', text: 'late history' }] } }] }));
    await opening;
    expect(app.state().messages).toEqual([]);
    expect(app.state().threads.map((thread) => thread.thread_id)).toEqual(['chat-b']);
    app.workspace.dispose();
  });

  it('keeps the thread and shows a conflict, then allows retry', async () => {
    let busy = true;
    const app = fixture(() => busy ? jsonResponse({ error: { code: 'SESSION_BUSY', message: '会话仍在执行' } }, 409) : noContent());
    render(<App workspace={app.workspace} />);
    fireEvent.click(await screen.findByRole('button', { name: '删除对话：第一段对话' }));
    fireEvent.click(screen.getByRole('button', { name: '确认删除' }));
    expect((await screen.findByRole('alert')).textContent).toBe('会话仍在执行');
    expect(app.state().threads).toHaveLength(2);
    busy = false;
    fireEvent.click(screen.getByRole('button', { name: '确认删除' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(app.state().threads).toHaveLength(1);
  });

  it('sends only one request while deletion is pending and discards late list refreshes', async () => {
    const pending = deferred(), refresh = deferred();
    let listCalls = 0;
    const remove = vi.fn(() => pending.promise);
    const app = fixture(remove, { '/_ui/v1/threads/mine': () => ++listCalls === 1
      ? jsonResponse({ threads }) : refresh.promise });
    await app.workspace.start();
    const refreshing = app.workspace.loadThreads();
    app.workspace.requestThreadDeletion(threads[0]);
    const deleting = app.workspace.deleteThread();
    await app.workspace.deleteThread();
    expect(remove).toHaveBeenCalledTimes(1);
    app.workspace.closeThreadDeletion();
    expect(app.state().threadDeletion.deleting).toBe(true);
    pending.resolve(noContent()); await deleting;
    refresh.resolve(jsonResponse({ threads })); await refreshing;
    expect(app.state().threads).toEqual([threads[1]]);
    app.workspace.dispose();
  });

  it('treats an already deleted thread as removed and encodes its path', async () => {
    const item = { thread_id: 'chat/a ?#', title: '特殊 ID' };
    const remove = vi.fn(() => jsonResponse({}, 404));
    const app = fixture(remove, { '/_ui/v1/threads/mine': () => jsonResponse({ threads: [item] }) });
    await app.workspace.start();
    app.workspace.requestThreadDeletion(item); await app.workspace.deleteThread();
    expect(remove.mock.calls[0][0]).toBe('/_ui/v1/threads/chat%2Fa%20%3F%23');
    expect(app.state().threads).toEqual([]);
    expect(app.state().threadDeletion.threadId).toBe('');
    app.workspace.dispose();
  });

  it('does not delete or interrupt the active run when removing a different conversation', async () => {
    const output = streamResponse();
    let signal;
    const app = fixture(() => noContent(), { '/_ui/v1/runs': (_, options) => { signal = options.signal; return output.response; } });
    await app.workspace.start(); await app.workspace.openThread(threads[0]);
    app.workspace.configure({ prompt: 'question' });
    const running = app.workspace.send();
    await vi.waitFor(() => expect(signal).toBeDefined());
    app.workspace.requestThreadDeletion(threads[0]);
    expect(app.state().threadDeletion.threadId).toBe('');
    app.workspace.requestThreadDeletion(threads[1]); await app.workspace.deleteThread();
    expect(app.state()).toMatchObject({ threadId: 'chat-a', busy: true });
    expect(signal.aborted).toBe(false);
    output.push(sse('run.completed')); output.close(); await running;
    app.workspace.dispose();
  });

  it('ignores a deletion response from a logged out account', async () => {
    const pending = deferred();
    const app = fixture(() => pending.promise);
    await app.workspace.start();
    app.workspace.requestThreadDeletion(threads[0]);
    const deleting = app.workspace.deleteThread();
    await app.workspace.logout();
    pending.resolve(noContent()); await deleting;
    expect(app.state()).toMatchObject({ user: null, threads: [], threadDeletion: { threadId: '', error: '', deleting: false } });
    app.workspace.dispose();
  });
});
