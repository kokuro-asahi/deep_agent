import mammoth from 'mammoth/mammoth.browser.js';
import DOMPurify from 'dompurify';

export async function renderDocx(arrayBuffer) {
  try {
    const result = await mammoth.convertToHtml({ arrayBuffer }, {
      externalFileAccess: false,
      includeEmbeddedStyleMap: false,
      convertImage: mammoth.images.imgElement(async (image) => {
        if (!/^image\/(png|jpeg|gif|webp)$/.test(image.contentType)) return {};
        return { src: `data:${image.contentType};base64,${await image.read('base64')}` };
      }),
    });
    // Restrict links to web URLs and document anchors; images are embedded only.
    return DOMPurify.sanitize(result.value, {
      ALLOWED_TAGS: ['p', 'br', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'strong', 'em', 'u', 's',
        'sup', 'sub', 'ul', 'ol', 'li', 'table', 'thead', 'tbody', 'tr', 'th', 'td', 'a', 'img',
        'blockquote', 'hr'],
      ALLOWED_ATTR: ['href', 'src', 'alt', 'id', 'colspan', 'rowspan', 'start'],
      ALLOWED_URI_REGEXP: /^(?:https?:\/\/|#[\w-]+$|data:image\/(?:png|jpeg|gif|webp);base64,)/i,
      ALLOW_DATA_ATTR: false,
    });
  } catch {
    throw new Error('DOCX 预览失败，请确认文档未损坏或加密，也可下载后查看。');
  }
}
