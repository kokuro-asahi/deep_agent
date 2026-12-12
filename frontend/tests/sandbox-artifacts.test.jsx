import React from 'react';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { Artifact } from '../src/components/Messages.jsx';

afterEach(cleanup);

describe('sandbox file delivery', () => {
  it('shows generic files with their own extension and download label', () => {
    render(<Artifact block={{ type: 'file', metadata: { url: 'https://example.com/result.csv',
      file_name: 'result.csv', mime_type: 'text/csv', size_bytes: 1024 } }} />);
    expect(screen.getByText('CSV')).toBeTruthy();
    expect(screen.getByRole('link', { name: '下载文件' }).getAttribute('href')).toBe('https://example.com/result.csv');
    expect(screen.queryByText('可编辑 PowerPoint')).toBeNull();
  });

  it('keeps editable PPT download cards after sandbox delivery', () => {
    render(<Artifact block={{ type: 'file', metadata: { url: 'https://example.com/report.pptx',
      file_name: 'report.pptx', slide_count: 3, preview_status: 'unavailable' } }} />);
    expect(screen.getByText('PPTX')).toBeTruthy();
    expect(screen.getByRole('link', { name: '下载 PPT' })).toBeTruthy();
    expect(screen.getByText(/3 页/)).toBeTruthy();
  });
});

describe('private mounted COS artifacts', () => {
  const token = 'signed_payload.' + 'a'.repeat(64);
  const url = `/_ui/v1/artifacts/sandbox/${token}/report.pptx`;
  const previewUrl = `/_ui/v1/artifacts/sandbox/${token}/preview.pdf`;

  it.each([undefined, 'disabled', 'unavailable'])('previews older PDF deliveries with status %s without changing their download', async (preview_status) => {
    const pdfUrl = `/v1/artifacts/sandbox/${token}/report.pdf`;
    const { container } = render(<Artifact block={{ type: 'file', metadata: {
      url: pdfUrl, file_name: '报告.pdf', mime_type: 'application/pdf', preview_status,
    } }} />);
    expect(screen.getByText('预览文件')).toBeTruthy();
    expect(screen.getByRole('link', { name: '下载文件' }).getAttribute('href')).toBe(`/_ui${pdfUrl}`);
    const frame = screen.getByTitle('报告.pdf 预览');
    expect(frame.hasAttribute('src')).toBe(false);
    container.querySelector('details').open = true;
    fireEvent(container.querySelector('details'), new Event('toggle'));
    await waitFor(() => expect(frame.getAttribute('src')).toBe(`/_ui${pdfUrl}?preview=true#view=FitH`));
    expect(screen.queryByText(/预览暂不可用/)).toBeNull();
  });

  it('uses the signed inline PDF preview for newly delivered reports', async () => {
    const { container } = render(<Artifact block={{ type: 'file', metadata: {
      url: `/_ui/v1/artifacts/sandbox/${token}/report.pdf`, file_name: 'report.pdf',
      preview_status: 'ready', preview_url: previewUrl, preview_mime_type: 'application/pdf',
    } }} />);
    expect(screen.getByText('预览文件')).toBeTruthy();
    container.querySelector('details').open = true;
    fireEvent(container.querySelector('details'), new Event('toggle'));
    await waitFor(() => expect(screen.getByTitle('report.pdf 预览').getAttribute('src')).toBe(`${previewUrl}#view=FitH`));
  });

  it.each([`https://elsewhere.example/report.pdf`, `/_ui/v1/artifacts/sandbox/${token}/report.pdf?redirect=evil`])(
    'does not embed an untrusted PDF download: %s', (url) => {
      const { container } = render(<Artifact block={{ type: 'file', metadata: { url, file_name: 'report.pdf' } }} />);
      expect(container.querySelector('iframe')).toBeNull();
    });

  it('uses workspace login routes for public API links returned in messages', async () => {
    const { safeHttpUrl, pdfPreviewUrl } = await import('../src/artifacts.js');
    const source = `/v1/artifacts/sandbox/${token}/report.pptx`;
    const preview = `/v1/artifacts/sandbox/${token}/preview.pdf`;
    expect(safeHttpUrl(source)).toBe(`/_ui${source}`);
    expect(pdfPreviewUrl({ url: source, preview_url: preview, preview_status: 'ready',
      preview_mime_type: 'application/pdf' })).toBe(`/_ui${preview}`);
    const attachment = '/v1/threads/thread_1/files/content?user_id=external&path=%2Fworkspace%2Freport.txt&download=true';
    expect(safeHttpUrl(attachment)).toBe(`/_ui${attachment}`);
  });

  it('renders same-origin downloads and uses the authenticated preview endpoint directly', async () => {
    const { fireEvent, waitFor } = await import('@testing-library/react');
    const { container } = render(<Artifact block={{ type: 'file', metadata: {
      url, file_name: 'report.pptx', preview_status: 'ready',
      preview_url: previewUrl, preview_mime_type: 'application/pdf',
    } }} />);
    expect(screen.getByRole('link', { name: '下载 PPT' }).getAttribute('href')).toBe(url);
    const frame = screen.getByTitle('report.pptx 预览');
    expect(frame.hasAttribute('src')).toBe(false);
    const details = container.querySelector('details');
    details.open = true;
    fireEvent(details, new Event('toggle'));
    await waitFor(() => expect(frame.getAttribute('src')).toBe(`${previewUrl}#view=FitH`));
  });

  it.each(['//evil.example/report.csv', '/_ui/v1/artifacts/sandbox/bad/report.csv',
    `/_ui/v1/artifacts/sandbox/${token}/report.csv?redirect=evil`, '/other/report.csv'])
  ('rejects unrecognized relative download links: %s', (url) => {
    const { container } = render(<Artifact block={{ type: 'file', metadata: { url } }} />);
    expect(container.children).toHaveLength(0);
  });
});
