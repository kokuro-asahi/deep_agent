import React from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import App from '../src/App.jsx';
import { safeHttpUrl } from '../src/artifacts.js';
import { deferred, jsonResponse, makeWorkspace, sse } from './helpers.js';

afterEach(cleanup);
const descriptor = (name = 'notes.txt') => ({ type: name.endsWith('.png') ? 'image' : 'file',
  file_name: name, url: `https://frontend.example/${name}?signature=test`, source_file_id: name,
  size_bytes: 3, expires_at: new Date(Date.now() + 3600000).toISOString() });

describe('draft attachments', () => {
  it('uploads multipart without needing a thread and sends attachment-only messages', async () => {
    let upload, message;
    const ownedUrl = '/_ui/v1/threads/saved/files/content?path=%2Fworkspace%2Fuploads%2Fnotes.txt&download=true';
    const app = makeWorkspace({ routes: {
      '/_ui/v1/attachments': (_, options) => { upload = options; return jsonResponse(descriptor()); },
      '/_ui/v1/runs': (_, options) => {
        message = JSON.parse(options.body);
        return new Response(sse('run.started', { thread_id: 'saved' }) + sse('attachments.imported', {
          attachments: [{ ...descriptor(), url: ownedUrl }] }) + sse('run.completed'));
      },
    } });
    await app.workspace.start();
    await app.workspace.addFiles([new File(['abc'], 'notes.txt', { type: 'text/plain' })]);
    expect(upload.body).toBeInstanceOf(FormData);
    expect(upload.headers).toBeUndefined();
    expect(app.state().threadId).toBe('');
    await app.workspace.send();
    expect(message.thread_id).toBeNull();
    expect(message.content[0]).toMatchObject({ type: 'file', source_file_id: 'notes.txt' });
    expect(message.content[0].expires_at).toBeUndefined();
    expect(app.state().attachments).toEqual([]);
    expect(app.state().messages[0].artifacts[0].url).toBe(ownedUrl);
  });

  it('blocks sending while uploading and supports failed-upload retry', async () => {
    const pending = deferred(); let attempts = 0;
    const app = makeWorkspace({ routes: { '/_ui/v1/attachments': () => ++attempts === 1 ? pending.promise : jsonResponse(descriptor()) } });
    await app.workspace.start();
    const adding = app.workspace.addFiles([new File(['abc'], 'notes.txt')]);
    await app.workspace.send();
    expect(app.fetchImpl.mock.calls.some(([path]) => path === '/_ui/v1/runs')).toBe(false);
    pending.resolve(jsonResponse({ error: { message: '网络错误' } }, 502));
    await adding;
    expect(app.state().attachments[0]).toMatchObject({ status: 'failed', error: '网络错误' });
    await app.workspace.retryAttachment(app.state().attachments[0].id);
    expect(app.state().attachments[0].status).toBe('ready');
  });

  it('aborts removed uploads and ignores late responses after a new chat', async () => {
    const pending = deferred(); let signal;
    const app = makeWorkspace({ routes: { '/_ui/v1/attachments': (_, options) => { signal = options.signal; return pending.promise; } } });
    await app.workspace.start();
    const adding = app.workspace.addFiles([new File(['abc'], 'notes.txt')]);
    app.workspace.newThread();
    expect(signal.aborted).toBe(true);
    pending.resolve(jsonResponse(descriptor())); await adding;
    expect(app.state().attachments).toEqual([]);
  });

  it('enforces count, image format and size limits before uploading', async () => {
    const app = makeWorkspace({ routes: { '/_ui/v1/attachments': () => jsonResponse(descriptor()) } });
    await app.workspace.start();
    await app.workspace.addFiles([new File(['x'], 'unsupported.svg', { type: 'image/svg+xml' })]);
    expect(app.state().attachmentError).toContain('PNG');
    const large = new File(['x'], 'large.txt'); Object.defineProperty(large, 'size', { value: 51 * 1024 * 1024 });
    await app.workspace.addFiles([large]);
    expect(app.state().attachmentError).toContain('50 MiB');
    await app.workspace.addFiles(Array.from({ length: 9 }, (_, i) => new File(['x'], `${i}.txt`)));
    expect(app.state().attachments).toHaveLength(8);
    expect(app.state().attachmentError).toContain('8 个');
  });

  it('releases image previews when removing files or signing out', async () => {
    const create = vi.fn(() => 'blob:preview'), revoke = vi.fn();
    vi.stubGlobal('URL', Object.assign(class extends URL {}, { createObjectURL: create, revokeObjectURL: revoke }));
    try {
      const app = makeWorkspace({ routes: { '/_ui/v1/attachments': () => jsonResponse(descriptor('photo.png')) } });
      await app.workspace.start(); await app.workspace.addFiles([new File(['png'], 'photo.png', { type: 'image/png' })]);
      app.workspace.removeAttachment(app.state().attachments[0].id);
      expect(revoke).toHaveBeenCalledWith('blob:preview');
      await app.workspace.addFiles([new File(['png'], 'photo.png', { type: 'image/png' })]);
      await app.workspace.logout();
      expect(app.state().attachments).toEqual([]);
      expect(revoke).toHaveBeenCalledTimes(2);
    } finally { vi.unstubAllGlobals(); }
  });
});

describe('composer upload interactions', () => {
  it('accepts file drops and clipboard images with a minimal composer', async () => {
    const app = makeWorkspace({ routes: { '/_ui/v1/attachments': (_, options) =>
      jsonResponse(descriptor(options.body.get('file').name)) } });
    render(<App workspace={app.workspace} />);
    await screen.findByRole('button', { name: '退出登录' });
    const composer = document.querySelector('#composer');
    const documentFile = new File(['abc'], 'notes.txt', { type: 'text/plain' });
    const transfer = { types: ['Files'], files: [documentFile], items: [] };
    fireEvent.dragEnter(composer, { dataTransfer: transfer });
    expect(screen.getByText('松开即可添加文件或图片')).toBeTruthy();
    fireEvent.drop(composer, { dataTransfer: transfer });
    await screen.findByText('notes.txt');
    await waitFor(() => expect(app.state().attachments[0].status).toBe('ready'));
    const png = new File(['png'], 'screenshot.png', { type: 'image/png' });
    fireEvent.paste(screen.getByRole('textbox', { name: '消息内容' }), { clipboardData: { files: [png] } });
    await screen.findByText('screenshot.png');
    fireEvent.drop(composer, { dataTransfer: { types: ['Files'], items: [],
      files: [new File(['x'], 'picked.pdf', { type: 'application/pdf' })] } });
    await screen.findByText('picked.pdf');
    await waitFor(() => expect(app.state().attachments.every((item) => item.status === 'ready')).toBe(true));
    fireEvent.click(screen.getByRole('button', { name: '移除附件 notes.txt' }));
    expect(screen.queryByText('notes.txt')).toBeNull();
    expect(screen.queryByRole('button', { name: '添加附件' })).toBeNull();
    expect(screen.queryByRole('button', { name: '添加图片链接' })).toBeNull();
    expect(screen.queryByText('深度思考')).toBeNull();
    app.workspace.dispose();
  });
});

describe('authenticated uploaded-file links', () => {
  it('allows only the scoped workspace content endpoint', () => {
    const url = '/_ui/v1/threads/thread_owned/files/content?path=%2Fworkspace%2Fuploads%2Ffile.txt&download=true';
    expect(safeHttpUrl(url)).toBe(url);
    for (const bad of ['/_ui/v1/threads/x/files/content?path=/etc/passwd',
      '/_ui/v1/threads/x/files/content?path=/workspace/../secret',
      '/_ui/v1/threads/x/files/content?path=/workspace/a&redirect=https://evil.test',
      '//evil.test/_ui/v1/threads/x/files/content?path=/workspace/a']) expect(safeHttpUrl(bad)).toBe('');
  });
});
