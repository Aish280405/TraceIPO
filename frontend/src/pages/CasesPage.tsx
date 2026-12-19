import { useQuery } from '@tanstack/react-query'
import { Plus } from 'lucide-react'
import { useState } from 'react'
import { Link } from 'react-router-dom'
import { PageHeader } from '@/components/layout/PageHeader'
import { StatusBadge } from '@/components/StatusBadge'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { api } from '@/lib/api'
import { useAuth } from '@/lib/auth'
import { formatDate } from '@/lib/format'

const PAGE = 25

export function CasesPage() {
  const { can } = useAuth()
  const [q, setQ] = useState('')
  const [offset, setOffset] = useState(0)
  const { data, error, isLoading } = useQuery({
    queryKey: ['cases', q, offset],
    queryFn: () => api.listCases({ q, offset, limit: PAGE }),
  })

  return (
    <>
      <PageHeader
        title="IPO cases"
        description="Each case locks an as-of date so later data cannot leak into the note."
        actions={
          can('case:create') && (
            <Button asChild>
              <Link to="/cases/new">
                <Plus className="h-4 w-4" /> New case
              </Link>
            </Button>
          )
        }
      />
      <div className="mb-4 max-w-sm">
        <Input
          aria-label="Search cases"
          placeholder="Search issuer or reference"
          value={q}
          onChange={(e) => {
            setQ(e.target.value)
            setOffset(0)
          }}
        />
      </div>
      {error && (
        <Alert variant="destructive">
          <AlertDescription>{(error as Error).message}</AlertDescription>
        </Alert>
      )}
      <Card className="overflow-hidden">
        <table className="w-full text-sm">
          <thead className="bg-muted text-left text-xs uppercase tracking-wide text-muted-foreground">
            <tr>
              <th className="px-4 py-2.5">Issuer</th>
              <th className="px-4 py-2.5">Reference</th>
              <th className="px-4 py-2.5">As-of</th>
              <th className="px-4 py-2.5">Status</th>
              <th className="px-4 py-2.5">Created by</th>
            </tr>
          </thead>
          <tbody>
            {isLoading && (
              <tr>
                <td className="px-4 py-6 text-muted-foreground" colSpan={5}>
                  Loading…
                </td>
              </tr>
            )}
            {data?.items.map((c) => (
              <tr key={c.id} className="border-t hover:bg-accent/40">
                <td className="px-4 py-3 font-medium">
                  <Link className="text-primary hover:underline" to={`/cases/${c.id}`}>
                    {c.issuer_name}
                  </Link>
                </td>
                <td className="px-4 py-3 text-muted-foreground">{c.reference}</td>
                <td className="px-4 py-3">{formatDate(c.as_of_date)}</td>
                <td className="px-4 py-3">
                  <StatusBadge status={c.status} />
                </td>
                <td className="px-4 py-3 text-muted-foreground">{c.created_by_name}</td>
              </tr>
            ))}
            {data && data.items.length === 0 && (
              <tr>
                <td className="px-4 py-8 text-center text-muted-foreground" colSpan={5}>
                  No cases yet.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </Card>
      {data && data.total > PAGE && (
        <div className="mt-4 flex items-center justify-between text-sm text-muted-foreground">
          <span>
            {offset + 1}–{Math.min(offset + PAGE, data.total)} of {data.total}
          </span>
          <div className="flex gap-2">
            <Button variant="outline" size="sm" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>
              Previous
            </Button>
            <Button variant="outline" size="sm" disabled={offset + PAGE >= data.total} onClick={() => setOffset(offset + PAGE)}>
              Next
            </Button>
          </div>
        </div>
      )}
    </>
  )
}
