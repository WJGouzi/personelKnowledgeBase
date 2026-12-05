export interface Evidence {
  chunk_id: string
  source_id: string
  version_id: string
  title: string
  version: number
  location: string
  text: string
  historical?: boolean
}
export interface Version {
  id: string
  number: number
  status: string
  error: string
  checksum: string
  created_at: string
}
export interface Source {
  id: string
  title: string
  kind: string
  origin: string
  current_version_id: string | null
  active: boolean
  reason: string
  status: string
  versions: Version[]
  chunks: number
  created_at: string
}
export interface Connection {
  id: string
  name: string
  protocol: string
  base_url: string
  enabled: boolean
  allow_fallback: boolean
  key_configured: boolean
}
export interface Model {
  id: string
  connection_id: string
  name: string
  capabilities: string[]
  parameters: Record<string, number>
}
export interface Route {
  purpose: string
  model_id: string
  fallback_ids: string[]
  configuration_revision?: number
}
export interface Job {
  id: string
  kind: string
  status: string
  stage: string
  error: string
  created_at: string
  configuration_revision?: number
  execution_id?: string
}
export interface Wiki {
  id: string
  title: string
  content: string
  status: string
  revision: number
  evidence: Evidence[]
  history: { kind: string; content: string; evidence: Evidence[]; revision?: number }[]
}
export interface Review {
  id: string
  source_ids: string[]
  kind: string
  content: string
  evidence: Evidence[]
  status: string
  decision: string
}
export interface Feedback {
  id: string
  answer_id: string
  kind: string
  comment: string
  status: string
}
export interface Answer {
  id: string
  question: string
  content: string
  evidence: Evidence[]
  model_id: string | null
  model_name?: string | null
  configuration_revision?: number
  warnings?: string[]
  updated_sources?: boolean
  evidence_valid?: boolean
  wiki?: { id: string; title: string }[]
}
export interface NASStatus {
  mounted: boolean
  root: string
  initialized: boolean
  automatic: boolean
  last_scan?: string
  error?: string
  scan_error: string
  wiki_error: string
  directories: { path: string; purpose: string }[]
}
export interface ScanEntry {
  path: string
  bytes: number
  sha256: string
  historical: boolean
  observations: number
  status: string
  error: string
}
export interface Overview {
  sources: number
  active_sources: number
  chunks: number
  pending_reviews: number
  revision: number
  model_configuration_revision?: number
  nas: { mounted: boolean; root: string }
  jobs: Job[]
  routes: Route[]
}
export interface ModelCall {
  id: string
  model_id: string
  endpoint: string
  status_code: number
  latency_ms: number
  usage: Record<string, number>
  created_at: string
  model_name?: string
  configuration_revision?: number
  purpose?: string
  job_id?: string | null
}
