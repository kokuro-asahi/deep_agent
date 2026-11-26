import React from 'react';
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import { Artifact } from '../src/components/Messages.jsx';
import { jsonResponse, makeWorkspace, sse, streamResponse } from './helpers.js';

afterEach(cleanup);
const pdf = { type: 'file', file_name: '报告.pdf', source_file_id: 'pdf-1', size_bytes: 10,
  url: 'https://frontend.example/report.pdf', expires_at: new Date(Date.now() + 3600000).toISOString() };
const owned = { ...pdf, attachment_id: 'att_pdf', path: '/workspace/uploads/report.pdf',
  url: '/v1/threads/chat/files/content?path=%2Fworkspace%2Fuploads%2Freport.pdf&download=true' };

it.each(['ready', 'failed'])('updates PDF parsing progress and keeps owned download links (%s)', async (status) => {
  const output = streamResponse();
  const app = makeWorkspace({ routes: {
    '/v1/attachments': () => jsonResponse(pdf),
    '/v1/runs/r1/events': () => output.response,
    '/v1/runs': () => jsonResponse({ run_id: 'r1', thread_id: 'chat', status: 'running' }, 202),
  } });
  await app.workspace.start();
  await app.workspace.addFiles([new File(['pdf'], '报告.pdf', { type: 'application/pdf' })]);
  const running = app.workspace.send();
  await vi.waitFor(() => expect(app.state().runId).toBe('r1'));
  output.push(sse('run.started', { thread_id: 'chat' })
    + sse('attachments.imported', { attachments: [owned] })
    + sse('attachments.parsing', { attachments: [{ ...owned, parsed_document: { status: 'processing' } }] }));
  await vi.waitFor(() => expect(app.state().plan.label).toBe('正在解析 PDF…'));
  expect(app.state().messages[0].artifacts[0].parsed_document.status).toBe('processing');
  output.push(sse(status === 'ready' ? 'attachments.parsed' : 'attachments.parse_failed', {
    attachments: [{ ...owned, parsed_document: { status, error: status === 'failed' ? '解析失败' : undefined } }],
  }) + sse(status === 'ready' ? 'run.completed' : 'run.failed', { error: { message: '解析失败' } }));
  output.close();
  await running;
  expect(app.state().messages[0].artifacts[0]).toMatchObject({ url: owned.url, parsed_document: { status } });
  expect(app.state().busy).toBe(false);
  app.workspace.dispose();
});

it.each([
  [{ status: 'processing' }, 'PDF 解析中'],
  [{ status: 'ready', failed_page_count: 0 }, 'PDF 已解析'],
  [{ status: 'ready', failed_page_count: 1 }, 'PDF 部分页面解析失败'],
  [{ status: 'failed', error: '文件损坏，请重试' }, '文件损坏，请重试'],
])('renders parsing status on the PDF attachment card', (parsed_document, label) => {
  render(<Artifact block={{ ...owned, parsed_document }} />);
  expect(screen.getByText(new RegExp(label))).toBeTruthy();
  expect(screen.getByRole('link', { name: '下载文件' }).getAttribute('href')).toBe(owned.url);
});
