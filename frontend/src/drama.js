export const DRAMA_SKILL = 'short-drama-production';
const ROOT = '/workspace/short-drama';
const PREFIX = '【短剧】';

export function isDramaThread(thread) {
  return thread.active_skill_ids?.includes(DRAMA_SKILL)
    || (thread.agent_role === 'director' && thread.title?.startsWith(PREFIX));
}

export function projectTitle(title) {
  return title?.replace(/^【短剧】/, '').split('\n')[0].trim() || '未命名短剧';
}

export const SCOPES = {
  文字分镜: '仅拆镜并保存文字分镜，不生成图片、音频或视频。',
  分镜图: '制作并审核分镜参考图，完成后停止，不提交视频。',
  整集视频: '制作并审核分镜图，通过后逐镜生成视频，核查并剪辑交付整集。',
};

export function dramaPrompt(brief, { title, aspect, style, duration, scope, sound }) {
  const name = title.trim() || brief.trim().split('\n')[0].slice(0, 22) || '新短剧';
  return [
    PREFIX + name,
    '请使用短剧制作技能，依据下方创意或所附剧本制作一集短剧。已有剧本保留原剧情，仅有创意时先补全剧本。',
    '画幅 ' + aspect + '，风格 ' + style + '，目标时长 ' + duration + '，声音方案 ' + sound + '。',
    '本轮范围：' + SCOPES[scope],
    '拆镜后先在 /workspace/short-drama/ 下的项目目录保存 production.json，按技能约定随进度更新 shots 数组。',
    brief.trim(),
  ].filter(Boolean).join('\n');
}

const labels = {
  planned: ['待制作'], generating_image: ['生图中', 'live'], reviewing: ['审核中', 'live'],
  rejected: ['审核未通过', 'warn'], approved: ['参考图已通过', 'ok'], blocked: ['受阻', 'warn'],
  queued: ['排队中', 'live'], processing: ['视频生成中', 'live'], failed: ['生成失败', 'warn'],
  unknown: ['状态待确认', 'warn'], completed: ['生成完成 · 待下载'], downloaded: ['片段可用', 'ok'],
};
const string = (...values) => values.find((v) => typeof v === 'string' && v.trim())?.trim() || '';
function media(value, folder, video = false) {
  const raw = string(value, value?.path);
  if (!raw || raw.includes('\\') || raw.split('/').includes('..') || /[:?#\x00-\x1F]/.test(raw)) return '';
  const path = raw.startsWith('/') ? raw : folder + '/' + raw;
  const suffix = video ? /\.mp4$/i : /\.(png|jpe?g|webp|gif)$/i;
  return path.startsWith('/workspace/') && suffix.test(path) ? path : '';
}

export function parseProduction(data, folder) {
  if (!Array.isArray(data?.shots)) throw new Error('制作记录缺少 shots 数组，请在对话中让导演助手更新记录。');
  const ids = new Set();
  const shots = data.shots.map((s, index) => {
    const id = string(s?.id, s?.shot_id);
    if (!id || ids.has(id)) throw new Error('第 ' + (index + 1) + ' 镜编号缺失或重复，请修正制作记录。');
    ids.add(id);
    const candidates = s.candidate_images ?? s.candidates;
    const approved = media(s.approved_image || s.approved_frame, folder);
    const images = [...new Set([approved, ...(Array.isArray(candidates) ? candidates.map(item => media(item, folder)) : [])].filter(Boolean))];
    const video = media(s.video_path || s.video?.path, folder, true);
    const status = string(s.status, s.video?.status) || (video ? 'downloaded' : 'planned');
    const [label, tone = ''] = status === 'downloaded' && !video ? ['缺少视频路径', 'warn']
      : status === 'completed' && video ? labels.downloaded
      : Object.hasOwn(labels, status) ? labels[status] : ['状态待确认', 'warn'];
    const seconds = Number(s.duration_seconds ?? s.duration);
    return {
      id, label, tone, status, images, video, reference: media(s.reference_image, folder),
      title: string(s.title, s.name) || '镜头 ' + (index + 1), scene: string(s.scene, s.scene_id),
      duration: Number.isFinite(seconds) && seconds > 0 ? seconds : null,
      camera: string(s.camera, s.shot_type), description: string(s.description, s.action, s.visual),
      dialogue: string(s.dialogue), note: string(s.review_note, s.review?.summary, s.blocked_reason, s.error?.message, s.error),
    };
  });
  return { title: string(data.title, data.project_name), aspect: string(data.aspect_ratio),
    finalVideo: media(data.final_video_path, folder, true), shots };
}

// Read only through the signed-in thread's workspace API. Never follow URLs from a model-written file.
export async function readProduction(json, threadId, selected, signal) {
  const base = '/_ui/v1/threads/' + encodeURIComponent(threadId) + '/files';
  const folders = [];
  const params = new URLSearchParams({ path: ROOT });
  do {
    const list = await json(base + '?' + params, { signal });
    if (list.enabled === false) throw new Error('工作区文件未启用，请在导演对话中查看结果。');
    for (const entry of list.entries || []) {
      if (entry.kind === 'directory') folders.push(entry.path);
      if (entry.path === ROOT + '/production.json') folders.push(ROOT);
    }
    if (!list.next_cursor) break;
    params.set('cursor', list.next_cursor);
  } while (!signal.aborted);
  const folder = selected || folders[0];
  if (!folder) return { folders };
  try {
    const preview = await json(base + '/preview?' + new URLSearchParams({ path: folder + '/production.json' }), { signal });
    if (preview.truncated) throw new Error('制作记录超过 256 KB，请将详细审核报告另存后精简记录。');
    const project = parseProduction(JSON.parse(preview.text), folder);
    return { folders, folder, project };
  } catch (error) {
    if (error.name === 'AbortError') throw error;
    return { folders, folder, error: error.status === 404 ? '' : error instanceof SyntaxError
      ? '制作记录暂时无法解析，请刷新或在工作区检查 production.json。' : error.message };
  }
}
