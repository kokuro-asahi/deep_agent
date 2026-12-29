import ExcelPreview from './ExcelPreview.jsx';
import React, { useEffect, useRef, useState } from 'react';
import { renderMarkdown } from '../markdown.js';

export function workspaceFileUrl(threadId, path, download = false) {
  const params = new URLSearchParams({ path, ...(download ? { download: 'true' } : {}) });
  return `/_ui/v1/threads/${encodeURIComponent(threadId)}/files/content?${params}`;
}

export default function WorkspaceFilePreview({ state, workspace }) {
  const preview = state.filePreview, data = preview.data;
  const [source, setSource] = useState(false), [mediaError, setMediaError] = useState(false);
  const [pdfUrl, setPdfUrl] = useState('');
  useEffect(() => {
    if (!data?.pdf) return;
    const url = URL.createObjectURL(data.pdf);
    setPdfUrl(url);
    return () => URL.revokeObjectURL(url);
  }, [data?.pdf]);
  const back = useRef(null);
  useEffect(() => { back.current?.focus(); }, []);
  const markdown = /\.(md|markdown)$/i.test(preview.path);
  const contentUrl = workspaceFileUrl(state.threadId, preview.path);
  const pdfPath = preview.path.replace(/\.(pptx?|docx?|xlsx?)$/i, '.pdf');
  const pdf = pdfPath !== preview.path && state.workspaceFiles.entries.find((entry) => entry.path === pdfPath && entry.kind === 'file');
  return <section className="workspace-file-preview" aria-label="文件预览" aria-busy={preview.loading}>
    <div className="workspace-preview-toolbar"><button type="button" ref={back} onClick={workspace.closeWorkspaceFile}><span aria-hidden="true">← </span>文件列表</button>
      <a href={workspaceFileUrl(state.threadId, preview.path, true)} download={preview.name}>下载文件</a></div>
    <div className="workspace-preview-heading"><h3 title={preview.name}>{preview.name}</h3>
      {data?.kind === 'text' && markdown && <button type="button" aria-pressed={source} onClick={() => setSource(!source)}>{source ? '阅读视图' : '查看源码'}</button>}</div>
    <div className="workspace-preview-content">
      {preview.loading && <p className="workspace-files-empty" role="status">正在加载预览…</p>}
      {preview.error && <div className="workspace-files-error" role="alert">{preview.error}<button type="button" onClick={() => workspace.openWorkspaceFile(preview.path)}>重试</button></div>}
      {data?.truncated && <p className="workspace-preview-notice">文件较长，仅预览前 256 KB，下载可查看完整内容。</p>}
      {data?.kind === 'text' && (markdown && !source
        ? <article className="message-content workspace-preview-markdown" dangerouslySetInnerHTML={{ __html: renderMarkdown(data.text) }} />
        : <pre className="workspace-preview-source">{data.text || '（空文件）'}</pre>)}
      {data?.kind === 'image' && (mediaError ? <p className="workspace-files-error" role="alert">图片加载失败，可重新打开预览或下载查看。</p>
        : <img className="workspace-preview-image" src={contentUrl} alt={preview.name} onError={() => setMediaError(true)} />)}
      {data?.kind === 'video' && (mediaError ? <p className="workspace-files-error" role="alert">视频加载失败，可重新打开预览或下载查看。</p>
        : <video className="video-artifact-player" controls playsInline preload="metadata" aria-label={preview.name}
          src={contentUrl} onError={() => setMediaError(true)} />)}
      {(data?.kind === 'pdf' || (data?.kind === 'office' && pdfUrl)) && <><iframe className="workspace-preview-pdf" title={`${preview.name} 文件预览`} src={`${data.pdf ? pdfUrl : contentUrl}#view=FitH`} referrerPolicy="no-referrer" />
        <p className="workspace-preview-notice">若浏览器无法显示 PDF，可下载后查看。</p></>}
      {data?.kind === 'excel' && <ExcelPreview key={preview.path} workbook={data.workbook} />}
      {data?.kind === 'docx' && <>
        <p className="workspace-preview-notice">此预览保留正文、表格和常见图片，分页及复杂排版请下载原文件查看。</p>
        {data.html ? <article className="message-content workspace-preview-docx" aria-label="Word 文档内容"
          dangerouslySetInnerHTML={{ __html: data.html }} /> : <p className="workspace-files-empty">（空文档）</p>}
      </>}
      {data?.kind === 'unsupported' && <div className="workspace-preview-unavailable"><span aria-hidden="true">▤</span>
        <strong>此格式暂不支持直接预览</strong><p>{data.reason || '可下载原文件查看。PPT、Word、Excel 可生成 PDF 版本后预览。'}</p>
        {pdf && <button type="button" onClick={() => workspace.openWorkspaceFile(pdf.path)}>预览同名 PDF</button>}</div>}
    </div>
  </section>;
}
