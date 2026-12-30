/**
 * @template {{scan_task_name: string, format: string, status: string}} T
 * @param {T[]} rows
 * @param {URLSearchParams} params
 */
export function reportPage(rows, params) {
  const query = params.get('q') ?? '';
  const offset = Number(params.get('offset') ?? 0);
  const limit = Number(params.get('limit') ?? 10);
  const matches = rows.filter(row => row.scan_task_name.includes(query));
  return {
    items: matches.slice(offset, offset + limit), total: matches.length, assets: [],
    summary: {
      total: rows.length,
      pdf: rows.filter(row => row.format === 'pdf').length,
      docx: rows.filter(row => row.format === 'docx').length,
      failed: rows.filter(row => row.status === 'failed').length,
    },
  };
}
