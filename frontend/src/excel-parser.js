import { read, utils } from 'xlsx';

const MAX_ROWS = 200, MAX_COLS = 50, MAX_SHEETS = 30;

export function parseExcel(buffer) {
  const book = read(buffer, { type: 'array', sheetRows: MAX_ROWS, cellHTML: false, sheets: Array.from({ length: MAX_SHEETS }, (_, i) => i) });
  if (!book.SheetNames.length) throw new Error('Empty workbook');
  let remaining = 2_000_000;
  const sheets = book.SheetNames.slice(0, MAX_SHEETS).map((name, index) => {
    const sheet = book.Sheets[name];
    const hidden = !!book.Workbook?.Sheets?.[index]?.Hidden;
    if (!sheet) throw new Error('Missing worksheet');
    const ref = sheet['!fullref'] || sheet['!ref'];
    const end = ref ? utils.decode_range(ref).e : { r: -1, c: -1 };
    const height = Math.min(MAX_ROWS, end.r + 1), width = Math.min(MAX_COLS, end.c + 1);
    let clipped = end.r >= MAX_ROWS || end.c >= MAX_COLS;
    const columns = Array.from({ length: width }, (_, c) => utils.encode_col(c));
    const rows = Array.from({ length: height }, (_, r) => columns.map(col => {
      const cell = sheet[col + (r + 1)];
      if (!cell) return null;
      const text = cell.v == null && cell.f ? '=' + cell.f : utils.format_cell(cell);
      const size = Math.min(1000, remaining);
      remaining -= Math.min(text.length, size);
      if (text.length > size) clipped = true;
      return { text: text.length > size ? text.slice(0, size) + '…' : text, numeric: cell.t === 'n' };
    }));
    let budget = MAX_ROWS * MAX_COLS;
    for (const { s, e } of sheet['!merges'] || []) {
      if (s.r < 0 || s.c < 0 || s.r >= height || s.c >= width) continue;
      const rowSpan = Math.min(height, e.r + 1) - s.r, colSpan = Math.min(width, e.c + 1) - s.c;
      if (rowSpan < 1 || colSpan < 1) continue;
      budget -= rowSpan * colSpan;
      if (budget < 0) { clipped = true; break; }
      const anchor = rows[s.r][s.c];
      for (let r = s.r; r < s.r + rowSpan; r++)
        rows[r].fill(false, s.c, s.c + colSpan);
      rows[s.r][s.c] = { ...anchor, rowSpan, colSpan };
    }
    return { name, hidden, columns, rows, clipped };
  });
  return { sheets, truncated: book.SheetNames.length > MAX_SHEETS };
}
