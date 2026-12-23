import React, { memo, useLayoutEffect, useRef, useState } from 'react';
import { renderMarkdown } from '../markdown.js';
import { isPdfPreview, pdfPreviewUrl, safeHttpUrl } from '../artifacts.js';
import { planSummary } from '../workspace.js';

export function TaskPlan({ plan }) {
  const ended = ['completed', 'failed', 'cancelled'].includes(plan.status);
  const labels = { pending: '待执行', in_progress: '执行中', completed: '已完成' };
  const completed = plan.todos.filter((todo) => todo.status === 'completed').length;
  return <div className="task-plan-slot"><details id="taskPlan" className="task-plan" open
    hidden={!plan.todos.length && !['running', 'cancelling', 'cancelled'].includes(plan.status)}>
    <summary><strong>{plan.todos.length ? '执行计划' : '任务进度'}</strong><span>{planSummary(plan)}</span></summary>
    {!!plan.todos.length && <div className="plan-meter" role="progressbar" aria-label="计划完成进度" aria-valuemin={0}
      aria-valuemax={plan.todos.length} aria-valuenow={completed}><span style={{ width: `${completed / plan.todos.length * 100}%` }} /></div>}
    <ol className="plan-list" aria-label="执行步骤">{plan.todos.map((todo, index) => {
      const unconfirmed = ended && todo.status !== 'completed';
      return <li key={index} className={`plan-step ${unconfirmed ? 'unconfirmed' : todo.status}`}>
        <span className="plan-step-marker" aria-hidden="true">{todo.status === 'completed' ? '✓' : index + 1}</span>
        <div className="plan-step-copy">
        <span className="plan-step-status">{unconfirmed ? ['failed', 'cancelled'].includes(plan.status) ? '未完成' : '未确认完成' : labels[todo.status]}</span>
        <span className="plan-step-content">{todo.content}</span>
        </div>
      </li>;
    })}</ol>
  </details></div>;
}

export function Artifact({ block }) {
  const [previewOpen, setPreviewOpen] = useState(false);
  const metadata = block?.metadata || block || {};
  const url = safeHttpUrl(metadata.url);
  if (!url) return null;
  if (block.type === 'image') return <figure className="image-artifact">
    <a href={url} target="_blank" rel="noopener noreferrer"><img src={safeHttpUrl(metadata.preview_url) || url}
      alt={metadata.alt || metadata.file_name || '生成图片'} loading="lazy" /></a>
    {metadata.alt && <figcaption>{metadata.alt}</figcaption>}
  </figure>;
  if (block.type !== 'file') return null;
  const isPpt = metadata.mime_type === 'application/vnd.openxmlformats-officedocument.presentationml.presentation'
    || /\.pptx$/i.test(metadata.file_name || '');
  const isVideo = metadata.mime_type === 'video/mp4';
  const extension = (metadata.file_name || '').split('.').pop();
  const parts = [metadata.source_file_id || metadata.attachment_id ? '上传附件' : isPpt ? '可编辑 PowerPoint' : isVideo ? '生成视频' : '生成文件'];
  if (Number.isInteger(metadata.slide_count) && metadata.slide_count > 0) parts.push(`${metadata.slide_count} 页`);
  if (Number.isFinite(metadata.size_bytes) && metadata.size_bytes > 0) parts.push(`${Math.ceil(metadata.size_bytes / 1024)} KB`);
  if (metadata.theme_name) parts.push(metadata.theme_name);
  const parsed = metadata.parsed_document;
  const isExcel = /\.xlsx?$/i.test(metadata.file_name || '') || ['xls', 'xlsx'].includes(parsed?.format)
    || ['application/vnd.ms-excel', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'].includes(metadata.mime_type);
  const documentLabel = isExcel ? 'Excel' : /\.docx?$/i.test(metadata.file_name || '')
    || ['doc', 'docx'].includes(parsed?.format)
    || ['application/msword', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'].includes(metadata.mime_type)
    ? 'Word' : 'PDF';
  if (parsed?.status === 'processing') parts.push(`${documentLabel} 解析中`);
  if (parsed?.status === 'ready') parts.push(parsed.failed_page_count || parsed.failed_pages?.length ? `${documentLabel} 部分页面解析失败` : `${documentLabel} 已解析`);
  if (parsed?.status === 'failed') parts.push(parsed.error || `${documentLabel} 解析失败`);
  return <div className="file-artifact">
    <span className="file-artifact-badge">{isPpt ? 'PPTX' : /^[a-z0-9]{1,6}$/i.test(extension || '') ? extension.toUpperCase() : 'FILE'}</span>
    <div><strong>{metadata.file_name || 'presentation.pptx'}</strong><small>{parts.join(' · ')}</small></div>
    <a href={url} target="_blank" rel="noopener noreferrer" download={metadata.file_name || 'download'}>{isPpt ? '下载 PPT' : isVideo ? '下载视频' : '下载文件'}</a>
    {isVideo && <video className="video-artifact-player" controls playsInline preload="metadata"
      aria-label={metadata.file_name || '生成视频'} src={safeHttpUrl(metadata.preview_url) || url} />}
    {isPdfPreview(metadata) ? <details className="file-preview" onToggle={(event) => {
      if (event.currentTarget.open) setPreviewOpen(true);
    }}><summary>{isPpt ? '预览 PPT' : '预览文件'}</summary>
      <iframe title={`${metadata.file_name || '文件'} 预览`} loading="lazy" referrerPolicy="no-referrer"
        src={previewOpen ? `${pdfPreviewUrl(metadata)}#view=FitH` : undefined} />
      <p>预览与生成文件一致，可在窗口中翻页和缩放。
        <a href={pdfPreviewUrl(metadata)} target="_blank" rel="noopener noreferrer">在新标签页打开预览</a></p>
    </details> : metadata.preview_status === 'unavailable' && <small className="file-preview-unavailable">预览暂不可用，可下载{isPpt ? ' PPT ' : '文件'}查看。</small>}
  </div>;
}

function Arguments({ values = {} }) {
  const options = Object.entries(values).filter(([key]) => key !== 'query');
  return <><p className="tool-query">搜索：{values.query || '未提供搜索词'}</p>
    {!!options.length && <p className="tool-meta">{options.map(([key, value]) => `${key}: ${Array.isArray(value) ? value.join(', ') : String(value)}`).join(' · ')}</p>}</>;
}

function SearchResults({ result, toolType }) {
  const results = Array.isArray(result?.results) ? result.results : [];
  return <>{result?.query && <Arguments values={{ query: result.query }} />}
    {!results.length ? <p>没有返回可展示的检索结果。</p> : <ol className="search-results">{results.map((item, index) => <li key={index}>
      <strong>{item.title || '未命名结果'}</strong>
      {toolType === 'bocha_search' && safeHttpUrl(item.url)
        ? <a href={safeHttpUrl(item.url)} target="_blank" rel="noopener noreferrer">{item.site_name || item.url}</a>
        : <span className="tool-meta">{[item.source_article,
          Array.isArray(item.source_pages) && item.source_pages.length ? `页码：${item.source_pages.join(', ')}` : '',
          item.file_id].filter(Boolean).join(' · ')}</span>}
      {(item.snippet || item.content) && <p>{item.snippet || item.content}</p>}
    </li>)}</ol>}
  </>;
}

export function ToolMessage({ message: { data, status } }) {
  const tool = data.tool_type;
  const interrupted = status === 'interrupted';
  const interruption = '未收到工具执行结果，完成情况未确认。'
    + (tool === 'task' ? '后台子任务可在子 Agent 面板查看。' : '');
  if (!['bocha_search', 'search_enterprise_policy'].includes(tool)) {
    const labels = { generate_image: ['正在生图', '图片已生成'], publish_sandbox_files: ['正在交付文件', '文件已交付'],
      submit_image_video: ['正在提交图生视频', '已返回视频提交结果'],
      submit_audio_video: ['正在提交音频驱动视频', '已返回视频提交结果'],
      get_video_status: ['正在等待视频生成', '已更新视频状态'], download_video: ['正在交付视频', '已返回视频交付结果'],
      task: ['子 agent 正在执行', '子任务已返回，正在整理结果'],
      read_file: ['正在读取参考资料', '已读取参考资料'] };
    const pair = labels[tool] || ['正在使用辅助工具', '辅助工具已完成'];
    const names = { generate_image: '生成图片', publish_sandbox_files: '交付文件',
      submit_image_video: '图生视频', submit_audio_video: '音频驱动视频', get_video_status: '视频生成进度', download_video: '交付视频',
      task: '子 Agent 协作', read_file: '读取文件', write_file: '写入文件', edit_file: '编辑文件',
      ls: '浏览目录', glob: '查找文件', grep: '检索内容', execute: '执行命令', list_subagent_tasks: '同步子任务' };
    return <details className={`tool-operation${status === 'failed' ? ' failed' : ''}`}>
      <summary><span className={`tool-operation-dot ${status}`} aria-hidden="true" /><strong>{names[tool] || tool || '辅助操作'}</strong>
        <span>{status === 'running' ? '执行中' : interrupted ? '结果未确认' : status === 'failed' ? '失败' : '已完成'}</span></summary>
      <div className="tool-operation-detail"><p>{interrupted ? interruption : status === 'failed' ? data.error?.message || '辅助工具调用失败' : pair[status === 'running' ? 0 : 1]}</p>
        {data.arguments && <details><summary>调用参数</summary><pre>{JSON.stringify(data.arguments, null, 2)}</pre></details>}
        {data.result != null && <details><summary>返回内容</summary><pre>{typeof data.result === 'string' ? data.result : JSON.stringify(data.result, null, 2)}</pre></details>}
      </div>
    </details>;
  }
  const labels = { running: '搜索中', completed: '搜索完成', failed: '搜索失败', interrupted: '结果未确认' };
  return <article className={`message tool tool-search${status === 'failed' ? ' error' : ''}`}>
    <div className="message-role">{tool === 'bocha_search' ? '联网搜索' : '企业制度知识库'} · {labels[status]}</div>
    <details className="tool-details"><summary>{status === 'running' ? '查看搜索内容' : interrupted ? '查看中断详情' : status === 'completed' ? '查看搜索结果' : '查看失败详情'}</summary>
      <div className="tool-result">{status === 'running' ? <Arguments values={data.arguments} /> : status === 'completed'
        ? <SearchResults result={data.result} toolType={tool} /> : <p>{interrupted ? interruption : data.error?.message || '工具调用失败'}</p>}</div>
    </details>
  </article>;
}

const Message = memo(function Message({ message }) {
  if (message.role === 'tool') return <ToolMessage message={message} />;
  if (message.role === 'error') return <article className="message error" role="alert">
    <div className="message-role">⚠ {message.error?.code === 'MODEL_PROVIDER_FAILED' ? '模型调用失败' : '任务执行失败'}</div>
    <div className="message-content">{message.text}</div>
    {message.error?.retryable === false && <p className="run-error-guidance">请先处理上述问题，再重新发送请求。</p>}
    {message.runId && message.runId !== '-' && <small className="run-error-reference">排查编号：{message.runId}</small>}
  </article>;
  return <article className={`message ${message.role}`}>
    <div className="message-role">{{ user: '你', assistant: 'Agent', error: '提示' }[message.role] || message.role}</div>
    <div className="message-content">
      {/* The existing renderer escapes all source HTML and restricts link protocols. */}
      {message.text && <div dangerouslySetInnerHTML={{ __html: renderMarkdown(message.text) }} />}
      {message.artifacts?.map((block, index) => <Artifact key={index} block={block} />)}
    </div>
  </article>;
});

export function Messages({ messages, threadId, runId, onFirstTextRendered, onInspectActivity }) {
  const container = useRef(null), follow = useRef(true);
  const hasRunText = !!runId && runId !== '-' && messages.some((message) =>
    message.runId === runId && message.role === 'assistant' && message.text.trim());
  useLayoutEffect(() => {
    if (hasRunText) onFirstTextRendered?.(runId);
  }, [hasRunText, onFirstTextRendered, runId]);
  useLayoutEffect(() => { follow.current = true; }, [threadId]);
  useLayoutEffect(() => {
    const element = container.current;
    if (follow.current) element.scrollTop = Math.max(0, element.scrollHeight - element.clientHeight);
  }, [messages]);
  return <div id="messages" className="messages" ref={container} tabIndex="0" aria-label="对话消息"
    onScroll={(event) => {
      const element = event.currentTarget;
      follow.current = element.scrollHeight - element.clientHeight - element.scrollTop <= 4;
    }} onWheel={(event) => {
      if (event.deltaY < 0 && container.current.scrollHeight > container.current.clientHeight) follow.current = false;
    }}>
    {messages.length ? messages.map((message, index) => {
      if (message.role !== 'tool' || !onInspectActivity) return <Message key={message.id} message={message} />;
      if (messages[index - 1]?.role === 'tool') return null;
      const end = messages.findIndex((item, position) => position > index && item.role !== 'tool');
      const group = messages.slice(index, end < 0 ? messages.length : end);
      const running = group.some((item) => item.status === 'running');
      const failed = group.some((item) => item.status === 'failed');
      const interrupted = group.some((item) => item.status === 'interrupted');
      return <button key={message.id} className={`message-activity-link${failed || interrupted ? ' failed' : ''}`} type="button"
        onClick={onInspectActivity}><span aria-hidden="true">{running ? '◌' : failed || interrupted ? '!' : '✓'}</span>
        {running ? '正在执行' : interrupted ? '执行记录未完整返回' : failed ? '执行记录含失败项' : '已执行'} {group.length} 项操作<span className="message-activity-action">查看记录 ↗</span></button>;
    })
      : <div className="empty">你可以让我解答问题、整理资料、撰写内容或制定计划，也可以启用相应技能来完成具体任务。</div>}
  </div>;
}
