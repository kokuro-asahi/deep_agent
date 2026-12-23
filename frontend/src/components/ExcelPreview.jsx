import React, { useState } from 'react';

export default function ExcelPreview({ workbook }) {
  const { sheets, truncated } = workbook;
  const [index, setIndex] = useState(() => Math.max(0, sheets.findIndex(item => !item.hidden)));
  const sheet = sheets[index];
  return <section className="excel-preview">
    <div className="excel-sheets" role="group" aria-label="工作表">
      {sheets.map((item, i) => <button key={i} aria-pressed={index === i} onClick={() => setIndex(i)}>
        {item.name}{item.hidden && '（隐藏）'}
      </button>)}
    </div>
    <p className="workspace-preview-notice">只读预览，公式显示已保存的结果或公式文本，不重新计算。
      {truncated && '仅列出前 30 张工作表。'}
      {sheet.clipped && '内容已截断，每表最多预览前 200 行、50 列，长文本可能省略。请下载查看完整内容。'}
    </p>
    <div className="excel-grid" key={index}>
      {sheet.rows.length ? <table aria-label={sheet.name}>
        <thead><tr><th />{sheet.columns.map(col => <th key={col} scope="col">{col}</th>)}</tr></thead>
        <tbody>{sheet.rows.map((row, r) => <tr key={r}>
          <th scope="row">{r + 1}</th>
          {row.map((cell, c) => cell !== false && <td key={c} rowSpan={cell?.rowSpan} colSpan={cell?.colSpan}
            className={cell?.numeric ? 'numeric' : undefined}>{cell?.text}</td>)}
        </tr>)}</tbody>
      </table> : <p className="workspace-files-empty">暂无可预览的单元格</p>}
    </div>
  </section>;
}
