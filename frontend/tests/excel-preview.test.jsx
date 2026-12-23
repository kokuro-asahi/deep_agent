import React from 'react';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it } from 'vitest';
import { utils, write } from 'xlsx';
import WorkspaceFilePreview from '../src/components/WorkspaceFilePreview.jsx';
import { jsonResponse, makeWorkspace } from './helpers.js';
import { parseExcel } from '../src/excel-parser.js';

afterEach(cleanup);

function sample(bookType) {
  const book = utils.book_new();
  const first = utils.aoa_to_sheet([['销售日报'], [0, 0.25]]);
  first.B2.z = '0%';
  first['!merges'] = [utils.decode_range('A1:B1')];
  utils.book_append_sheet(book, first, '销售');
  utils.book_append_sheet(book, utils.aoa_to_sheet([['<b>安全文本</b>']]), '备注');
  return write(book, { type: 'array', bookType });
}

it.each(['xlsx', 'xls'])('opens %s via private workspace content and switches sheets', async kind => {
  const app = makeWorkspace({ routes: {
    '/_ui/v1/threads/thread_a/files/preview': () => jsonResponse({ kind: 'excel' }),
    '/_ui/v1/threads/thread_a/files/content': () => new Response(sample(kind)),
  } });
  await app.workspace.start();
  await app.workspace.openThread({ thread_id: 'thread_a' });
  app.workspace.setWorkspaceFilesOpen(true);
  await app.workspace.openWorkspaceFile('/workspace/报表.' + kind);
  render(<WorkspaceFilePreview state={app.state()} workspace={app.workspace} />);
  expect(screen.getByText('销售日报').colSpan).toBe(2);
  expect(screen.getByText('25%')).toBeTruthy();
  expect(screen.getByText('0')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: '备注' }));
  expect(screen.getByText('<b>安全文本</b>').tagName).toBe('TD');
  expect(screen.getByRole('link', { name: '下载文件' }).href).toContain('download=true');
});

it('bounds large worksheets and flags omitted data', () => {
  const book = utils.book_new();
  utils.book_append_sheet(book, utils.aoa_to_sheet(Array.from({ length: 201 }, () => [1])), '表');
  const [sheet] = parseExcel(write(book, { type: 'array', bookType: 'xlsx' })).sheets;
  expect(sheet.rows.length).toBe(200);
  expect(sheet.clipped).toBe(true);
});

it.each(['html', 'xlml', 'biff2'])('reads a legacy %s export with an xls suffix', format => {
  const book = utils.book_new();
  utils.book_append_sheet(book, utils.aoa_to_sheet([['Amount', 42]]), 'Data');
  const { sheets } = parseExcel(write(book, { type: 'array', bookType: format }));
  expect(sheets[0].rows[0].map(cell => cell.text)).toEqual(['Amount', '42']);
});
