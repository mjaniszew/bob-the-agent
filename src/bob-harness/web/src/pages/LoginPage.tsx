import { useEffect, useState, type FormEvent } from 'react'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { ApiError, apiGet, apiPost } from '@/lib/api'

const MESSAGES: Record<number, string> = {
  401: 'invalid username or password',
  429: 'too many attempts, wait a minute',
  503: 'web UI login is not configured',
}

function errorText(err: unknown): string {
  if (err instanceof ApiError) return MESSAGES[err.status] ?? `login failed (${err.detail})`
  return 'could not reach the gateway — try again'
}

/** Public sign-in page (task-25 login API; theme applies, no theme switch). */
export function LoginPage() {
  const [configured, setConfigured] = useState<boolean | null>(null)
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    let alive = true
    apiGet<{ configured: boolean }>('/api/login/status', { redirectOn401: false })
      .then((status) => alive && setConfigured(status.configured))
      .catch(() => alive && setConfigured(null)) // unknown: keep the form usable
    return () => {
      alive = false
    }
  }, [])

  async function submit(event: FormEvent) {
    event.preventDefault()
    setBusy(true)
    setError('')
    try {
      await apiPost('/api/login', { username, password }, { redirectOn401: false })
      location.assign('/')
    } catch (err) {
      setError(errorText(err))
      setPassword('')
      setBusy(false)
    }
  }

  const disabled = configured === false

  return (
    <main
      data-testid="login-page"
      className="flex min-h-svh items-center justify-center bg-background p-6 text-foreground"
    >
      <Card className="w-full max-w-sm">
        <CardHeader className="gap-3">
          <div
            data-testid="login-brand"
            className="font-heading text-xl leading-[0.95] font-extrabold tracking-wide uppercase"
          >
            BOB
            <br />
            HARNESS
          </div>
          <p className="text-sm text-muted-foreground">Sign in to the dashboard.</p>
        </CardHeader>
        <CardContent>
          {disabled && (
            <p
              data-testid="login-unconfigured"
              role="status"
              className="mb-4 rounded-md border border-status-warn/40 bg-status-warn/10 px-3 py-2 text-sm"
            >
              Web UI login is not configured — set <code className="font-mono">BOB_HARNESS_UI_PASSWORD</code>{' '}
              and restart the agent.
            </p>
          )}
          <form onSubmit={submit} className="grid gap-4" noValidate>
            <div className="grid gap-1.5">
              <label htmlFor="username" className="text-xs font-medium tracking-wide text-muted-foreground uppercase">
                Username
              </label>
              <Input
                id="username"
                name="username"
                autoComplete="username"
                autoFocus
                value={username}
                disabled={disabled}
                onChange={(e) => setUsername(e.target.value)}
              />
            </div>
            <div className="grid gap-1.5">
              <label htmlFor="password" className="text-xs font-medium tracking-wide text-muted-foreground uppercase">
                Password
              </label>
              <Input
                id="password"
                name="password"
                type="password"
                autoComplete="current-password"
                value={password}
                disabled={disabled}
                onChange={(e) => setPassword(e.target.value)}
              />
            </div>
            {error && (
              <p data-testid="login-error" role="alert" className="text-sm text-status-error">
                {error}
              </p>
            )}
            <Button id="login-submit" type="submit" disabled={disabled || busy}>
              Sign in
            </Button>
          </form>
        </CardContent>
      </Card>
    </main>
  )
}
