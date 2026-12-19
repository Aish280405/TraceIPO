import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useState, type FormEvent } from 'react'
import { useNavigate } from 'react-router-dom'
import { PageHeader } from '@/components/layout/PageHeader'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Card, CardContent } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { api, ApiError } from '@/lib/api'
import type { IssueType } from '@/lib/types'

function Field({ id, label, error, children }: { id: string; label: string; error?: string; children: React.ReactNode }) {
  return (
    <div className="space-y-1.5">
      <Label htmlFor={id}>{label}</Label>
      {children}
      {error && (
        <p className="text-xs text-destructive" role="alert">
          {error}
        </p>
      )}
    </div>
  )
}

export function NewCasePage() {
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const [issuer, setIssuer] = useState('')
  const [issueType, setIssueType] = useState<IssueType>('mainboard')
  const [exchange, setExchange] = useState('NSE')
  const [asOf, setAsOf] = useState('')
  const [open, setOpen] = useState('')
  const [close, setClose] = useState('')
  const [notes, setNotes] = useState('')

  const create = useMutation({
    mutationFn: api.createCase,
    onSuccess: (c) => {
      void queryClient.invalidateQueries({ queryKey: ['cases'] })
      navigate(`/cases/${c.id}`)
    },
  })
  const err = create.error instanceof ApiError ? create.error : null
  const fields = err?.fieldErrors ?? {}

  function onSubmit(e: FormEvent) {
    e.preventDefault()
    create.mutate({
      issuer_name: issuer,
      issue_type: issueType,
      exchange,
      as_of_date: asOf,
      issue_open_date: open || null,
      issue_close_date: close || null,
      notes: notes || null,
    })
  }

  return (
    <>
      <PageHeader title="New IPO case" description="The as-of date decides which documents and prices the case may use." />
      <Card className="max-w-2xl">
        <CardContent className="pt-5">
          <form onSubmit={onSubmit} className="space-y-4">
            {err && !Object.keys(fields).length && (
              <Alert variant="destructive">
                <AlertDescription>{err.message}</AlertDescription>
              </Alert>
            )}
            <Field id="issuer" label="Issuer name" error={fields.issuer_name}>
              <Input id="issuer" required minLength={2} value={issuer} onChange={(e) => setIssuer(e.target.value)} />
            </Field>
            <div className="grid gap-4 sm:grid-cols-2">
              <Field id="issue-type" label="Issue type">
                <select
                  id="issue-type"
                  className="flex h-9 w-full rounded-md border border-input bg-card px-3 text-sm"
                  value={issueType}
                  onChange={(e) => setIssueType(e.target.value as IssueType)}
                >
                  <option value="mainboard">Mainboard</option>
                  <option value="sme">SME</option>
                </select>
              </Field>
              <Field id="exchange" label="Exchange" error={fields.exchange}>
                <Input id="exchange" required value={exchange} onChange={(e) => setExchange(e.target.value)} />
              </Field>
            </div>
            <div className="grid gap-4 sm:grid-cols-3">
              <Field id="as-of" label="As-of date" error={fields.as_of_date}>
                <Input id="as-of" type="date" required value={asOf} onChange={(e) => setAsOf(e.target.value)} />
              </Field>
              <Field id="open" label="Issue opens" error={fields.issue_open_date}>
                <Input id="open" type="date" value={open} onChange={(e) => setOpen(e.target.value)} />
              </Field>
              <Field id="close" label="Issue closes" error={fields.issue_close_date}>
                <Input id="close" type="date" value={close} onChange={(e) => setClose(e.target.value)} />
              </Field>
            </div>
            <Field id="notes" label="Notes" error={fields.notes}>
              <textarea
                id="notes"
                rows={3}
                className="flex w-full rounded-md border border-input bg-card px-3 py-2 text-sm"
                value={notes}
                onChange={(e) => setNotes(e.target.value)}
              />
            </Field>
            <div className="flex gap-2">
              <Button type="submit" disabled={create.isPending || !issuer || !asOf}>
                {create.isPending ? 'Creating…' : 'Create case'}
              </Button>
              <Button type="button" variant="outline" onClick={() => navigate('/cases')}>
                Cancel
              </Button>
            </div>
          </form>
        </CardContent>
      </Card>
    </>
  )
}
