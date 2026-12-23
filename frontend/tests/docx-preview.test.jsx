import React from 'react';
import { readFileSync } from 'node:fs';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it } from 'vitest';
import { renderDocx } from '../src/docx.js';
import WorkspaceFilePreview from '../src/components/WorkspaceFilePreview.jsx';
import { deferred, jsonResponse, makeWorkspace } from './helpers.js';

// A minimal Word archive with a heading, table, embedded PNG and unsafe hyperlink.
const documentBytes = readFileSync('tests/fixtures/preview.docx');
const documentBuffer = () => Uint8Array.from(documentBytes).buffer;
afterEach(cleanup);

async function openWorkspace(routes) {
  const app = makeWorkspace({ routes });
  await app.workspace.start();
  await app.workspace.openThread({ thread_id: 'thread_a' });
  app.workspace.setWorkspaceFilesOpen(true);
  return app;
}

it('renders a real DOCX heading, table and embedded image while removing active links', async () => {
  const html = await renderDocx(documentBuffer());
  const { container } = render(<div dangerouslySetInnerHTML={{ __html: html }} />);
  expect(screen.getByRole('heading', { name: '中文预览标题' })).toBeTruthy();
  expect(screen.getByRole('cell', { name: '表格内容' })).toBeTruthy();
  expect(container.querySelector('strong').textContent).toBe('加粗正文');
  expect(container.querySelector('img').src).toMatch(/^data:image\/png;base64,/);
  expect(container.querySelector('script, [href^="javascript:"]')).toBeNull();
  expect(screen.getByText('<script>alert(1)</script>')).toBeTruthy();
});

it('loads DOCX with session credentials and displays it in the file panel', async () => {
  const app = await openWorkspace({
    '/_ui/v1/threads/thread_a/files/preview': () => jsonResponse({ kind: 'docx' }),
    '/_ui/v1/threads/thread_a/files/content': () => new Response(documentBytes),
  });
  await app.workspace.openWorkspaceFile('/workspace/报告.docx');
  render(<WorkspaceFilePreview state={app.state()} workspace={app.workspace} />);
  expect(screen.getByRole('heading', { name: '中文预览标题' })).toBeTruthy();
  expect(screen.getByRole('link', { name: '下载文件' }).href).toContain('download=true');
  const [url, options] = app.fetchImpl.mock.calls.find(([url]) => url.includes('/files/content'));
  expect(url).toContain('path=%2Fworkspace%2F');
  expect(options.credentials).toBe('same-origin');
});

it('shows a friendly conversion error and retries a broken DOCX', async () => {
  let broken = true;
  const app = await openWorkspace({
    '/_ui/v1/threads/thread_a/files/preview': () => jsonResponse({ kind: 'docx' }),
    '/_ui/v1/threads/thread_a/files/content': () => new Response(broken ? 'broken' : documentBytes),
  });
  await app.workspace.openWorkspaceFile('/workspace/报告.docx');
  const view = render(<WorkspaceFilePreview state={app.state()} workspace={app.workspace} />);
  expect(screen.getByRole('alert').textContent).toContain('DOCX 预览失败');
  broken = false;
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '重试' }));
    await waitFor(() => expect(app.state().filePreview.loading).toBe(false)); });
  view.rerender(<WorkspaceFilePreview state={app.state()} workspace={app.workspace} />);
  expect(screen.getByRole('heading', { name: '中文预览标题' })).toBeTruthy();
});

it.each(['switch', 'close', 'thread'])('discards late DOCX content after %s', async (action) => {
  const pending = deferred();
  const app = await openWorkspace({
    '/_ui/v1/threads/thread_a/files/preview': (url) => jsonResponse(url.includes('docx')
      ? { kind: 'docx' } : { kind: 'text', text: '当前文件' }),
    '/_ui/v1/threads/thread_a/files/content': () => pending.promise,
  });
  const loading = app.workspace.openWorkspaceFile('/workspace/报告.docx');
  await waitFor(() => expect(app.fetchImpl.mock.calls.some(([url]) => url.includes('/files/content'))).toBe(true));
  if (action === 'switch') await app.workspace.openWorkspaceFile('/workspace/current.txt');
  if (action === 'close') app.workspace.setWorkspaceFilesOpen(false);
  if (action === 'thread') await app.workspace.openThread({ thread_id: 'thread_b' });
  pending.resolve(new Response(documentBytes));
  await loading;
  expect(app.state().filePreview.data?.html).toBeUndefined();
  expect(app.state().filePreview.path).toBe(action === 'switch' ? '/workspace/current.txt' : '');
});
