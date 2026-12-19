import { Badge } from '@/components/ui/badge'
import type { CaseStatus } from '@/lib/types'

const MAP: Record<CaseStatus, { label: string; variant: 'muted' | 'warning' | 'success' | 'destructive' }> = {
  draft: { label: 'Draft', variant: 'muted' },
  in_review: { label: 'In review', variant: 'warning' },
  approved: { label: 'Approved', variant: 'success' },
  rejected: { label: 'Rejected', variant: 'destructive' },
}

export function StatusBadge({ status }: { status: CaseStatus }) {
  const { label, variant } = MAP[status]
  return <Badge variant={variant}>{label}</Badge>
}
