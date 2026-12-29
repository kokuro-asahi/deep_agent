export function isSandboxArtifactUrl(value) {
  return typeof value === "string"
    && /^(?:\/_ui)?\/v1\/artifacts\/sandbox\/[A-Za-z0-9_-]+\.[0-9a-f]{64}\/[^/?#\\\s]+$/.test(value);
}

const workspaceUrl = (value) => value.startsWith('/v1/') ? `/_ui${value}` : value;

export function isPdfPreview(metadata) {
  return !!pdfPreviewUrl(metadata);
}

export function pdfPreviewUrl(metadata) {
  if (metadata.preview_status === "ready" && metadata.preview_mime_type === "application/pdf"
      && isSandboxArtifactUrl(metadata.url) && isSandboxArtifactUrl(metadata.preview_url)
      && metadata.preview_url.toLowerCase().endsWith(".pdf")) return workspaceUrl(metadata.preview_url);
  // Older PDF deliveries only contain a download URL. Request an inline response
  // through the same signed descriptor instead of embedding an attachment download.
  if (isSandboxArtifactUrl(metadata.url) && metadata.url.toLowerCase().endsWith(".pdf")
      && !(metadata.size_bytes > 50 * 1024 * 1024)) return `${workspaceUrl(metadata.url)}?preview=true`;
  return "";
}


export function safeHttpUrl(value) {
  if (typeof value !== "string") return "";
  if (isSandboxArtifactUrl(value)) return workspaceUrl(value);
  if (value.includes("/v1/artifacts/sandbox/")) return "";
  if (/^(?:\/_ui)?\/v1\/threads\/[A-Za-z0-9_-]+\/files\/content\?/.test(value)) {
    try {
      const url = new URL(value, 'https://workspace.invalid');
      const path = url.searchParams.get('path');
      if (!url.hash && path?.startsWith('/workspace/') && !path.split('/').includes('..')
          && !/[\\\x00-\x1f]/.test(path) && url.searchParams.getAll('path').length === 1
          && url.searchParams.getAll('download').length <= 1
          && url.searchParams.getAll('user_id').length <= 1
          && [...url.searchParams.keys()].every((key) => ['path', 'download', 'user_id'].includes(key))
          && (!url.searchParams.has('download') || ['true', 'false'].includes(url.searchParams.get('download')))) return workspaceUrl(value);
    } catch { return ""; }
    return "";
  }
  try {
    const url = new URL(value);
    return ["http:", "https:"].includes(url.protocol) && !url.username && !url.password ? url.href : "";
  } catch { return ""; }
}
