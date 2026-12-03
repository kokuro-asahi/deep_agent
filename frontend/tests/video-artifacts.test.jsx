import React from 'react';
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, expect, it } from 'vitest';
import { Artifact } from '../src/components/Messages.jsx';

afterEach(cleanup);

it('plays delivered MP4 files and provides a download in both live and history messages', () => {
  const block = { type: 'file', metadata: { url: 'https://cos.example/videos/result.mp4',
    file_name: 'result.mp4', mime_type: 'video/mp4', size_bytes: 1234 } };
  const { container, rerender } = render(<Artifact block={block} />);
  for (const _ of [0, 1]) {
    const player = container.querySelector('video');
    expect(player.getAttribute('src')).toBe(block.metadata.url);
    expect(player.hasAttribute('controls')).toBe(true);
    expect(player.hasAttribute('autoplay')).toBe(false);
    expect(screen.getByRole('link', { name: '下载视频' }).getAttribute('href')).toBe(block.metadata.url);
    rerender(<Artifact block={JSON.parse(JSON.stringify(block))} />);
  }
});

it('rejects unsafe video URLs', () => {
  const { container } = render(<Artifact block={{ type: 'file', metadata: {
    url: 'javascript:alert(1)', mime_type: 'video/mp4' } }} />);
  expect(container.querySelector('video')).toBeNull();
});

it('uses the authenticated inline preview for private MP4 files and keeps downloads separate', () => {
  const url = '/_ui/v1/artifacts/sandbox/download.' + 'a'.repeat(64) + '/result.mp4';
  const preview = '/_ui/v1/artifacts/sandbox/inline.' + 'b'.repeat(64) + '/result.mp4';
  const { container } = render(<Artifact block={{ type: 'file', metadata: {
    url, preview_url: preview, file_name: 'result.mp4', mime_type: 'video/mp4' } }} />);
  expect(container.querySelector('video').getAttribute('src')).toBe(preview);
  expect(screen.getByRole('link', { name: '下载视频' }).getAttribute('href')).toBe(url);
});
