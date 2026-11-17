export function isPdfPreview(metadata) {
  if (metadata.preview_status !== "ready" || metadata.preview_mime_type !== "application/pdf") return false;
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
  return `/v1/artifacts/ppt-preview?url=${encodeURIComponent(metadata.preview_url)}`;
}


export function safeHttpUrl(value) {
  if (typeof value !== "string") return "";
  try {
    const url = new URL(value);
    return ["http:", "https:"].includes(url.protocol) && !url.username && !url.password ? url.href : "";
  } catch { return ""; }
}
