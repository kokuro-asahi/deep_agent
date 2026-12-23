export async function previewExcel(buffer) {
  try {
    if (typeof Worker === 'undefined') {
      const { parseExcel } = await import('./excel-parser.js');
      return parseExcel(buffer);
    }
    const worker = new Worker(new URL('./excel-worker.js', import.meta.url), { type: 'module' });
    let timer;
    try {
      return await new Promise((resolve, reject) => {
        timer = setTimeout(reject, 20000);
        worker.onmessage = ({ data }) => data ? resolve(data) : reject();
        worker.onerror = reject;
        worker.postMessage(buffer, [buffer]);
      });
    } finally {
      clearTimeout(timer);
      worker.terminate();
    }
  } catch {
    throw new Error('Excel 预览失败，请检查文件是否过大、损坏或加密，也可下载后查看。');
  }
}
