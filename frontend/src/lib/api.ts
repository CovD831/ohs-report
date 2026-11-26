/**
 * EHS 职业卫生评价工作台 — 类型安全 REST API 客户端（100% 对齐 FastAPI 路由）
 */

import type {
  ExportRequest,
  ExportResponse,
  FlywheelPromoteRequest,
  Gate1ApproveRequest,
  Gate2ApproveRequest,
  Gate3ApproveRequest,
  GenerateRequest,
  GenerationProgressResponse,
  ProjectEvidenceDetailResponse,
  ProjectListItem,
  ProjectSourceFileItem,
  ProjectWorkspaceSummary,
  ReportViewResponse,
  SectionRewriteRequest,
  SectionUpdateRequest,
  SectionViewItem,
  SourcePreviewResponse,
  StandardInspectionResponse,
} from '@/types/workbench';

export class ApiError extends Error {
  status: number;
  detail: string;

  constructor(status: number, detail: string) {
    super(detail);
    this.name = 'ApiError';
    this.status = status;
    this.detail = detail;
  }
}

async function requestJson<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, {
    ...init,
    headers: {
      Accept: 'application/json',
      ...(init?.body instanceof FormData ? {} : { 'Content-Type': 'application/json' }),
      ...(init?.headers || {}),
    },
  });

  if (!res.ok) {
    let detail = `请求失败 (HTTP ${res.status})`;
    const rawText = await res.text().catch(() => '');
    if (rawText) {
      try {
        const data = JSON.parse(rawText);
        if (typeof data?.detail === 'string') {
          detail = data.detail;
        } else if (Array.isArray(data?.detail)) {
          detail = data.detail
            .map((d: { msg?: string }) => d.msg || JSON.stringify(d))
            .join('；');
        } else if (typeof data?.message === 'string') {
          detail = data.message;
        } else {
          detail = rawText.slice(0, 200);
        }
      } catch {
        detail = rawText.slice(0, 200);
      }
    }
    throw new ApiError(res.status, detail);
  }

  return res.json() as Promise<T>;
}

// 1. GET /api/projects
export function listProjects(): Promise<ProjectListItem[]> {
  return requestJson<ProjectListItem[]>('/api/projects');
}

// 2. POST /api/projects/upload
export function uploadProjectFiles(params: {
  files: File[];
  projectTitle?: string;
  projectId?: string;
}): Promise<ProjectWorkspaceSummary> {
  const form = new FormData();
  for (const f of params.files) {
    form.append('files', f);
  }
  if (params.projectTitle?.trim()) {
    form.append('project_title', params.projectTitle.trim());
  }
  if (params.projectId?.trim()) {
    form.append('project_id', params.projectId.trim());
  }
  return requestJson<ProjectWorkspaceSummary>('/api/projects/upload', {
    method: 'POST',
    body: form,
  });
}

// 3. GET /api/projects/{pid}
export function getProjectWorkspace(pid: string): Promise<ProjectWorkspaceSummary> {
  return requestJson<ProjectWorkspaceSummary>(`/api/projects/${encodeURIComponent(pid)}`);
}

// 4. POST /api/projects/{pid}/gates/gate1/approve
export function approveGate1(
  pid: string,
  payload: Gate1ApproveRequest,
): Promise<ProjectWorkspaceSummary> {
  return requestJson<ProjectWorkspaceSummary>(
    `/api/projects/${encodeURIComponent(pid)}/gates/gate1/approve`,
    {
      method: 'POST',
      body: JSON.stringify(payload),
    },
  );
}

// 5. GET /api/projects/{pid}/gap-letter
export function getGapLetterUrl(pid: string): string {
  return `/api/projects/${encodeURIComponent(pid)}/gap-letter`;
}

export function getGapLetterDownloadUrl(pid: string): string {
  return `/api/projects/${encodeURIComponent(pid)}/gap-letter`;
}

export async function fetchGapLetterMarkdown(pid: string): Promise<string> {
  const url = getGapLetterDownloadUrl(pid);
  const res = await fetch(url, {
    headers: { Accept: 'text/markdown, text/plain, */*' },
  });
  if (!res.ok) {
    const rawText = await res.text().catch(() => '');
    throw new ApiError(
      res.status,
      rawText.slice(0, 200) || `加载企业补充资料沟通单失败 (HTTP ${res.status})`,
    );
  }
  return res.text();
}

// 6. POST /api/projects/{pid}/gates/gate2/approve
export function approveGate2(
  pid: string,
  payload: Gate2ApproveRequest,
): Promise<ProjectWorkspaceSummary> {
  return requestJson<ProjectWorkspaceSummary>(
    `/api/projects/${encodeURIComponent(pid)}/gates/gate2/approve`,
    {
      method: 'POST',
      body: JSON.stringify(payload),
    },
  );
}

// 7. POST /api/projects/{pid}/generate
export function startGeneration(
  pid: string,
  payload: GenerateRequest,
): Promise<GenerationProgressResponse> {
  return requestJson<GenerationProgressResponse>(
    `/api/projects/${encodeURIComponent(pid)}/generate`,
    {
      method: 'POST',
      body: JSON.stringify(payload),
    },
  );
}

// 8. GET /api/projects/{pid}/generation-status
export function getGenerationStatus(pid: string): Promise<GenerationProgressResponse> {
  return requestJson<GenerationProgressResponse>(
    `/api/projects/${encodeURIComponent(pid)}/generation-status`,
  );
}

// 9. GET /api/projects/{pid}/report-view
export function getReportView(pid: string): Promise<ReportViewResponse> {
  return requestJson<ReportViewResponse>(`/api/projects/${encodeURIComponent(pid)}/report-view`);
}

// 10. PUT /api/projects/{pid}/sections/{sec_code}
export function updateSection(
  pid: string,
  secCode: string,
  payload: SectionUpdateRequest,
): Promise<SectionViewItem> {
  return requestJson<SectionViewItem>(
    `/api/projects/${encodeURIComponent(pid)}/sections/${encodeURIComponent(secCode)}`,
    {
      method: 'PUT',
      body: JSON.stringify(payload),
    },
  );
}

// 11. POST /api/projects/{pid}/sections/{sec_code}/rewrite
export function rewriteSection(
  pid: string,
  secCode: string,
  payload: SectionRewriteRequest,
): Promise<SectionViewItem> {
  return requestJson<SectionViewItem>(
    `/api/projects/${encodeURIComponent(pid)}/sections/${encodeURIComponent(secCode)}/rewrite`,
    {
      method: 'POST',
      body: JSON.stringify(payload),
    },
  );
}

// 11b. POST /api/projects/{pid}/sections/{sec_code}/diff-decision
export function decideSectionDiff(
  pid: string,
  secCode: string,
  payload: { decision: 'accept' | 'revert'; reviewer?: string },
): Promise<SectionViewItem> {
  return requestJson<SectionViewItem>(
    `/api/projects/${encodeURIComponent(pid)}/sections/${encodeURIComponent(secCode)}/diff-decision`,
    {
      method: 'POST',
      body: JSON.stringify(payload),
    },
  );
}

// 12. POST /api/projects/{pid}/gates/gate3/approve
export function approveGate3(
  pid: string,
  payload: Gate3ApproveRequest,
): Promise<ProjectWorkspaceSummary> {
  return requestJson<ProjectWorkspaceSummary>(
    `/api/projects/${encodeURIComponent(pid)}/gates/gate3/approve`,
    {
      method: 'POST',
      body: JSON.stringify(payload),
    },
  );
}

// 13. POST /api/projects/{pid}/export
export function exportReport(pid: string, payload: ExportRequest): Promise<ExportResponse> {
  return requestJson<ExportResponse>(`/api/projects/${encodeURIComponent(pid)}/export`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

// 14. GET /api/projects/{pid}/download/{artifact_kind}
export function getArtifactDownloadUrl(
  pid: string,
  artifactKind:
    | 'report_docx'
    | 'draft_report_docx'
    | 'gap_md'
    | 'provenance_md'
    | 'review_log_md'
    | string,
): string {
  return `/api/projects/${encodeURIComponent(pid)}/download/${encodeURIComponent(artifactKind)}`;
}

// 15. POST /api/projects/{pid}/flywheel/promote
export function promoteToFlywheel(
  pid: string,
  payload: FlywheelPromoteRequest,
): Promise<{ status: string; message?: string; entry_id?: string }> {
  return requestJson<{ status: string; message?: string; entry_id?: string }>(
    `/api/projects/${encodeURIComponent(pid)}/flywheel/promote`,
    {
      method: 'POST',
      body: JSON.stringify(payload),
    },
  );
}

// 16. GET /api/standards/inspect?q=...
export function inspectStandardOrHazard(query: string): Promise<StandardInspectionResponse> {
  return requestJson<StandardInspectionResponse>(
    `/api/standards/inspect?q=${encodeURIComponent(query)}`,
  );
}

// 17. GET /api/projects/{pid}/evidence?section_code=...
export function getProjectEvidence(
  pid: string,
  sectionCode?: string,
): Promise<ProjectEvidenceDetailResponse> {
  const baseUrl = `/api/projects/${encodeURIComponent(pid)}/evidence`;
  const fullUrl = sectionCode
    ? `${baseUrl}?section_code=${encodeURIComponent(sectionCode)}`
    : baseUrl;
  return requestJson<ProjectEvidenceDetailResponse>(fullUrl);
}

// 18. GET /api/projects/{pid}/sources
export function listProjectSources(pid: string): Promise<ProjectSourceFileItem[]> {
  return requestJson<ProjectSourceFileItem[]>(
    `/api/projects/${encodeURIComponent(pid)}/sources`,
  );
}

// 19. GET /api/projects/{pid}/sources/{doc_id}/file
export function getProjectSourceFileUrl(pid: string, docId: string): string {
  return `/api/projects/${encodeURIComponent(pid)}/sources/${encodeURIComponent(docId)}/file`;
}

// 20. GET /api/projects/{pid}/sources/{doc_id}/preview
export function getProjectSourcePreview(
  pid: string,
  docId: string,
  params?: {
    page?: number | null;
    table_index?: number | null;
    row_index?: number | null;
    q?: string | null;
  },
): Promise<SourcePreviewResponse> {
  const qs = new URLSearchParams();
  if (params?.page != null) qs.set('page', String(params.page));
  if (params?.table_index != null) qs.set('table_index', String(params.table_index));
  if (params?.row_index != null) qs.set('row_index', String(params.row_index));
  if (params?.q) qs.set('q', params.q);
  const queryStr = qs.toString();
  const baseUrl = `/api/projects/${encodeURIComponent(pid)}/sources/${encodeURIComponent(docId)}/preview`;
  return requestJson<SourcePreviewResponse>(queryStr ? `${baseUrl}?${queryStr}` : baseUrl);
}

// Helper for fetching Markdown artifact text for in-app preview
export async function fetchArtifactText(url: string): Promise<string> {
  const res = await fetch(url, { headers: { Accept: 'text/plain, text/markdown, */*' } });
  if (!res.ok) {
    const rawText = await res.text().catch(() => '');
    throw new ApiError(res.status, rawText.slice(0, 200) || `加载文档失败 (HTTP ${res.status})`);
  }
  return res.text();
}
