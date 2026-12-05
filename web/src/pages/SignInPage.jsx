// Token mode (D-037 item 4): paste a token once; it is kept in this browser until "sign out".
// Google mode (D-057): one button; Google says who you are, and only invited addresses get in.
import { useState } from 'react'
import { useKb } from '@/store/kb'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { ErrorAlert, Section } from '@/components/kb'

function GoogleSignIn() {
  const next = location.pathname + location.search + location.hash
  return (
    <div className="mx-auto max-w-md">
      <Section title="Sign in">
        <div className="space-y-3">
          <p className="text-sm text-muted-foreground">
            This memory is invite-only. Sign in with the Google account your invite was sent to.
          </p>
          <Button asChild data-testid="google-signin">
            <a href={`/auth/google/start?next=${encodeURIComponent(next)}`}>Sign in with Google</a>
          </Button>
        </div>
      </Section>
    </div>
  )
}

export default function SignInPage() {
  const { health } = useKb()
  return health?.auth === 'google' ? <GoogleSignIn /> : <TokenSignIn />
}

function TokenSignIn() {
  const { signIn, signInError } = useKb()
  const [token, setTokenText] = useState('')
  const [busy, setBusy] = useState(false)
  const submit = async (e) => {
    e.preventDefault()
    setBusy(true)
    await signIn(token)
    setBusy(false)
  }
  return (
    <div className="mx-auto max-w-md">
      <Section title="Sign in">
        <form onSubmit={submit} className="space-y-3">
          <p className="text-sm text-muted-foreground">
            This memory needs an access token. Paste yours; it is kept in this browser until you sign out.
            Tokens are made with <code className="whitespace-nowrap font-mono">kb tokens create</code>.
          </p>
          <Input type="password" autoFocus value={token} onChange={(e) => setTokenText(e.target.value)}
            placeholder="access token" data-testid="token" />
          <ErrorAlert error={signInError} />
          <Button type="submit" disabled={!token.trim() || busy}>Sign in</Button>
        </form>
      </Section>
    </div>
  )
}
