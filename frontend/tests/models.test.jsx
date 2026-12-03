import React from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import App from '../src/App.jsx';
import { CUSTOM_MODEL } from '../src/workspace.js';
import { deferred, jsonResponse, makeWorkspace, sse, streamResponse } from './helpers.js';

afterEach(cleanup);

describe('model selection', () => {
  it('edits three connection parameters in the composer and sends different connections each turn', async () => {
    const bodies = [];
    const app = makeWorkspace({ routes: { '/_ui/v1/runs': (_, options) => {
      bodies.push(JSON.parse(options.body));
      return new Response(sse('run.started', { thread_id: 'saved' }) + sse('run.completed'));
    } } });
    render(<App workspace={app.workspace} />);
    await waitFor(() => expect(screen.getByRole('combobox', { name: '选择模型' }).value).toBe('qwen-plus'));
    fireEvent.change(screen.getByRole('combobox', { name: '选择模型' }), { target: { value: CUSTOM_MODEL } });
    fireEvent.change(screen.getByRole('textbox', { name: '模型 ID' }), { target: { value: 'qwen3.7-plus' } });
    fireEvent.change(screen.getByRole('textbox', { name: 'API 基础地址' }), { target: { value: 'https://gateway.invalid/v1' } });
    fireEvent.change(screen.getByLabelText('API Key'), { target: { value: 'sk-request-key-37' } });
    app.workspace.configure({ prompt: 'first' }); await app.workspace.send();
    await waitFor(() => expect(screen.getByRole('textbox', { name: '模型 ID' }).value).toBe('qwen3.7-plus'));
    fireEvent.change(screen.getByRole('textbox', { name: '模型 ID' }), { target: { value: '/ai/qwen3.8_27b' } });
    fireEvent.change(screen.getByRole('textbox', { name: 'API 基础地址' }), { target: { value: 'http://127.0.0.1:8616/v1' } });
    fireEvent.change(screen.getByLabelText('API Key'), { target: { value: 'EMPTY' } });
    app.workspace.configure({ prompt: 'next' }); await app.workspace.send();
    expect(bodies[0]).toMatchObject({ thread_id: null, model: 'qwen3.7-plus',
      base_url: 'https://gateway.invalid/v1', api_key: 'sk-request-key-37' });
    expect(bodies[1]).toMatchObject({ thread_id: 'saved', model: '/ai/qwen3.8_27b',
      base_url: 'http://127.0.0.1:8616/v1', api_key: 'EMPTY' });
    expect(bodies[1]).not.toHaveProperty('api_key_env');
    expect(screen.getByLabelText('API Key').type).toBe('password');
    app.workspace.configure({ selectedModel: 'qwen-plus', prompt: 'preset' }); await app.workspace.send();
    expect(bodies[2]).not.toHaveProperty('base_url');
    expect(bodies[2]).not.toHaveProperty('api_key');
    await app.workspace.logout();
    expect(app.state()).toMatchObject({ customModel: '', modelBaseUrl: '', modelApiKey: '' });
  });

  it('preserves the draft when custom model parameters are incomplete or invalid', async () => {
    const app = makeWorkspace(); await app.workspace.start();
    app.workspace.configure({ selectedModel: CUSTOM_MODEL, prompt: 'keep this draft' });
    await app.workspace.send();
    expect(app.state().modelError).toContain('请填写');
    app.workspace.configure({ customModel: 'test', modelBaseUrl: 'file:///tmp/model', modelApiKey: 'sk-test-key' });
    await app.workspace.send();
    expect(app.state().modelError).toContain('HTTP(S)');
    expect(app.state().prompt).toBe('keep this draft');
    expect(app.state().messages).toEqual([]);
    expect(app.fetchImpl.mock.calls.some(([path]) => path === '/_ui/v1/runs')).toBe(false);
  });

  it('keeps custom parameters fixed while a run is active', async () => {
    const output = streamResponse();
    const app = makeWorkspace({ routes: { '/_ui/v1/runs': () => output.response } });
    await app.workspace.start();
    app.workspace.configure({ selectedModel: CUSTOM_MODEL, customModel: 'test', modelBaseUrl: 'https://test.invalid/v1',
      modelApiKey: 'sk-test-key', prompt: 'hello' });
    const running = app.workspace.send();
    await vi.waitFor(() => expect(app.state().busy).toBe(true));
    app.workspace.configure({ customModel: 'other', modelBaseUrl: 'https://other.invalid', modelApiKey: 'sk-other-key' });
    expect(app.state()).toMatchObject({ customModel: 'test', modelBaseUrl: 'https://test.invalid/v1', modelApiKey: 'sk-test-key' });
    output.push(sse('run.completed')); output.close(); await running;
    app.workspace.dispose();
  });

  it('sends the chosen model on new and existing conversations and keeps it for a new chat', async () => {
    const bodies = [];
    const app = makeWorkspace({ routes: { '/_ui/v1/runs': (_, options) => {
      bodies.push(JSON.parse(options.body));
      return new Response(sse('run.started', { thread_id: 'saved' }) + sse('run.completed'));
    } } });
    render(<App workspace={app.workspace} />);
    const selector = await screen.findByRole('combobox', { name: '选择模型' });
    await waitFor(() => expect(selector.value).toBe('qwen-plus'));
    app.workspace.configure({ prompt: 'first' });
    await app.workspace.send();
    fireEvent.change(screen.getByRole('combobox', { name: '选择模型' }), { target: { value: 'qwen-turbo' } });
    app.workspace.configure({ prompt: 'second' });
    await app.workspace.send();
    expect(bodies[0]).toMatchObject({ model: 'qwen-plus', thread_id: null });
    expect(bodies[1]).toMatchObject({ model: 'qwen-turbo', thread_id: 'saved' });
    expect(app.state().messages.filter((message) => message.role === 'user')).toHaveLength(2);
    app.workspace.newThread();
    expect(app.state().selectedModel).toBe('qwen-turbo');
    await app.workspace.logout();
    expect(app.state().selectedModel).toBe('');
    expect(app.state().models).toEqual([]);
  });

  it('locks the model while running and ignores unknown selections', async () => {
    const output = streamResponse();
    const app = makeWorkspace({ routes: { '/_ui/v1/runs': () => output.response } });
    render(<App workspace={app.workspace} />);
    const selector = await screen.findByRole('combobox', { name: '选择模型' });
    await waitFor(() => expect(selector.value).toBe('qwen-plus'));
    app.workspace.configure({ selectedModel: 'unknown', prompt: 'hello' });
    expect(app.state().selectedModel).toBe('qwen-plus');
    const running = app.workspace.send();
    await waitFor(() => expect(selector.disabled).toBe(true));
    app.workspace.configure({ selectedModel: 'qwen-turbo' });
    expect(app.state().selectedModel).toBe('qwen-plus');
    output.push(sse('run.completed')); output.close(); await running;
    await waitFor(() => expect(screen.getByRole('combobox', { name: '选择模型' }).disabled).toBe(false));
  });

  it('offers retry and allows the server default when loading fails', async () => {
    let attempts = 0, body;
    const app = makeWorkspace({ routes: {
      '/_ui/v1/models': () => ++attempts === 1 ? jsonResponse({}, 503)
        : jsonResponse({ default_model: 'restored', models: [{ id: 'restored' }] }),
      '/_ui/v1/runs': (_, options) => { body = JSON.parse(options.body); return new Response(sse('run.completed')); },
    } });
    render(<App workspace={app.workspace} />);
    await screen.findByText(/模型列表加载失败/);
    app.workspace.configure({ prompt: 'hello' }); await app.workspace.send();
    expect(body).not.toHaveProperty('model');
    fireEvent.click(screen.getByRole('button', { name: '重新加载' }));
    await waitFor(() => expect(app.state().selectedModel).toBe('restored'));
    expect(app.state().modelsError).toBe('');
  });

  it('discards a model list arriving after logout', async () => {
    const pending = deferred();
    const app = makeWorkspace({ routes: { '/_ui/v1/models': () => pending.promise } });
    const started = app.workspace.start();
    await vi.waitFor(() => expect(app.state().modelsLoading).toBe(true));
    await app.workspace.logout();
    pending.resolve(jsonResponse({ default_model: 'late', models: [{ id: 'late' }] }));
    await started;
    expect(app.state().models).toEqual([]);
    expect(app.state().selectedModel).toBe('');
  });
});
