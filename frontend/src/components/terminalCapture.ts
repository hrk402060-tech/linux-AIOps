export interface Capture {
  format: 'linux-ops-text-v1';
  frames: [number, string][];
}

export const maxImport = 3 * 1024 * 1024;
export const durationLimit = 3_600_000;
const format = 'linux-ops-text-v1';
const encoder = new TextEncoder();

// Render solely as React text, never in a live terminal or as HTML.
export function safeReplayText(text: string) {
  return text.replace(/\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?/gu, '')
    .replace(/\x1b\[[0-?]*[ -/]*[@-~]/gu, '')
    .replace(/[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]/gu, '');
}

export function buildCapture() {
  const frames: Capture['frames'] = [];
  let size = 0;
  return {
    format, frames,
    add(text: string, ms: number) {
      const safe = safeReplayText(text);
      const next = size + encoder.encode(safe).length;
      if (next > 1024 * 1024 || frames.length >= 10_000 || ms > durationLimit) return false;
      if (safe) frames.push([frames.length === 0 ? 0 : ms, safe]);
      size = next;
      return true;
    },
  } as const;
}

export function readCapture(text: string): Capture {
  const invalid = new Error('文件格式无效或超过录像限制');
  if (text.length > maxImport) throw invalid;
  const data: unknown = JSON.parse(text);
  if (!data || typeof data !== 'object' || !('format' in data) || data.format !== format
      || !('frames' in data) || !Array.isArray(data.frames) || data.frames.length > 10_000) throw invalid;
  let previous = 0;
  const capture = buildCapture();
  for (const item of data.frames) {
    if (!Array.isArray(item) || item.length !== 2 || !Number.isSafeInteger(item[0])
        || item[0] < previous || typeof item[1] !== 'string' || !capture.add(item[1], item[0])) throw invalid;
    previous = item[0];
  }
  if (!capture.frames.length) throw invalid;
  return capture;
}

export function saveLocal(file: Blob, name: string) {
  const link = document.createElement('a');
  link.href = URL.createObjectURL(file);
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}
