import { Link } from 'react-router-dom'

export function ForbiddenPage() {
  return (
    <div className="mx-auto mt-24 max-w-md text-center">
      <h1 className="text-xl font-semibold">Access denied</h1>
      <p className="mt-2 text-sm text-muted-foreground">Your role does not allow you to open this page.</p>
      <Link className="mt-4 inline-block text-sm text-primary underline" to="/cases">
        Back to IPO cases
      </Link>
    </div>
  )
}
