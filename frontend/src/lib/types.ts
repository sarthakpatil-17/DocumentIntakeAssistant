export type WorkspaceRole = "admin" | "reviewer" | "analyst" | "viewer";

export type ProcessingStatus =
  | "uploaded"
  | "queued"
  | "processing"
  | "completed"
  | "failed";

export type IndexingStatus =
  | "not_indexed"
  | "queued"
  | "indexing"
  | "indexed"
  | "failed"
  | "blocked_local_only";

export type DocumentType =
  | "nda"
  | "msa"
  | "employment"
  | "commercial_lease"
  | "generic_contract"
  | "unknown";

export type BlockType =
  | "heading"
  | "paragraph"
  | "list_item"
  | "table"
  | "header"
  | "footer"
  | "caption"
  | "other";

export interface UserProfile {
  id: string;
  email: string;
  full_name: string;
  is_active: boolean;
  created_at: string;
  last_login_at: string | null;
}

export interface WorkspaceSummary {
  workspace_id: string;
  workspace_name: string;
  workspace_slug: string;
  role: WorkspaceRole;
  data_residency_policy: "cloud_allowed" | "local_only";
  default_llm_provider: "mock" | "gemini";
}

export interface AuthTokenResponse {
  access_token: string;
  token_type: string;
  expires_in: number;
  refresh_token: string;
  user: UserProfile;
  workspaces: WorkspaceSummary[];
}

export interface MeResponse {
  user: UserProfile;
  workspaces: WorkspaceSummary[];
}

export interface WorkspaceMember {
  id: string;
  workspace_id: string;
  user_id: string;
  email: string;
  full_name: string;
  role: WorkspaceRole;
  created_at: string;
  updated_at: string;
}

export interface DocumentVersion {
  id: string;
  workspace_id: string;
  document_id: string;
  version_number: number;
  original_filename: string;
  mime_type: string;
  byte_size: number;
  sha256_hash: string | null;
  upload_status: string;
  processing_status: ProcessingStatus;
  processing_attempts: number;
  page_count: number | null;
  ocr_used: boolean;
  ocr_engine: string | null;
  parser_name: string | null;
  parser_version: string | null;
  parse_summary_json: Record<string, unknown>;
  parse_duration_ms: number | null;
  processing_started_at: string | null;
  processing_completed_at: string | null;
  error_code: string | null;
  error_detail_safe: string | null;
  indexing_status: IndexingStatus;
  chunk_count: number;
  embedding_model: string | null;
  embedding_dim: number | null;
  indexed_at: string | null;
  indexing_error_code: string | null;
  indexing_error_detail_safe: string | null;
  created_at: string;
  updated_at: string;
}

export interface DocumentItem {
  id: string;
  workspace_id: string;
  title: string;
  document_type: string;
  status: string;
  current_version_id: string | null;
  created_at: string;
  updated_at: string;
  versions: DocumentVersion[];
}

export interface DocumentListResponse {
  items: DocumentItem[];
  total: number;
  limit: number;
  offset: number;
}

export interface DocumentUploadResponse {
  document: DocumentItem;
  version: DocumentVersion;
}

export interface DocumentVersionStatusResponse {
  id: string;
  document_id: string;
  workspace_id: string;
  version_number: number;
  upload_status: string;
  processing_status: ProcessingStatus;
  processing_attempts: number;
  page_count: number | null;
  ocr_used: boolean;
  ocr_engine: string | null;
  parser_name: string | null;
  parser_version: string | null;
  parse_summary_json: Record<string, unknown>;
  parse_duration_ms: number | null;
  processing_started_at: string | null;
  processing_completed_at: string | null;
  error_code: string | null;
  error_detail_safe: string | null;
  indexing_status: IndexingStatus;
  chunk_count: number;
  embedding_model: string | null;
  embedding_dim: number | null;
  indexed_at: string | null;
  indexing_error_code: string | null;
  indexing_error_detail_safe: string | null;
  updated_at: string;
}

export interface DocumentIndexResponse {
  version: DocumentVersionStatusResponse;
}

export interface DocumentChunk {
  id: string;
  chunk_index: number;
  text: string;
  token_estimate: number;
  page_start: number | null;
  page_end: number | null;
  section_path: string | null;
  source_block_ids: string[];
  primary_bbox: { x0: number; y0: number; x1: number; y1: number } | null;
  char_start: number | null;
  char_end: number | null;
  embedding_model: string | null;
  embedding_dim: number | null;
  has_embedding: boolean;
}

export interface DocumentChunkListResponse {
  items: DocumentChunk[];
  total: number;
  limit: number;
  offset: number;
}

export type SearchMode = "hybrid" | "semantic" | "keyword";

export interface SearchRequest {
  query: string;
  top_k?: number;
  document_ids?: string[];
  document_types?: DocumentType[];
  min_score?: number;
  search_mode?: SearchMode;
}

export interface SearchResultItem {
  chunk_id: string;
  score: number;
  semantic_score?: number | null;
  keyword_score?: number | null;
  rrf_score?: number | null;
  semantic_rank?: number | null;
  keyword_rank?: number | null;
  match_type?: SearchMode | null;
  text: string;
  document_id: string;
  document_title: string;
  document_type: string;
  document_version_id: string;
  version_number: number;
  page_start: number | null;
  page_end: number | null;
  section_path: string | null;
  source_block_ids: string[];
  bbox_json: { x0: number; y0: number; x1: number; y1: number } | null;
}

export interface SearchResponse {
  results: SearchResultItem[];
  total: number;
  embedding_provider: string;
  embedding_model: string;
  embedding_dim: number;
  search_mode?: SearchMode;
  rrf_k?: number;
  semantic_result_count?: number;
  keyword_result_count?: number;
  keyword_fallback_used?: boolean;
  score_note: string;
}

export interface QARequest {
  question: string;
  top_k?: number;
  document_ids?: string[];
  document_types?: DocumentType[];
  min_score?: number;
}

export interface QACitation {
  citation_id: string;
  chunk_id: string;
  document_id: string;
  document_title: string;
  document_type: string;
  document_version_id: string;
  version_number: number;
  page_start: number | null;
  page_end: number | null;
  section_path: string | null;
  source_block_ids: string[];
  bbox_json: { x0: number; y0: number; x1: number; y1: number } | null;
  claim: string | null;
  quote: string | null;
}

export interface QAResponse {
  answer: string;
  sufficient_evidence: boolean;
  citations: QACitation[];
  sources: SearchResultItem[];
  llm_provider: string;
  llm_model: string;
  embedding_provider: string;
  embedding_model: string;
  embedding_dim: number;
  disclaimer: string;
  score_note: string;
}

export interface DocumentPage {
  id: string;
  page_number: number;
  width_pt: number | null;
  height_pt: number | null;
  text_content: string;
  char_count: number;
  ocr_used: boolean;
  ocr_engine: string | null;
  ocr_confidence: number | null;
  has_images: boolean;
}

export interface TablePayload {
  headers?: string[];
  rows?: string[][];
  row_count?: number;
  col_count?: number;
}

export interface DocumentBlock {
  id: string;
  page_id: string | null;
  page_number: number | null;
  block_order: number;
  block_type: BlockType;
  heading_level: number | null;
  section_path: string | null;
  text: string;
  table_json: TablePayload | null;
  char_start: number | null;
  char_end: number | null;
  bbox_json: { x0: number; y0: number; x1: number; y1: number } | null;
}

export interface DocumentParsedContentResponse {
  version: DocumentVersionStatusResponse;
  pages: DocumentPage[];
  blocks: DocumentBlock[];
  total_blocks: number;
  limit: number;
  offset: number;
}

export interface DocumentRetryResponse {
  version: DocumentVersionStatusResponse;
}

export interface ExtractionEvidence {
  source_id: string;
  quote: string;
  chunk_id: string | null;
  source_block_ids: string[];
  page_start: number | null;
  page_end: number | null;
  section_path: string | null;
  bbox_json: { x0: number; y0: number; x1: number; y1: number } | null;
}

export interface ExtractedField {
  value: string | null;
  found: boolean;
  evidence: ExtractionEvidence | null;
}

export interface ExtractedEntity {
  name: string;
  entity_type: "organization" | "person";
  role_or_context: string | null;
  evidence: ExtractionEvidence;
}

export interface ExtractedDate {
  date_text: string;
  normalized_date: string | null;
  label: string;
  evidence: ExtractionEvidence;
}

export interface ExtractedMoney {
  amount_text: string;
  currency: string | null;
  context: string;
  evidence: ExtractionEvidence;
}

export interface ExtractedTopic {
  term: string;
  category: "topic" | "key_term";
  evidence: ExtractionEvidence;
}

export interface ExtractedSectionSummary {
  section_title: string;
  summary: string;
  evidence: ExtractionEvidence;
}

export interface ExtractionMetadata {
  source_origin: "chunks" | "blocks" | "none";
  total_source_units: number;
  source_units_processed: number;
  batches_processed: number;
  truncated: boolean;
  rejected_evidence_count: number;
}

export interface DocumentExtractionResponse {
  document_id: string;
  document_version_id: string;
  version_number: number;
  source_document_title: string;
  source_document_type: string;
  sufficient_content: boolean;
  message: string | null;
  document_title: ExtractedField;
  document_type: ExtractedField;
  organizations: ExtractedEntity[];
  people: ExtractedEntity[];
  dates: ExtractedDate[];
  monetary_values: ExtractedMoney[];
  key_topics: ExtractedTopic[];
  sections: ExtractedSectionSummary[];
  llm_provider: string;
  llm_model: string;
  metadata: ExtractionMetadata;
  disclaimer: string;
}

export type ContractClauseType =
  | "payment"
  | "confidentiality"
  | "termination"
  | "renewal"
  | "liability"
  | "indemnification"
  | "intellectual_property"
  | "dispute_resolution"
  | "governing_law"
  | "other";

export type RiskSeverity = "low" | "medium" | "high";

export type ClauseStatus =
  | "found"
  | "not_found_in_document"
  | "not_located_in_sample";

export interface ContractField {
  value: string | null;
  status: ClauseStatus;
  evidence: ExtractionEvidence | null;
}

export interface ContractDate {
  date_text: string | null;
  normalized_date: string | null;
  status: ClauseStatus;
  evidence: ExtractionEvidence | null;
}

export interface ContractParty {
  name: string;
  role: string | null;
  evidence: ExtractionEvidence;
}

export interface ContractObligation {
  party: string;
  obligation: string;
  deadline_or_timing: string | null;
  evidence: ExtractionEvidence;
}

export interface ContractDeadline {
  title: string;
  date_or_timing: string;
  party: string | null;
  evidence: ExtractionEvidence;
}

export interface ContractClause {
  clause_type: ContractClauseType;
  title: string;
  summary: string;
  notice_period: string | null;
  auto_renewal: boolean | null;
  evidence: ExtractionEvidence;
}

export interface ClauseCoverageItem {
  clause_type: ContractClauseType;
  status: ClauseStatus;
  count: number;
}

export interface ContractRisk {
  title: string;
  category: string;
  severity: RiskSeverity;
  explanation: string;
  relevant_clause: string | null;
  clause_present: boolean;
  evidence: ExtractionEvidence | null;
}

export interface ContractAnalysisResponse {
  document_id: string;
  document_version_id: string;
  version_number: number;
  source_document_title: string;
  source_document_type: string;
  sufficient_content: boolean;
  message: string | null;
  contract_type: ContractField;
  parties: ContractParty[];
  effective_date: ContractDate;
  expiry_date: ContractDate;
  obligations: ContractObligation[];
  deadlines: ContractDeadline[];
  clauses: ContractClause[];
  clause_coverage: ClauseCoverageItem[];
  risks: ContractRisk[];
  llm_provider: string;
  llm_model: string;
  metadata: ExtractionMetadata;
  disclaimer: string;
}

export type DiffChangeType = "added" | "removed" | "modified" | "formatting_only";
export type ComparisonImpact = "low" | "medium" | "high";

export interface DocumentComparisonRequest {
  source_document_id: string;
  source_version_id: string;
  target_document_id: string;
  target_version_id: string;
}

export interface ComparedDocumentRef {
  document_id: string;
  version_id: string;
  version_number: number;
  title: string;
  original_filename: string;
  document_type: string;
}

export interface ComparisonStats {
  added_count: number;
  removed_count: number;
  modified_count: number;
  formatting_only_count: number;
  unchanged_count: number;
}

export interface TextDiffItem {
  diff_id: string;
  change_type: DiffChangeType;
  similarity: number | null;
  source_text: string | null;
  target_text: string | null;
  source_evidence: ExtractionEvidence | null;
  target_evidence: ExtractionEvidence | null;
}

export interface ClassifiedChangeItem {
  diff_id: string;
  change_type: "added" | "removed" | "modified";
  category: string;
  impact: ComparisonImpact;
  title: string;
  explanation: string;
  source_evidence: ExtractionEvidence | null;
  target_evidence: ExtractionEvidence | null;
}

export interface ComparisonMetadata {
  source_origin: "blocks" | "chunks" | "none";
  target_origin: "blocks" | "chunks" | "none";
  total_substantive_diffs: number;
  diff_items_analyzed: number;
  batches_processed: number;
  truncated: boolean;
  rejected_evidence_count: number;
  llm_called: boolean;
}

export interface DocumentComparisonResponse {
  source: ComparedDocumentRef;
  target: ComparedDocumentRef;
  same_document: boolean;
  sufficient_content: boolean;
  identical: boolean;
  formatting_only_differences: boolean;
  message: string | null;
  summary: string | null;
  stats: ComparisonStats;
  diffs: TextDiffItem[];
  important_changes: ClassifiedChangeItem[];
  llm_provider: string;
  llm_model: string;
  metadata: ComparisonMetadata;
  disclaimer: string;
}

export interface AuditLogItem {
  id: number;
  workspace_id: string | null;
  actor_user_id: string | null;
  action: string;
  resource_type: string;
  resource_id: string | null;
  request_id: string | null;
  ip_addr: string | null;
  metadata_json: Record<string, unknown>;
  created_at: string;
}

export interface AuditLogListResponse {
  items: AuditLogItem[];
  total: number;
  limit: number;
  offset: number;
}
