import React, { memo, useLayoutEffect, useRef, useState } from 'react';
import { renderMarkdown } from '../markdown.js';
import { isPdfPreview, pdfPreviewUrl, safeHttpUrl } from '../artifacts.js';
import { planSummary } from '../workspace.js';

export function TaskPlan({ plan }) {
  const ended = ['completed', 'failed'].includes(plan.status);
  const labels = { pending: '待执行', in_progress: '执行中', completed: '已完成' };
  return <div className="task-plan-slot"><details id="taskPlan" className="task-plan" open
    hidden={!plan.todos.length && plan.status !== 'running'}>
    <summary><strong>{plan.todos.length ? '执行计划' : '任务进度'}</strong><span>{planSummary(plan)}</span></summary>
    <ol className="plan-list" aria-label="执行步骤">{plan.todos.map((todo, index) => {
      const unconfirmed = ended && todo.status !== 'completed';
      return <li key={index} className={`plan-step ${unconfirmed ? 'unconfirmed' : todo.status}`}>
        <span className="plan-step-status">{unconfirmed ? plan.status === 'failed' ? '未完成' : '未确认完成' : labels[todo.status]}</span>
        <span className="plan-step-content">{todo.content}</span>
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
  const parts = ['可编辑 PowerPoint'];
  if (Number.isInteger(metadata.slide_count) && metadata.slide_count > 0) parts.push(`${metadata.slide_count} 页`);
  if (Number.isFinite(metadata.size_bytes) && metadata.size_bytes > 0) parts.push(`${Math.ceil(metadata.size_bytes / 1024)} KB`);
  if (metadata.theme_name) parts.push(metadata.theme_name);
  return <div className="file-artifact">
    <span className="file-artifact-badge">PPTX</span>
    <div><strong>{metadata.file_name || 'presentation.pptx'}</strong><small>{parts.join(' · ')}</small></div>
    <a href={url} target="_blank" rel="noopener noreferrer" download={metadata.file_name || 'presentation.pptx'}>下载 PPT</a>
    {isPdfPreview(metadata) ? <details className="file-preview" onToggle={(event) => {
      if (event.currentTarget.open) setPreviewOpen(true);
    }}><summary>预览 PPT</summary>
      <iframe title={`${metadata.file_name || 'PPT'} 预览`} loading="lazy" referrerPolicy="no-referrer"
        src={previewOpen ? `${pdfPreviewUrl(metadata)}#view=FitH` : undefined} />
      <p>预览与生成文件一致，可在窗口中翻页和缩放。
        <a href={pdfPreviewUrl(metadata)} target="_blank" rel="noopener noreferrer">在新标签页打开预览</a></p>
    </details> : metadata.preview_status === 'unavailable' && <small className="file-preview-unavailable">预览暂不可用，可下载 PPT 查看。</small>}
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

function ToolMessage({ message: { data, status } }) {
  const tool = data.tool_type;
  if (!['bocha_search', 'search_enterprise_policy'].includes(tool)) {
    const labels = { generate_image: ['正在生图', '图片已生成'], generate_ppt: ['正在生成 PPT', 'PPT 已生成'],
      task: ['子 agent 正在执行', '子任务已返回，正在整理结果'],
      read_file: ['正在读取参考资料', '已读取参考资料'] };
    const pair = labels[tool] || ['正在使用辅助工具', '辅助工具已完成'];
    return <div className={`tool-activity${status === 'failed' ? ' failed' : ''}`}>· {status === 'failed'
      ? data.error?.message || '辅助工具调用失败' : pair[status === 'running' ? 0 : 1]}</div>;
  }
  const labels = { running: '搜索中', completed: '搜索完成', failed: '搜索失败' };
  return <article className={`message tool tool-search${status === 'failed' ? ' error' : ''}`}>
    <div className="message-role">{tool === 'bocha_search' ? '联网搜索' : '企业制度知识库'} · {labels[status]}</div>
    <details className="tool-details"><summary>{status === 'running' ? '查看搜索内容' : status === 'completed' ? '查看搜索结果' : '查看失败详情'}</summary>
      <div className="tool-result">{status === 'running' ? <Arguments values={data.arguments} /> : status === 'completed'
        ? <SearchResults result={data.result} toolType={tool} /> : <p>{data.error?.message || '工具调用失败'}</p>}</div>
    </details>
  </article>;
}

const Message = memo(function Message({ message }) {
  if (message.role === 'tool') return <ToolMessage message={message} />;
  return <article className={`message ${message.role}`}>
    <div className="message-role">{message.role}</div>
    <div className="message-content">
      {/* The existing renderer escapes all source HTML and restricts link protocols. */}
      {message.text && <div dangerouslySetInnerHTML={{ __html: renderMarkdown(message.text) }} />}
      {message.artifacts?.map((block, index) => <Artifact key={index} block={block} />)}
    </div>
  </article>;
});

export function Messages({ messages, threadId }) {
  const container = useRef(null), follow = useRef(true);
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
    {messages.length ? messages.map((message) => <Message key={message.id} message={message} />)
      : <div className="empty">你可以让我解答问题、整理资料、撰写内容或制定计划，也可以启用相应技能来完成具体任务。</div>}
  </div>;
}
