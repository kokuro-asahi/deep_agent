export function isSandboxArtifactUrl(value) {
  return typeof value === "string"
    && /^\/v1\/artifacts\/sandbox\/[A-Za-z0-9_-]+\.[0-9a-f]{64}\/[^/?#\\\s]+$/.test(value);
}

export function isPdfPreview(metadata) {
  if (metadata.preview_status !== "ready" || metadata.preview_mime_type !== "application/pdf") return false;
  if (isSandboxArtifactUrl(metadata.preview_url) && isSandboxArtifactUrl(metadata.url))
    return metadata.preview_url.toLowerCase().endsWith(".pdf");
  try {
    const preview = new URL(metadata.preview_url);
    const source = new URL(metadata.url);
    return ["https:", "http:"].includes(preview.protocol) && preview.origin === source.origin
      && !preview.username && !preview.password && preview.pathname.toLowerCase().endsWith(".pdf");
  } catch {
    return false;
  }
}

export function pdfPreviewUrl(metadata) {
  if (isSandboxArtifactUrl(metadata.preview_url)) return metadata.preview_url;
  return `/v1/artifacts/ppt-preview?url=${encodeURIComponent(metadata.preview_url)}`;
}


export function safeHttpUrl(value) {
  if (typeof value !== "string") return "";
  if (isSandboxArtifactUrl(value)) return value;
  if (/^\/v1\/threads\/[A-Za-z0-9_-]+\/files\/content\?/.test(value)) {
    try {
      const url = new URL(value, 'https://workspace.invalid');
      const path = url.searchParams.get('path');
      if (!url.hash && path?.startsWith('/workspace/') && !path.split('/').includes('..')
          && !/[\\\x00-\x1f]/.test(path) && url.searchParams.getAll('path').length === 1
          && url.searchParams.getAll('download').length <= 1
          && [...url.searchParams.keys()].every((key) => ['path', 'download'].includes(key))
          && (!url.searchParams.has('download') || ['true', 'false'].includes(url.searchParams.get('download')))) return value;
    } catch { return ""; }
    return "";
  }
  try {
    const url = new URL(value);
    return ["http:", "https:"].includes(url.protocol) && !url.username && !url.password ? url.href : "";
  } catch { return ""; }
}
