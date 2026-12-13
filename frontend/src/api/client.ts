// API client — centralised HTTP layer every component calls into.

import { apiFetch, BASE } from './http';
import { downloadApiFile } from './download';
import type {
    AuditEvent,
    ExportPreview,
    ExportPreviewQuery,
    HarmonizationResults,
    HarmonizeAccepted,
    Mapping,
    OntologyMapping,
    OntologySearchResult,
    Paginated,
    PublicSample,
    QualityMetrics,
    Study,
} from './types';

/** Thin wrapper kept for backwards compatibility: routes legacy `${BASE}/x`
 *  paths through the shared auth-aware fetch (bearer token + 401 refresh). */
async function request<T>(url: string, init?: RequestInit): Promise<T> {
    const path = url.startsWith(BASE) ? url.slice(BASE.length) : url;
    return apiFetch<T>(path, init);
}

/* ---------- Server config (public feature flags) ---------- */

export interface ServerConfig {
    /** Authentication mode configured on the server ('jwt' in production, 'none' in local dev). */
    auth_mode?: 'jwt' | 'none';
    /** True only when the server has an LLM (Gemini) API key configured. */
    llm_enabled: boolean;
    /** Confidence at/above which the server auto-accepts a mapping (AUTO_ACCEPT_THRESHOLD). */
    auto_accept_threshold?: number;
    /** True when outbound NCI EVS REST lookups are disabled server-wide. */
    nci_offline_only?: boolean;
    /** True only when external Stage-2 NCI EVS web lookups are actively enabled on the server. */
    nci_evs_enabled?: boolean;
    /** True when isolated no-login guest sessions are enabled. */
    anonymous_access_enabled?: boolean;
    anonymous_session_ttl_hours?: number;
    anonymous_max_upload_mb?: number;
    anonymous_max_upload_rows?: number;
    retention_idle_study_days?: number;
    license?: string;
    license_url?: string;
}

export async function getServerConfig(): Promise<ServerConfig> {
    return request<ServerConfig>(`${BASE}/config`);
}

/* ---------- Bundled public samples (executable without login) ---------- */

export async function listPublicSamples(): Promise<PublicSample[]> {
    return request<PublicSample[]>(`${BASE}/samples`);
}

export async function runPublicSample(
    sampleId: string,
    opts: { mode?: HarmonizeMode; targetSchema?: string; noEgress?: boolean } = {},
): Promise<HarmonizeAccepted> {
    const form = new FormData();
    if (opts.mode) form.append('mode', opts.mode);
    if (opts.targetSchema) form.append('target_schema', opts.targetSchema);
    if (opts.noEgress) form.append('no_egress', 'true');
    return request<HarmonizeAccepted>(
        `${BASE}/samples/${encodeURIComponent(sampleId)}/harmonize`,
        { method: 'POST', body: form },
    );
}

/* ---------- Studies ---------- */

export async function listStudies(): Promise<Study[]> {
    return request<Study[]>(`${BASE}/studies`);
}

export async function getStudy(id: string): Promise<Study> {
    return request<Study>(`${BASE}/studies/${id}`);
}

export async function deleteStudy(id: string): Promise<void> {
    await request<void>(`${BASE}/studies/${id}`, { method: 'DELETE' });
}

export async function completeStudy(id: string): Promise<Study> {
    return request<Study>(`${BASE}/studies/${id}/complete`, { method: 'POST' });
}

/* ---------- Harmonize ---------- */

export type HarmonizeMode = 'both' | 'schema' | 'ontology';

export interface HarmonizeOptions {
    /** Which mappers to run. Default 'both'. */
    mode?: HarmonizeMode;
    /** Registered target-schema version to map against; must belong to `targetSchema` when both are set. Omit for current. */
    schemaVersionId?: number;
    /** Engine target schema to map into (GDC / cBioPortal / cMD / …). */
    targetSchema?: string;
    /** Column allow-list that scopes the ontology pass (required for 'ontology'). */
    ontologyColumns?: string[];
    /** Disable outbound NCI EVS REST lookups for this run (local cache only). */
    noEgress?: boolean;
}

export interface TargetSchema {
    id: number;
    label: string;
    is_current: boolean;
    source_path?: string;
    created_at?: string | null;
}

/** Registered target schemas the curator can map an upload against. */
export async function listTargetSchemas(): Promise<TargetSchema[]> {
    return request<TargetSchema[]>(`${BASE}/schema-versions`);
}

export interface EngineTargetSchema {
    key: string;
    label: string;
    fields: number;
    has_ontology_dict?: boolean;
}

/** Target schemas the engine can map into (GDC / cBioPortal / cMD / …). */
export async function listEngineTargetSchemas(): Promise<EngineTargetSchema[]> {
    return request<EngineTargetSchema[]>(`${BASE}/target-schemas`);
}

export async function uploadAndHarmonize(
    file: File,
    opts: HarmonizeOptions = {},
): Promise<HarmonizeAccepted> {
    const form = new FormData();
    form.append('file', file);
    if (opts.mode) form.append('mode', opts.mode);
    if (opts.schemaVersionId != null)
        form.append('schema_version_id', String(opts.schemaVersionId));
    if (opts.targetSchema) form.append('target_schema', opts.targetSchema);
    if (opts.ontologyColumns?.length)
        form.append('ontology_columns', JSON.stringify(opts.ontologyColumns));
    if (opts.noEgress) form.append('no_egress', 'true');
    return request<HarmonizeAccepted>(`${BASE}/harmonize`, {
        method: 'POST',
        body: form,
    });
}

export async function getHarmonizationResults(
    jobId: string,
): Promise<HarmonizationResults> {
    return request<HarmonizationResults>(`${BASE}/harmonize/${jobId}`);
}

/* ---------- Mappings ---------- */

export async function getStudyMappings(studyId: string): Promise<Mapping[]> {
    return request<Mapping[]>(`${BASE}/mappings/${studyId}`);
}

/** Active-learning review queue (G7): pending mappings ordered risky-first and
 * grouped by suggested target so look-alikes are adjacent and batchable. */
export interface ReviewQueueItem extends Mapping {
    group_key: string;
    group_size: number;
    group_min_confidence: number;
}
export interface ReviewQueue {
    items: ReviewQueueItem[];
    stats: { pending: number; groups: number; batchable_groups: number; risky: number };
}
export async function getReviewQueue(studyId: string): Promise<ReviewQueue> {
    return request<ReviewQueue>(`${BASE}/mappings/${studyId}/review-queue`);
}

export interface ColumnContext {
    study_id: string;
    column: string;
    total_rows: number;
    distinct_values: number;
    null_count: number;
    samples: { value: string; count: number }[];
}

/** Sample distinct values for one raw column — context to help pick a term. */
export async function getColumnContext(
    studyId: string,
    column: string,
    limit = 15,
): Promise<ColumnContext> {
    return request<ColumnContext>(
        `${BASE}/mappings/${studyId}/columns/${encodeURIComponent(column)}/context?limit=${limit}`,
    );
}

export async function acceptMapping(mappingId: number, remember = true): Promise<Mapping> {
    return request<Mapping>(`${BASE}/mappings/${mappingId}/accept?remember=${remember}`, {
        method: 'POST',
    });
}

export async function rejectMapping(mappingId: number, remember = true): Promise<Mapping> {
    return request<Mapping>(`${BASE}/mappings/${mappingId}/reject?remember=${remember}`, {
        method: 'POST',
    });
}

export async function editMapping(
    mappingId: number,
    newField: string,
    note = '',
    remember = true,
): Promise<Mapping> {
    return request<Mapping>(`${BASE}/mappings/${mappingId}/edit?remember=${remember}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ new_field: newField, note }),
    });
}

export async function batchUpdateMappings(
    mappingIds: number[],
    action: 'accepted' | 'rejected',
    remember = true,
): Promise<{ updated: number; action: string }> {
    return request(`${BASE}/mappings/batch`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ mapping_ids: mappingIds, action, remember }),
    });
}

/** On-demand Stage-4 LLM rematch for one column. Requires GEMINI_API_KEY on the
 * server; surfaces a clear error otherwise. Returns ranked field suggestions. */
export async function llmRematch(
    mappingId: number,
): Promise<{ field: string; confidence: number; reasoning: string }[]> {
    const res = await request<{
        suggestions: { field: string; confidence: number; reasoning: string }[];
    }>(`${BASE}/mappings/${mappingId}/llm`, { method: 'POST' });
    return res.suggestions ?? [];
}

/* ---------- Quality ---------- */

export async function getQualityMetrics(studyId: string): Promise<QualityMetrics> {
    return request<QualityMetrics>(`${BASE}/quality/${studyId}`);
}

/* ---------- Ontology ---------- */

export async function searchOntology(
    query: string,
    ontology = '',
): Promise<OntologySearchResult[]> {
    const params = new URLSearchParams({ query });
    if (ontology) params.set('ontology', ontology);
    return request<OntologySearchResult[]>(`${BASE}/ontology/search?${params}`);
}

export async function getOntologyMappings(
    studyId: string,
): Promise<OntologyMapping[]> {
    return request<OntologyMapping[]>(`${BASE}/ontology/mappings/${studyId}`);
}

/** Batch-suggest ontology terms for a study's unmatched values in one request.
 * Returns a map of mapping id → best candidate term/id/score, and how many
 * rarer values the server left unchecked (it checks the most frequent first). */
export async function suggestOntologyTerms(studyId: string): Promise<{
    suggestions: Record<string, { term: string; ontology_id: string; score: number }>;
    unchecked: number;
}> {
    const res = await request<{
        suggestions: Record<string, { term: string; ontology_id: string; score: number }>;
        unchecked?: number;
    }>(`${BASE}/ontology/suggest/${studyId}`, { method: 'POST' });
    return { suggestions: res.suggestions ?? {}, unchecked: res.unchecked ?? 0 };
}

export async function acceptOntologyMapping(id: number, remember = true): Promise<OntologyMapping> {
    return request<OntologyMapping>(`${BASE}/ontology/mappings/${id}/accept?remember=${remember}`, { method: 'POST' });
}

export async function rejectOntologyMapping(id: number, remember = true): Promise<OntologyMapping> {
    return request<OntologyMapping>(`${BASE}/ontology/mappings/${id}/reject?remember=${remember}`, { method: 'POST' });
}

export async function editOntologyMapping(
    id: number,
    newTerm: string,
    newId = '',
    remember = true,
): Promise<OntologyMapping> {
    return request<OntologyMapping>(`${BASE}/ontology/mappings/${id}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ new_term: newTerm, new_id: newId || undefined, remember }),
    });
}

/* ---------- Export ---------- */

export async function downloadExport(
    studyId: string,
    format: 'harmonized' | 'cbioportal' | 'cbioportal-study' | 'report' | 'sssom',
): Promise<void> {
    const filenames = {
        harmonized: `${studyId}_harmonized.csv`,
        cbioportal: `data_clinical_${studyId}.txt`,
        'cbioportal-study': `${studyId}_cbioportal_study.zip`,
        report: `${studyId}_report.json`,
        sssom: `${studyId}.sssom.tsv`,
    };
    return downloadApiFile(`/export/${encodeURIComponent(studyId)}/${format}`, filenames[format]);
}

/** Labeled-dataset export (accepted mappings with provenance) — CSV or JSONL (G9). */
export async function downloadLabeledExport(
    studyId: string,
    format: 'csv' | 'jsonl' = 'csv',
    humanOnly = false,
): Promise<void> {
    const qs = new URLSearchParams({ format });
    if (humanOnly) qs.set('human_only', 'true');
    return downloadApiFile(
        `/export/${encodeURIComponent(studyId)}/labeled?${qs}`,
        `${studyId}_labeled${humanOnly ? '_human' : ''}.${format}`,
    );
}

/** Compare the harmonized CSV with the original upload (read-only; does not
 *  mark the study exported). */
export async function getExportPreview(
    studyId: string,
    query: ExportPreviewQuery,
): Promise<ExportPreview> {
    const qs = new URLSearchParams({
        offset: String(query.offset),
        limit: String(query.limit),
        changed_only: String(query.changedOnly),
    });
    for (const name of query.columns ?? []) qs.append('column', name);
    return request<ExportPreview>(`${BASE}/export/${encodeURIComponent(studyId)}/preview?${qs}`);
}

/* ---------- Audit (admin) ---------- */

export async function queryAudit(params: {
    action?: string;
    study_id?: string;
    actor_id?: number;
    since?: string;
    until?: string;
    cursor?: string;
    limit?: number;
}): Promise<Paginated<AuditEvent>> {
    const qs = new URLSearchParams();
    if (params.action) qs.set('action', params.action);
    if (params.study_id) qs.set('study_id', params.study_id);
    if (params.actor_id != null) qs.set('actor_id', String(params.actor_id));
    if (params.since) qs.set('since', params.since);
    if (params.until) qs.set('until', params.until);
    if (params.cursor) qs.set('cursor', params.cursor);
    if (params.limit) qs.set('limit', String(params.limit));
    const q = qs.toString();
    return request<Paginated<AuditEvent>>(`${BASE}/audit${q ? `?${q}` : ''}`);
}
