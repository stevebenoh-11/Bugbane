import { useState, type FormEvent } from 'react'
import { Navigate, useLocation } from 'react-router'
import { ApiError } from '../api/client'
import { useAuth } from '../auth/auth'

function loginErrorMessage(e: unknown): string {
  if (e instanceof ApiError) {
    if (e.status === 401) return 'Wrong username or password.'
    if (e.status === 429) return 'Too many attempts. Wait a minute and try again.'
    if (e.status === 0 || e.status >= 500) return `Sentinel brain unavailable (${e.message}).`
    return e.message
  }
  return 'Cannot reach the Sentinel brain.'
}

export default function LoginPage() {
  const { user, login } = useAuth()
  const location = useLocation()
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [isSubmitting, setIsSubmitting] = useState(false)

  const from = (location.state as { from?: string } | null)?.from ?? '/'
  if (user) return <Navigate to={from === '/login' ? '/' : from} replace />

  const handleSubmit = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault()
    if (!username.trim() || !password) {
      setError('Enter a username and a password.')
      return
    }
    setIsSubmitting(true)
    setError(null)
    try {
      await login(username.trim(), password)
    } catch (err) {
      setError(loginErrorMessage(err))
      setIsSubmitting(false)
    }
  }

  return (
    <div className="login-wrap">
      <form className="login-card" onSubmit={(e) => void handleSubmit(e)} aria-label="Sign in">
        <div className="brand" style={{ border: 'none', padding: 0, height: 'auto' }}>
          <span className="brand-mark" aria-hidden="true" />
          SENTINEL
        </div>
        <p className="muted small">Self-healing operations console. Sign in to continue.</p>
        <label className="field">
          Username
          <input
            name="username"
            autoComplete="username"
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            autoFocus
          />
        </label>
        <label className="field">
          Password
          <input
            name="password"
            type="password"
            autoComplete="current-password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
        </label>
        <div className="field-error" role="alert">
          {error}
        </div>
        <button type="submit" className="btn btn-primary" disabled={isSubmitting}>
          {isSubmitting ? 'Signing in…' : 'Sign in'}
        </button>
      </form>
    </div>
  )
}
