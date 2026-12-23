import { parseExcel } from './excel-parser.js';

self.onmessage = ({ data }) => {
  try { self.postMessage(parseExcel(data)); }
  catch { self.postMessage(null); }
};
