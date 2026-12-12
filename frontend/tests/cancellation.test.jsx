import React from 'react';
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import App from '../src/App.jsx';
import { deferred, jsonResponse, makeWorkspace, sse, streamResponse } from './helpers.js';

afterEach(cleanup);
const accepted = () => jsonResponse({ run_id: 'r1', thread_id: 'chat', status: 'running' }, 202);

it('stops the whole round, preserves partial output and waits for cleanup before enabling send', async () => {
  const output = streamResponse(), stop = deferred();
  const app = makeWorkspace({ routes: {
    '/_ui/v1/runs/r1/cancel': () => stop.promise,
    '/_ui/v1/runs/r1/events': () => output.response,
    '/_ui/v1/runs': accepted,
  } });
  render(<App workspace={app.workspace} />);
  await waitFor(() => expect(app.state().user).toBeTruthy());
  app.workspace.configure({ prompt: '生成 PPT' });
  const running = app.workspace.send();
  await waitFor(() => expect(screen.getByRole('button', { name: '停止本轮任务' }).disabled).toBe(false));
  output.push(sse('message.delta', { text: '已经写好的内容' })
    + sse('tool.call.started', { tool_call_id: 't1', tool_type: 'task' }));
  await waitFor(() => expect(app.state().messages.some((message) => message.role === 'tool')).toBe(true));
  fireEvent.click(screen.getByRole('button', { name: '停止本轮任务' }));
  await waitFor(() => expect(screen.getByRole('button', { name: '正在停止' }).disabled).toBe(true));
  await app.workspace.cancelRun();
  expect(app.fetchImpl.mock.calls.filter(([path]) => path.endsWith('/cancel'))).toHaveLength(1);
  expect(app.state()).toMatchObject({ busy: true, status: 'cancelling' });
  expect(screen.queryByRole('button', { name: '发送消息' })).toBeNull();
  stop.resolve(jsonResponse({ status: 'cancelling' }));
  output.push(sse('run.cancelled', { run_id: 'r1', thread_id: 'chat' })); output.close();
  await running;
  await waitFor(() => expect(screen.getByRole('button', { name: '发送消息' }).disabled).toBe(false));
  expect(app.state()).toMatchObject({ busy: false, status: 'cancelled', cancelError: '' });
  expect(app.state().messages.some((message) => message.text === '已经写好的内容')).toBe(true);
  expect(app.state().messages.find((message) => message.toolKey === 't1').status).toBe('interrupted');
  expect(app.state().messages.some((message) => message.role === 'error')).toBe(false);
});

it('does not let a late cancellation acknowledgement overwrite a terminal event', async () => {
  const output = streamResponse(), stop = deferred();
  const app = makeWorkspace({ routes: {
    '/_ui/v1/runs/r1/cancel': () => stop.promise,
    '/_ui/v1/runs/r1/events': () => output.response,
    '/_ui/v1/runs': accepted,
  } });
  await app.workspace.start(); app.workspace.configure({ prompt: '问题' });
  const running = app.workspace.send();
  await vi.waitFor(() => expect(app.state().runId).toBe('r1'));
  const stopping = app.workspace.cancelRun();
  output.push(sse('run.cancelled', { run_id: 'r1' })); output.close(); await running;
  stop.resolve(jsonResponse({ status: 'cancelling' })); await stopping;
  expect(app.state()).toMatchObject({ busy: false, status: 'cancelled' });
});

it('leaves execution active and allows a retry if the stop request fails', async () => {
  const output = streamResponse(); let attempts = 0;
  const app = makeWorkspace({ routes: {
    '/_ui/v1/runs/r1/cancel': () => ++attempts === 1
      ? jsonResponse({ error: { message: '暂时不可用' } }, 503) : jsonResponse({ status: 'cancelling' }),
    '/_ui/v1/runs/r1/events': () => output.response,
    '/_ui/v1/runs': accepted,
  } });
  await app.workspace.start(); app.workspace.configure({ prompt: '问题' });
  const running = app.workspace.send();
  await vi.waitFor(() => expect(app.state().runId).toBe('r1'));
  await app.workspace.cancelRun();
  expect(app.state()).toMatchObject({ status: 'running', busy: true, cancelBusy: false });
  expect(app.state().cancelError).toContain('暂时不可用');
  await app.workspace.cancelRun();
  output.push(sse('run.cancelled', { run_id: 'r1' })); output.close(); await running;
  expect(attempts).toBe(2);
  expect(app.state()).toMatchObject({ status: 'cancelled', busy: false, cancelError: '' });
});

it('restores a stopping conversation and ignores replayed running events', async () => {
  const output = streamResponse();
  const app = makeWorkspace({ routes: {
    '/_ui/v1/threads/chat/messages': () => jsonResponse({ active_run_id: 'r1', run_status: 'cancelling',
      messages: [{ run_id: 'r1', user: { content: [{ type: 'text', text: '问题' }] } }] }),
    '/_ui/v1/runs/r1/events': () => output.response,
  } });
  await app.workspace.start();
  const opening = app.workspace.openThread({ thread_id: 'chat' });
  await vi.waitFor(() => expect(app.state().status).toBe('cancelling'));
  output.push(sse('run.started', { run_id: 'r1' }) + sse('plan.updated', { todos: [] }));
  await vi.waitFor(() => expect(app.fetchImpl.mock.calls.some(([path]) => path.includes('/events'))).toBe(true));
  expect(app.state()).toMatchObject({ busy: true, status: 'cancelling' });
  output.push(sse('run.cancelled', { run_id: 'r1' })); output.close(); await opening;
  expect(app.state()).toMatchObject({ busy: false, status: 'cancelled' });
});

it('restores cancelled snapshots with saved content without presenting a failure', async () => {
  const app = makeWorkspace({ routes: {
    '/_ui/v1/runs/r1/events': () => new Response(sse('run.snapshot', { run_id: 'r1', status: 'cancelled' })),
    '/_ui/v1/runs': accepted,
    '/_ui/v1/threads/chat/messages': () => jsonResponse({ run_status: 'cancelled', messages: [{ run_id: 'r1',
      user: { content: [{ type: 'text', text: '问题' }] },
      assistant: { content: [{ type: 'text', text: '保留的内容' }] } }] }),
  } });
  await app.workspace.start(); app.workspace.configure({ prompt: '问题' }); await app.workspace.send();
  expect(app.state()).toMatchObject({ status: 'cancelled', busy: false });
  expect(app.state().messages.map((message) => message.text)).toEqual(['问题', '保留的内容']);
});
