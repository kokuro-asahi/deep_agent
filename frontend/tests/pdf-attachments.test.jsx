import React from 'react';
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import { Artifact } from '../src/components/Messages.jsx';
import { jsonResponse, makeWorkspace, sse, streamResponse } from './helpers.js';

afterEach(cleanup);
const pdf = { type: 'file', file_name: '报告.pdf', source_file_id: 'pdf-1', size_bytes: 10,
  url: 'https://frontend.example/report.pdf', expires_at: new Date(Date.now() + 3600000).toISOString() };
const owned = { ...pdf, attachment_id: 'att_pdf', path: '/workspace/uploads/report.pdf',
  url: '/_ui/v1/threads/chat/files/content?path=%2Fworkspace%2Fuploads%2Freport.pdf&download=true' };

it.each([['pdf', 'ready'], ['pdf', 'failed'], ['docx', 'ready'], ['docx', 'failed']])('updates %s parsing progress and keeps owned download links (%s)', async (kind, status) => {
  const source = kind === 'pdf' ? pdf : { ...pdf, file_name: '报告.docx', source_file_id: 'word-1',
    mime_type: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document' };
  const attachment = { ...owned, ...source, attachment_id: 'att_' + kind, path: `/workspace/uploads/report.${kind}`, url: owned.url };
  const output = streamResponse();
  const app = makeWorkspace({ routes: {
    '/_ui/v1/attachments': () => jsonResponse(source),
    '/_ui/v1/runs/r1/events': () => output.response,
    '/_ui/v1/runs': () => jsonResponse({ run_id: 'r1', thread_id: 'chat', status: 'running' }, 202),
  } });
  await app.workspace.start();
  await app.workspace.addFiles([new File([kind], source.file_name, { type: kind === 'pdf' ? 'application/pdf' : source.mime_type })]);
  const running = app.workspace.send();
  await vi.waitFor(() => expect(app.state().runId).toBe('r1'));
  output.push(sse('run.started', { thread_id: 'chat' })
    + sse('attachments.imported', { attachments: [attachment] })
    + sse('attachments.parsing', { attachments: [{ ...attachment, parsed_document: { status: 'processing' } }] }));
  await vi.waitFor(() => expect(app.state().plan.label).toBe(kind === 'pdf' ? '正在解析 PDF…' : '正在解析文档…'));
  expect(app.state().messages[0].artifacts[0].parsed_document.status).toBe('processing');
  output.push(sse(status === 'ready' ? 'attachments.parsed' : 'attachments.parse_failed', {
    attachments: [{ ...attachment, parsed_document: { status, error: status === 'failed' ? '解析失败' : undefined } }],
  }) + sse(status === 'ready' ? 'run.completed' : 'run.failed', { error: { message: '解析失败' } }));
  output.close();
  await running;
  expect(app.state().messages[0].artifacts[0]).toMatchObject({ url: owned.url, parsed_document: { status } });
  expect(app.state().busy).toBe(false);
  app.workspace.dispose();
});

it.each([
  [{ status: 'processing' }, 'Word 解析中'],
  [{ status: 'ready', format: 'docx' }, 'Word 已解析'],
  [{ status: 'failed' }, 'Word 解析失败'],
])('renders Word parsing status without a PDF label', (parsed_document, label) => {
  render(<Artifact block={{ ...owned, file_name: '报告.docx', parsed_document }} />);
  expect(screen.getByText(new RegExp(label))).toBeTruthy();
  expect(screen.queryByText(/PDF 解析|PDF 已解析/)).toBeNull();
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
