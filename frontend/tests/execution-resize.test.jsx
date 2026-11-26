import React from 'react';
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import ExecutionWorkspace from '../src/components/ExecutionWorkspace.jsx';
import { makeWorkspace } from './helpers.js';

const key = 'deepagent.execution-panel-width';
afterEach(() => { cleanup(); window.localStorage.clear(); });

function setup() {
  const app = makeWorkspace();
  const state = { ...app.state(), plan: { todos: [{ content: '整理资料', status: 'in_progress' }], status: 'running' } };
  return render(<ExecutionWorkspace state={state} workspace={app.workspace}><div>输入区域</div></ExecutionWorkspace>);
}

it('adjusts the sidebar with the keyboard, enforces bounds and restores the default', () => {
  const { container } = setup();
  const handle = screen.getByRole('separator', { name: '调整执行侧栏宽度' });
  expect(handle.getAttribute('aria-valuenow')).toBe('344');
  fireEvent.keyDown(handle, { key: 'ArrowLeft' });
  expect(handle.getAttribute('aria-valuenow')).toBe('360');
  expect(container.querySelector('.conversation-stage').style.getPropertyValue('--execution-panel-width')).toBe('360px');
  fireEvent.keyDown(handle, { key: 'ArrowRight', shiftKey: true });
  expect(handle.getAttribute('aria-valuenow')).toBe('312');
  fireEvent.keyDown(handle, { key: 'Home' });
  fireEvent.keyDown(handle, { key: 'ArrowRight' });
  expect(handle.getAttribute('aria-valuenow')).toBe('280');
  fireEvent.keyDown(handle, { key: 'End' });
  fireEvent.keyDown(handle, { key: 'ArrowLeft' });
  expect(handle.getAttribute('aria-valuenow')).toBe(handle.getAttribute('aria-valuemax'));
  fireEvent.doubleClick(handle);
  expect(handle.getAttribute('aria-valuenow')).toBe('344');
  expect(window.localStorage.getItem(key)).toBe('344');
});

it('keeps the separator usable while collapsed and expands without opening a task or file panel', () => {
  setup();
  fireEvent.click(screen.getByRole('button', { name: '收起执行详情' }));
  expect(screen.queryByRole('complementary', { name: '执行详情' })).toBeNull();
  const handle = screen.getByRole('separator', { name: '拖动展开执行侧栏' });
  expect(handle.getAttribute('aria-valuenow')).toBe('0');
  fireEvent.keyDown(handle, { key: 'ArrowLeft' });
  expect(screen.getByRole('complementary', { name: '执行详情' })).toBeTruthy();
  expect(screen.getByRole('separator').getAttribute('aria-valuenow')).toBe('360');
  fireEvent.click(screen.getByRole('button', { name: '收起执行详情' }));
  fireEvent.doubleClick(screen.getByRole('separator'));
  expect(screen.getByRole('separator').getAttribute('aria-valuenow')).toBe('344');
});

it('restores the saved width after reopening a conversation', () => {
  const view = setup();
  fireEvent.keyDown(screen.getByRole('separator'), { key: 'ArrowLeft', shiftKey: true });
  view.unmount();
  setup();
  expect(screen.getByRole('separator').getAttribute('aria-valuenow')).toBe('392');
});

it('handles invalid preferences and storage failures without breaking resizing', () => {
  window.localStorage.setItem(key, 'invalid');
  const { container } = setup();
  const handle = screen.getByRole('separator');
  expect(handle.getAttribute('aria-valuenow')).toBe('344');
  vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('Storage unavailable'); });
  fireEvent.keyDown(handle, { key: 'ArrowLeft' });
  expect(container.querySelector('.conversation-stage').style.getPropertyValue('--execution-panel-width')).toBe('360px');
});
