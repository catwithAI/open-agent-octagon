import type { ArtifactFile, ArtifactTreeNode } from '../api/types';

const IMAGE_EXTENSIONS = new Set([
  'png',
  'jpg',
  'jpeg',
  'gif',
  'webp',
  'bmp',
  'ico',
  'svg',
]);

const MARKDOWN_EXTENSIONS = new Set(['md', 'markdown']);
const CSV_EXTENSIONS = new Set(['csv', 'tsv']);
const JSON_EXTENSIONS = new Set(['json', 'jsonl']);

const CODE_EXTENSIONS = new Set([
  'py',
  'js',
  'mjs',
  'cjs',
  'jsx',
  'ts',
  'tsx',
  'go',
  'rs',
  'rb',
  'java',
  'kt',
  'c',
  'h',
  'cpp',
  'hpp',
  'cs',
  'php',
  'sh',
  'bash',
  'zsh',
  'sql',
  'yaml',
  'yml',
  'toml',
  'xml',
  'css',
  'scss',
  'less',
  'ini',
  'cfg',
  'conf',
  'env',
  'diff',
  'patch',
  'log',
]);

export type ArtifactKind =
  | 'pptx'
  | 'docx'
  | 'xlsx'
  | 'pdf'
  | 'image'
  | 'html'
  | 'markdown'
  | 'csv'
  | 'json'
  | 'code'
  | 'text'
  | 'binary';

export function artifactExtension(file: ArtifactFile | null | undefined): string {
  const name = file?.path.split('/').pop() ?? '';
  if (!name.includes('.')) return '';
  return name.split('.').pop()?.toLowerCase() ?? '';
}

export function artifactKind(file: ArtifactFile | null | undefined): ArtifactKind {
  if (!file) return 'binary';
  const extension = artifactExtension(file);
  if (extension === 'pptx' || extension === 'ppt') return 'pptx';
  if (extension === 'docx' || extension === 'doc') return 'docx';
  if (extension === 'xlsx' || extension === 'xls') return 'xlsx';
  if (extension === 'pdf') return 'pdf';
  if (IMAGE_EXTENSIONS.has(extension)) return 'image';
  if (extension === 'html' || extension === 'htm') return 'html';
  if (MARKDOWN_EXTENSIONS.has(extension)) return 'markdown';
  if (CSV_EXTENSIONS.has(extension)) return 'csv';
  if (JSON_EXTENSIONS.has(extension)) return 'json';
  if (CODE_EXTENSIONS.has(extension)) return 'code';
  if (extension === 'txt') return 'text';
  if (file.type === 'text') return 'text';
  if (file.type === 'html') return 'html';
  if (file.type === 'image') return 'image';
  if (extension === '' && /^(Dockerfile|Makefile|README|LICENSE)$/.test(file.path)) {
    return 'text';
  }
  return 'binary';
}

export function isOfficeArtifact(file: ArtifactFile | null | undefined): boolean {
  return artifactKind(file) === 'pptx' ||
    artifactKind(file) === 'docx' ||
    artifactKind(file) === 'xlsx' ||
    artifactKind(file) === 'pdf';
}

export function isTextArtifact(file: ArtifactFile | null | undefined): boolean {
  const kind = artifactKind(file);
  return (
    kind === 'markdown' ||
    kind === 'csv' ||
    kind === 'json' ||
    kind === 'code' ||
    kind === 'text' ||
    kind === 'html'
  );
}

export function artifactIcon(kind: ArtifactKind): { className: string; label: string } {
  switch (kind) {
    case 'pptx':
      return { className: 'rd-fi-pptx', label: 'PPTX' };
    case 'docx':
      return { className: 'rd-fi-docx', label: 'DOCX' };
    case 'xlsx':
      return { className: 'rd-fi-xlsx', label: 'XLSX' };
    case 'pdf':
      return { className: 'rd-fi-pdf', label: 'PDF' };
    case 'image':
      return { className: 'rd-fi-img', label: 'IMG' };
    case 'html':
      return { className: 'rd-fi-html', label: 'HTML' };
    case 'markdown':
      return { className: 'rd-fi-md', label: 'MD' };
    case 'csv':
      return { className: 'rd-fi-csv', label: 'CSV' };
    case 'json':
      return { className: 'rd-fi-json', label: 'JSON' };
    case 'code':
      return { className: 'rd-fi-code', label: 'CODE' };
    case 'text':
      return { className: 'rd-fi-txt', label: 'TXT' };
    default:
      return { className: 'rd-fi-bin', label: 'FILE' };
  }
}

export interface ArtifactGroup {
  key: string;
  title: string;
  node: ArtifactTreeNode | null;
  files: ArtifactFile[];
  fileCount: number;
  totalSize: number;
  missing?: boolean;
}

const GROUP_ORDER = new Map([
  ['outputs', 0],
  ['out', 0],
  ['deliverables', 0],
  ['work', 1],
  ['workspace', 1],
  ['inputs', 2],
  ['input', 2],
]);

function groupTitle(name: string): string {
  const normalized = name.toLowerCase();
  if (normalized === 'outputs' || normalized === 'out' || normalized === 'deliverables') {
    return `交付产物 (${name}/)`;
  }
  if (normalized === 'work' || normalized === 'workspace') {
    return `工作目录 (${name}/)`;
  }
  if (normalized === 'inputs' || normalized === 'input') {
    return `输入文件 (${name}/)`;
  }
  return `${name}/`;
}

/**
 * Top-level files are deliverables; top-level directories get familiar group
 * names (outputs / work / inputs) while unknown directories keep their name.
 */
export function groupArtifactTree(
  root: ArtifactTreeNode,
  artifactSyncError?: string | null,
): ArtifactGroup[] {
  const groups: ArtifactGroup[] = [];
  if (root.files.length > 0 || (artifactSyncError && root.dirs.length === 0)) {
    groups.push({
      key: '__root__',
      title: '交付产物',
      node: null,
      files: root.files,
      fileCount: root.files.length,
      totalSize: root.files.reduce((sum, file) => sum + file.size, 0),
      missing: Boolean(artifactSyncError) && root.files.length === 0,
    });
  }
  const dirs = [...root.dirs].sort((left, right) => {
    const leftRank = GROUP_ORDER.get(left.name.toLowerCase()) ?? 3;
    const rightRank = GROUP_ORDER.get(right.name.toLowerCase()) ?? 3;
    return leftRank - rightRank || left.name.localeCompare(right.name);
  });
  for (const node of dirs) {
    groups.push({
      key: node.path,
      title: groupTitle(node.name),
      node,
      files: [],
      fileCount: node.file_count,
      totalSize: node.total_size,
    });
  }
  return groups;
}

export function isInsideDirectory(path: string, directory: string): boolean {
  return path === directory || path.startsWith(`${directory.replace(/\/+$/, '')}/`);
}