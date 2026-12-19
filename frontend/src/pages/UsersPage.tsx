import { useQuery } from '@tanstack/react-query'
import { PageHeader } from '@/components/layout/PageHeader'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Card } from '@/components/ui/card'
import { api } from '@/lib/api'
import { formatDateTime } from '@/lib/format'

export function UsersPage() {
  const { data, error } = useQuery({ queryKey: ['users'], queryFn: api.listUsers })
  return (
    <>
      <PageHeader title="Users" description="Roles are enforced by the API." />
      {error && (
        <Alert variant="destructive">
          <AlertDescription>{(error as Error).message}</AlertDescription>
        </Alert>
      )}
      <Card className="overflow-hidden">
        <table className="w-full text-sm">
          <thead className="bg-muted text-left text-xs uppercase tracking-wide text-muted-foreground">
            <tr>
              <th className="px-4 py-2.5">Name</th>
              <th className="px-4 py-2.5">Email</th>
              <th className="px-4 py-2.5">Role</th>
              <th className="px-4 py-2.5">Status</th>
              <th className="px-4 py-2.5">Last login</th>
            </tr>
          </thead>
          <tbody>
            {data?.map((u) => (
              <tr key={u.id} className="border-t">
                <td className="px-4 py-3 font-medium">{u.full_name}</td>
                <td className="px-4 py-3 text-muted-foreground">{u.email}</td>
                <td className="px-4 py-3">
                  <Badge variant="outline">{u.role}</Badge>
                </td>
                <td className="px-4 py-3">{u.is_active ? 'Active' : 'Inactive'}</td>
                <td className="px-4 py-3 text-muted-foreground">{u.last_login_at ? formatDateTime(u.last_login_at) : 'Never'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Card>
    </>
  )
}
