import { apiFetch, apiUrl, asJsonOrThrow as asJson } from "@/lib/api";
import { invalidateClientCache, withClientCache } from "@/lib/client-cache";
import { scopedUrl } from "@/lib/workspace-scope";

const WORKBENCHES_CACHE_PREFIX = "workbenches:";

export interface LocalizedLabel {
  zh: string;
  en: string;
}

export interface WorkbenchCategoryStat {
  name: string;
  count: number;
  custom: boolean;
}

export interface WorkbenchSubjectNode {
  id: string;
  zh: string;
  en: string;
  accent: string;
  preset_categories: string[];
  count: number;
  categories: WorkbenchCategoryStat[];
}

export interface WorkbenchStageNode {
  id: string;
  zh: string;
  en: string;
  count: number;
}

export interface WorkbenchTextbookWorkbench {
  id: string;
  title: string;
  subject: string;
  section_id: string;
  starred: boolean;
}

export interface WorkbenchTaxonomy {
  total: number;
  starred: number;
  subjects: WorkbenchSubjectNode[];
  stages: WorkbenchStageNode[];
  textbook_workbenches: WorkbenchTextbookWorkbench[];
}

export interface WorkbenchTextbookSection {
  id: string;
  title: string;
  number: string;
  page: number;
  end_page: number;
  printed_page: number;
  printed_end_page: number;
}

export interface WorkbenchTextbookChapter {
  number: number;
  title: string;
  sections: WorkbenchTextbookSection[];
}

export interface WorkbenchTextbookVolume {
  id: string;
  title: string;
  filename: string;
  chapters: WorkbenchTextbookChapter[];
}

export interface WorkbenchTextbook {
  subject: string;
  edition: string;
  kb_ref: string;
  volumes: WorkbenchTextbookVolume[];
}

export interface WorkbenchTextbookTopic {
  catalog: WorkbenchTextbook;
  volume: WorkbenchTextbookVolume;
  chapter: WorkbenchTextbookChapter;
  section: WorkbenchTextbookSection;
}

export interface WorkbenchItem {
  id: string;
  sha256: string;
  title: string;
  subject: string;
  subject_label: LocalizedLabel;
  subject_accent: string;
  category: string;
  stage: string;
  tags: string[];
  summary: string;
  filename: string;
  size_bytes: number;
  starred: boolean;
  source: string;
  source_session_id: string;
  source_turn_id: string;
  workspace_id: string;
  textbook_section_id: string;
  preview_url: string;
  download_url: string;
  created_at: number;
  updated_at: number;
}

export interface WorkbenchDetail extends WorkbenchItem {
  html: string;
}

export interface ListWorkbenchesParams {
  subject?: string;
  category?: string;
  textbook_section_id?: string;
  stage?: string;
  tag?: string;
  q?: string;
  starred_only?: boolean;
  limit?: number;
  offset?: number;
  force?: boolean;
}

export interface CreateWorkbenchPayload {
  html: string;
  title?: string;
  subject?: string;
  category?: string;
  stage?: string;
  tags?: string[];
  summary?: string;
}

export interface UpdateWorkbenchPayload {
  title?: string;
  subject?: string;
  category?: string;
  stage?: string;
  tags?: string[];
  summary?: string;
  starred?: boolean;
  html?: string;
  textbook_section_id?: string;
}

export function invalidateWorkbenchesCache(): void {
  invalidateClientCache(WORKBENCHES_CACHE_PREFIX);
}

export async function listWorkbenchTextbooks(signal?: AbortSignal): Promise<WorkbenchTextbook[]> {
  const response = await apiFetch(apiUrl("/api/workbenches/textbooks"), {
    cache: "no-store",
    signal,
  });
  return await asJson(response);
}

export function workbenchTextbookPdfUrl({ catalog, volume, section }: WorkbenchTextbookTopic): string {
  return apiUrl(scopedUrl(
    `/api/knowledge-bases/${encodeURIComponent(catalog.kb_ref)}/files/${encodeURIComponent(volume.filename)}?resource_library=true#page=${section.page}`,
  ));
}

export async function getWorkbenchTaxonomy(options?: {
  force?: boolean;
}): Promise<WorkbenchTaxonomy> {
  return withClientCache<WorkbenchTaxonomy>(
    `${WORKBENCHES_CACHE_PREFIX}taxonomy`,
    async () => {
      const response = await apiFetch(apiUrl("/api/workbenches/taxonomy"), {
        cache: "no-store",
      });
      const data = await asJson(response);
      return {
        total: Number(data?.total ?? 0),
        starred: Number(data?.starred ?? 0),
        subjects: Array.isArray(data?.subjects) ? data.subjects : [],
        stages: Array.isArray(data?.stages) ? data.stages : [],
        textbook_workbenches: Array.isArray(data?.textbook_workbenches)
          ? data.textbook_workbenches
          : [],
      };
    },
    { force: options?.force },
  );
}

export async function listWorkbenches(
  params: ListWorkbenchesParams = {},
): Promise<{ items: WorkbenchItem[]; total: number }> {
  const search = new URLSearchParams();
  if (params.subject) search.set("subject", params.subject);
  if (params.category) search.set("category", params.category);
  if (params.textbook_section_id) search.set("textbook_section_id", params.textbook_section_id);
  if (params.stage) search.set("stage", params.stage);
  if (params.tag) search.set("tag", params.tag);
  if (params.q) search.set("q", params.q);
  if (params.starred_only) search.set("starred_only", "true");
  if (params.limit) search.set("limit", String(params.limit));
  if (params.offset) search.set("offset", String(params.offset));
  const qs = search.toString();
  const cacheKey = `${WORKBENCHES_CACHE_PREFIX}list:${qs}`;

  return withClientCache<{ items: WorkbenchItem[]; total: number }>(
    cacheKey,
    async () => {
      const response = await apiFetch(
        apiUrl(`/api/workbenches${qs ? `?${qs}` : ""}`),
        { cache: "no-store" },
      );
      const data = await asJson(response);
      return {
        items: Array.isArray(data?.items) ? data.items : [],
        total: Number(data?.total ?? 0),
      };
    },
    { force: params.force },
  );
}

export async function getWorkbench(id: string): Promise<WorkbenchDetail> {
  const response = await apiFetch(
    apiUrl(`/api/workbenches/${encodeURIComponent(id)}`),
    { cache: "no-store" },
  );
  const data = await asJson(response);
  return data as WorkbenchDetail;
}

export async function createWorkbench(
  payload: CreateWorkbenchPayload,
): Promise<WorkbenchItem> {
  const response = await apiFetch(apiUrl("/api/workbenches"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const data = await asJson(response);
  invalidateWorkbenchesCache();
  return data as WorkbenchItem;
}

export async function updateWorkbench(
  id: string,
  payload: UpdateWorkbenchPayload,
): Promise<WorkbenchItem> {
  const response = await apiFetch(
    apiUrl(`/api/workbenches/${encodeURIComponent(id)}`),
    {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    },
  );
  const data = await asJson(response);
  invalidateWorkbenchesCache();
  return data as WorkbenchItem;
}

export async function deleteWorkbench(id: string): Promise<void> {
  const response = await apiFetch(
    apiUrl(`/api/workbenches/${encodeURIComponent(id)}`),
    { method: "DELETE" },
  );
  await asJson(response);
  invalidateWorkbenchesCache();
}

export async function createWorkbenchCategory(
  subject: string,
  name: string,
): Promise<{ subject: string; name: string }> {
  const response = await apiFetch(apiUrl("/api/workbenches/categories"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ subject, name }),
  });
  const data = await asJson(response);
  invalidateWorkbenchesCache();
  return data as { subject: string; name: string };
}

export async function renameWorkbenchCategory(
  subject: string,
  oldName: string,
  newName: string,
): Promise<{ subject: string; name: string }> {
  const response = await apiFetch(apiUrl("/api/workbenches/categories"), {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ subject, old_name: oldName, new_name: newName }),
  });
  const data = await asJson(response);
  invalidateWorkbenchesCache();
  return data as { subject: string; name: string };
}

export async function deleteWorkbenchCategory(
  subject: string,
  name: string,
): Promise<void> {
  const qs = new URLSearchParams({ subject, name }).toString();
  const response = await apiFetch(apiUrl(`/api/workbenches/categories?${qs}`), {
    method: "DELETE",
  });
  await asJson(response);
  invalidateWorkbenchesCache();
}

export function workbenchPreviewUrl(id: string): string {
  return apiUrl(`/api/workbenches/${encodeURIComponent(id)}/preview`);
}

export function workbenchDownloadUrl(id: string): string {
  return apiUrl(`/api/workbenches/${encodeURIComponent(id)}/download`);
}
