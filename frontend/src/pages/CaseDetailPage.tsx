import { useQuery } from '@tanstack/react-query'
import { Lock } from 'lucide-react'
import { Link, useParams } from 'react-router-dom'
import { PageHeader } from '@/components/layout/PageHeader'
import { StatusBadge } from '@/components/StatusBadge'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { api, ApiError } from '@/lib/api'
import { useAuth } from '@/lib/auth'
import { formatDate, formatDateTime } from '@/lib/format'

function Item({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div>
      <dt className="text-xs uppercase tracking-wide text-muted-foreground">{label}</dt>
      <dd className="mt-0.5 text-sm font-medium">{children}</dd>
    </div>
  )
}

export function CaseDetailPage() {
  const { caseId = '' } = useParams()
  const { can } = useAuth()
  const { data: c, error, isLoading } = useQuery({ queryKey: ['case', caseId], queryFn: () => api.getCase(caseId) })
  const audit = useQuery({
    queryKey: ['case-audit', caseId],
    queryFn: () => api.caseAudit(caseId),
    enabled: can('audit:read'),
  })

  if (isLoading) return <p className="text-sm text-muted-foreground">Loading…</p>
  if (error || !c) {
    const notFound = error instanceof ApiError && error.status === 404
    return (
      <Alert variant="destructive">
        <AlertDescription>
          {notFound ? 'This IPO case does not exist.' : (error as Error)?.message}{' '}
          <Link className="underline" to="/cases">
            Back to cases
          </Link>
        </AlertDescription>
      </Alert>
    )
  }

  return (
    <>
      <PageHeader
        title={c.issuer_name}
        description={`${c.reference} · ${c.exchange} ${c.issue_type === 'sme' ? 'SME' : 'Mainboard'} IPO`}
        actions={
          <>
            <StatusBadge status={c.status} />
            <Badge variant="default">
              {c.as_of_locked && <Lock className="mr-1 h-3 w-3" />}As-of {formatDate(c.as_of_date)}
              {c.as_of_locked ? ' · locked' : ''}
            </Badge>
          </>
        }
      />
      <Card>
        <CardHeader>
          <CardTitle>Issue details</CardTitle>
        </CardHeader>
        <CardContent>
          <dl className="grid gap-4 sm:grid-cols-3">
            <Item label="Issue opens">{formatDate(c.issue_open_date)}</Item>
            <Item label="Issue closes">{formatDate(c.issue_close_date)}</Item>
            <Item label="Case version">{c.current_version}</Item>
            <Item label="Created by">{c.created_by_name}</Item>
            <Item label="Created">{formatDateTime(c.created_at)}</Item>
          </dl>
          {c.notes && <p className="mt-4 whitespace-pre-wrap text-sm text-muted-foreground">{c.notes}</p>}
        </CardContent>
      </Card>

      {can('audit:read') && (
        <Card className="mt-6">
          <CardHeader>
            <CardTitle>Audit trail</CardTitle>
          </CardHeader>
          <CardContent>
            <ul className="space-y-1 text-sm">
              {audit.data?.map((e) => (
                <li key={e.id} className="flex justify-between gap-4">
                  <span className="font-mono text-xs">{e.action}</span>
                  <span className="text-muted-foreground">{formatDateTime(e.created_at)}</span>
                </li>
              ))}
              {audit.data?.length === 0 && <li className="text-muted-foreground">No events.</li>}
            </ul>
          </CardContent>
        </Card>
      )}
    </>
  )
}
