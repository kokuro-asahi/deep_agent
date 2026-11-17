import { vi } from 'vitest';
import { createWorkspace } from '../src/workspace.js';

export const user = { user_id: 'alice-id', username: 'alice', access_level: 1, is_admin: false };
export const jsonResponse = (data = {}, status = 200) => new Response(JSON.stringify(data), { status });
export function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}
export const sse = (event, data = {}) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
export function streamResponse() {
  let stream;
  const response = new Response(new ReadableStream({ start(controller) { stream = controller; } }));
  return { response, push(text) { stream.enqueue(new TextEncoder().encode(text)); }, close() { stream.close(); } };
}
export function makeWorkspace({ currentUser = user, routes = {} } = {}) {
  const frames = new Map(); let nextFrame = 0;
  const fetchImpl = vi.fn(async (path, options = {}) => {
    for (const [prefix, handler] of Object.entries(routes)) if (path.startsWith(prefix)) return handler(path, options);
    if (path === '/v1/auth/me') return currentUser ? jsonResponse(currentUser) : jsonResponse({}, 401);
    if (path === '/v1/auth/login') return jsonResponse({ user });
    if (path === '/v1/skills') return jsonResponse({ skills: [{ id: 'ppt-generation', name: 'PPT 生成', description: '制作 PPT', enabled_by_default: false }] });
    if (path === '/v1/threads/mine') return jsonResponse({ threads: [] });
    if (path.startsWith('/v1/admin/users')) return jsonResponse({ users: [], total: 0 });
    return jsonResponse();
  });
  const workspace = createWorkspace({ fetchImpl,
    requestFrame(callback) { const id = ++nextFrame; frames.set(id, callback); return id; },
    cancelFrame(id) { frames.delete(id); },
  });
  return { workspace, fetchImpl, frames, state: workspace.getSnapshot,
    tick() { for (const callback of [...frames.values()]) callback(); } };
}
