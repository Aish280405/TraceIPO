export type Role = 'analyst' | 'reviewer' | 'admin'

export type Permission =
  | 'case:read'
  | 'case:create'
  | 'case:update'
  | 'review:decide'
  | 'user:manage'
  | 'audit:read'
  | 'policy:approve'

export interface User {
  id: string
  email: string
  full_name: string
  role: Role
  is_active: boolean
  created_at: string
  last_login_at: string | null
}

export interface CurrentUser extends User {
  permissions: Permission[]
}

export interface TokenResponse {
  access_token: string
  token_type: string
  expires_in: number
  user: CurrentUser
}

export type CaseStatus = 'draft' | 'in_review' | 'approved' | 'rejected'
export type IssueType = 'mainboard' | 'sme'

export interface IpoCase {
  id: string
  reference: string
  issuer_name: string
  issue_type: IssueType
  exchange: string
  as_of_date: string
  as_of_locked: boolean
  issue_open_date: string | null
  issue_close_date: string | null
  status: CaseStatus
  current_version: number
  notes: string | null
  created_by_id: string
  created_by_name: string
  created_at: string
  updated_at: string
}

export interface CaseList {
  items: IpoCase[]
  total: number
  limit: number
  offset: number
}

export interface CaseCreateInput {
  issuer_name: string
  issue_type: IssueType
  exchange: string
  as_of_date: string
  issue_open_date?: string | null
  issue_close_date?: string | null
  notes?: string | null
}

export interface AuditEvent {
  id: string
  action: string
  entity_type: string
  actor_id: string | null
  reason: string | null
  request_id: string | null
  created_at: string
}
