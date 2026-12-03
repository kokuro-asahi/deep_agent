import React from 'react';
import { afterEach, describe, expect, it } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import App from '../src/App.jsx';
import { makeWorkspace, sse, streamResponse } from './helpers.js';

afterEach(cleanup);

describe('per-turn thinking controls', () => {
  it('sends enabled, disabled and default without retaining the preceding turn’s options', async () => {
    const bodies = [];
    const app = makeWorkspace({ routes: { '/_ui/v1/runs': (_, options) => {
      bodies.push(JSON.parse(options.body));
      return new Response(sse('run.started', { thread_id: 'saved' }) + sse('run.completed'));
    } } });
    render(<App workspace={app.workspace} />);
    await waitFor(() => expect(app.state().selectedModel).toBe('qwen-plus'));
    expect(screen.getByRole('combobox', { name: '思考模式' }).value).toBe('default');
    expect(screen.queryByRole('combobox', { name: '思考参数格式' })).toBeNull();

    async function send() { app.workspace.configure({ prompt: 'hello' }); await app.workspace.send(); }
    fireEvent.change(screen.getByRole('combobox', { name: '思考模式' }), { target: { value: 'enabled' } });
    await send();
    await waitFor(() => expect(screen.getByRole('combobox', { name: '思考模式' }).value).toBe('enabled'));
    fireEvent.change(screen.getByRole('combobox', { name: '思考模式' }), { target: { value: 'disabled' } });
    await send();
    expect(bodies[0].enable_thinking).toBe(true);
    expect(bodies[1]).toMatchObject({ thread_id: 'saved', enable_thinking: false });

    fireEvent.change(screen.getByRole('combobox', { name: '思考参数格式' }), { target: { value: 'chat_template_kwargs' } });
    await send();
    expect(bodies[2]).toMatchObject({ enable_thinking: false, thinking_parameter: 'chat_template_kwargs' });

    fireEvent.change(screen.getByRole('combobox', { name: '思考模式' }), { target: { value: 'default' } });
    await send();
    for (const field of ['enable_thinking', 'thinking_parameter'])
      expect(bodies[3]).not.toHaveProperty(field);
    expect(app.state().messages.filter((message) => message.role === 'user')).toHaveLength(4);
  });

  it('locks controls during execution and clears preferences on logout', async () => {
    const output = streamResponse();
    const app = makeWorkspace({ routes: { '/_ui/v1/runs': () => output.response } });
    render(<App workspace={app.workspace} />);
    await waitFor(() => expect(app.state().selectedModel).toBe('qwen-plus'));
    fireEvent.change(screen.getByRole('combobox', { name: '思考模式' }), { target: { value: 'enabled' } });
    app.workspace.configure({ prompt: 'hello' });
    const running = app.workspace.send();
    await waitFor(() => expect(screen.getByRole('combobox', { name: '思考模式' }).disabled).toBe(true));
    expect(screen.getByRole('group', { name: '思考设置' }).disabled).toBe(true);
    app.workspace.configure({ thinkingMode: 'disabled', thinkingFormat: 'chat_template_kwargs' });
    expect(app.state()).toMatchObject({ thinkingMode: 'enabled', thinkingFormat: 'enable_thinking' });
    output.push(sse('run.completed')); output.close(); await running;
    await app.workspace.logout();
    expect(app.state()).toMatchObject({ thinkingMode: 'default', thinkingFormat: 'enable_thinking' });
  });
});
