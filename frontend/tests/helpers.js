import { vi } from 'vitest';
import { createWorkspace } from '../src/workspace.js';

export const user = { user_id: 'alice-id', username: 'alice', access_level: 1, is_admin: false };
export const jsonResponse = (data = {}, status = 200) => new Response(JSON.stringify(data), {
  status, headers: { 'Content-Type': 'application/json' },
});
export function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}
export const sse = (event, data = {}) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
export function streamResponse() {
  let stream;
  const response = new Response(new ReadableStream({ start(controller) { stream = controller; } }));
  return { response, push(text) { stream.enqueue(new TextEncoder().encode(text)); }, close() { stream.close(); },
    fail(error) { stream.error(error); } };
}
export function makeWorkspace({ currentUser = user, routes = {} } = {}) {
  const frames = new Map(); let nextFrame = 0;
  const eventResponses = new Map(); let nextRun = 0;
  const fetchImpl = vi.fn(async (path, options = {}) => {
    if (eventResponses.has(path.split('?')[0])) return eventResponses.get(path.split('?')[0]);
    for (const [prefix, handler] of Object.entries(routes)) if (path.startsWith(prefix)) {
      if (prefix === '/_ui/v1/runs' && path.endsWith('/timing')) continue;
      const response = await handler(path, options);
      // Rendering fixtures may describe an entire conversation as an SSE
      // response. Expose it through the separate submission/subscription calls.
      if (path === '/_ui/v1/runs' && response.status === 200 && response.headers
        && !response.headers.get('content-type')?.includes('application/json')) {
        const runId = `run-test-${++nextRun}`;
        eventResponses.set(`/_ui/v1/runs/${runId}/events`, response);
        return jsonResponse({ run_id: runId, thread_id: JSON.parse(options.body).thread_id || 'saved', status: 'running' }, 202);
      }
      return response;
    }
    if (/^\/_ui\/v1\/runs\/[^/]+\/timing$/.test(path)) return new Response(null, { status: 204 });
    if (path === '/_ui/v1/auth/me') return currentUser ? jsonResponse(currentUser) : jsonResponse({}, 401);
    if (path === '/_ui/v1/auth/login') return jsonResponse({ user });
    if (path === '/_ui/v1/models') return jsonResponse({ default_model: 'qwen-plus',
      models: [{ id: 'qwen-plus', name: 'qwen-plus' }, { id: 'qwen-turbo', name: 'qwen-turbo' }] });
    if (path === '/_ui/v1/skills') return jsonResponse({ skills: [{ id: 'ppt-generation', name: 'PPT 生成', description: '制作 PPT', enabled_by_default: false }] });
    if (path === '/_ui/v1/threads/mine') return jsonResponse({ threads: [] });
    if (path.startsWith('/_ui/v1/admin/users')) return jsonResponse({ users: [], total: 0 });
    return jsonResponse();
  });
  const workspace = createWorkspace({ fetchImpl,
    requestFrame(callback) { const id = ++nextFrame; frames.set(id, callback); return id; },
    cancelFrame(id) { frames.delete(id); }, reconnectDelay: 0,
  });
  return { workspace, fetchImpl, frames, state: workspace.getSnapshot,
    tick() { for (const callback of [...frames.values()]) callback(); } };
}
