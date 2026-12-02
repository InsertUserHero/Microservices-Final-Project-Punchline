import { useEffect, useState } from 'react'
import { accountApi, freshAccount, loginAccount, registerAccount, signOutAccount } from './api.js'

// ------------------------------------------------------------------ account panel (home screen side)

export function AccountPanel({ account, onChange, onOpen }) {
  const [mode, setMode] = useState('signin') // signin | register
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  if (account) {
    return (
      <aside className="card account">
        <h3>Your account</h3>
        <p>Signed in as <strong>{account.username}</strong>. Games you join or host count towards your history and the leaderboard.</p>
        <button className="secondary" onClick={() => onOpen({ view: 'games' })}>My previous games</button>
        <button className="link signout" onClick={() => { signOutAccount(); onChange(null) }}>Sign out</button>
      </aside>
    )
  }

  const submit = async (e) => {
    e.preventDefault()
    setError('')
    setBusy(true)
    try {
      const fn = mode === 'signin' ? loginAccount : registerAccount
      onChange(await fn(username.trim(), password))
      setPassword('')
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <aside className="card account">
      <div className="tabs">
        <button className={mode === 'signin' ? 'active' : ''} onClick={() => setMode('signin')}>Sign in</button>
        <button className={mode === 'register' ? 'active' : ''} onClick={() => setMode('register')}>Create account</button>
      </div>
      <p className="muted small">Optional. With an account your games are saved and you appear on the leaderboard.</p>
      <form onSubmit={submit}>
        <label>Username
          <input value={username} maxLength={20} autoComplete="username"
                 onChange={(e) => setUsername(e.target.value.replace(/[^A-Za-z0-9_]/g, ''))} />
        </label>
        <label>Password
          <input type="password" value={password} autoComplete={mode === 'signin' ? 'current-password' : 'new-password'}
                 onChange={(e) => setPassword(e.target.value)} />
        </label>
        {mode === 'register' && <p className="muted small">3 to 20 letters, numbers or _; password at least 8 characters.</p>}
        <button className="primary" type="submit" disabled={busy || username.length < 3 || password.length < 8}>
          {mode === 'signin' ? 'Sign in' : 'Create account'}
        </button>
      </form>
      {error && <p className="error">{error}</p>}
    </aside>
  )
}

// ------------------------------------------------------------------ overlays

export function Overlay({ overlay, account, onClose, onOpen }) {
  if (!overlay) return null
  let title = 'Leaderboard'
  let body = <LeaderboardView />
  if (overlay.view === 'games') {
    title = 'My previous games'
    body = <MyGames onPick={(gameId) => onOpen({ view: 'game', gameId })} />
  } else if (overlay.view === 'game') {
    title = 'Game details'
    body = <GameDetail gameId={overlay.gameId} me={account?.userId} onBack={() => onOpen({ view: 'games' })} />
  }
  return (
    <div className="overlay" onClick={onClose}>
      <div className="card modal" onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <h2>{title}</h2>
          <button className="link" onClick={onClose}>Close</button>
        </div>
        {body}
      </div>
    </div>
  )
}

function useLoad(load, deps) {
  const [state, setState] = useState({ loading: true, data: null, error: '' })
  useEffect(() => {
    let live = true
    setState({ loading: true, data: null, error: '' })
    load().then((data) => live && setState({ loading: false, data, error: '' }))
      .catch((e) => live && setState({ loading: false, data: null, error: e.message }))
    return () => { live = false }
  }, deps) // eslint-disable-line react-hooks/exhaustive-deps
  return state
}

function LeaderboardView() {
  const { loading, data, error } = useLoad(() => accountApi.leaderboard(), [])
  if (loading) return <p className="muted">Loading...</p>
  if (error) return <p className="error">{error}</p>
  if (!data.players.length) return <p className="muted">No account holders have finished a game yet.</p>
  return (
    <>
      <p className="muted small">Players with accounts, across every game they have played.</p>
      <table className="board">
        <thead><tr><th>#</th><th>Player</th><th>Total score</th><th>Games</th><th>Wins</th></tr></thead>
        <tbody>
          {data.players.map((p) => (
            <tr key={p.player_id}>
              <td className="rank">{p.rank}</td>
              <td>{p.nickname}</td>
              <td className="num">{p.total_points.toLocaleString()}</td>
              <td className="num">{p.games_played}</td>
              <td className="num">{p.wins}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </>
  )
}

function when(iso) {
  return new Date(iso).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' })
}

function MyGames({ onPick }) {
  const { loading, data, error } = useLoad(async () => {
    const account = await freshAccount()
    if (!account) throw new Error('Sign in again to see your games.')
    return { account, ...(await accountApi.myGames(account)) }
  }, [])
  if (loading) return <p className="muted">Loading...</p>
  if (error) return <p className="error">{error}</p>
  if (!data.games.length) return <p className="muted">No finished games yet. Sign in before you join, and your games appear here.</p>
  return (
    <ul className="game-list">
      {data.games.map((g) => {
        const me = g.standings.find((s) => s.player_id === data.account.userId)
        const winners = g.standings.filter((s) => s.rank === 1).map((s) => s.nickname).join(', ')
        return (
          <li key={g.game_id}>
            <button className="game-row" onClick={() => onPick(g.game_id)}>
              <span className="when">{when(g.ended_at)}</span>
              <span>Room {g.room_code} - {g.players.length} players</span>
              <span>{me ? `You: ${me.score.toLocaleString()} (#${me.rank})` : ''}</span>
              <span className="muted small">Won by {winners || '-'}</span>
            </button>
          </li>
        )
      })}
    </ul>
  )
}

function GameDetail({ gameId, me, onBack }) {
  const { loading, data, error } = useLoad(async () => {
    const account = await freshAccount()
    if (!account) throw new Error('Sign in again to see this game.')
    return accountApi.game(account, gameId)
  }, [gameId])
  if (loading) return <p className="muted">Loading...</p>
  if (error) return <p className="error">{error}</p>
  const rounds = [...new Set((data.matchups || []).map((m) => m.round))]
  return (
    <div className="game-detail">
      <button className="link" onClick={onBack}>Back to my games</button>
      <p className="muted small">{when(data.ended_at)} - room {data.room_code} - {data.rounds} round{data.rounds === 1 ? "" : "s"}</p>
      <h3>Final standings</h3>
      <ol className="standings">
        {data.standings.map((s) => (
          <li key={s.player_id} className={s.player_id === me ? 'me' : ''}>
            <span className="rank">{s.rank}</span><span>{s.nickname}{s.is_ai && <span className="bot">BOT</span>}</span>
            <span className="num">{s.score.toLocaleString()}</span>
          </li>
        ))}
      </ol>
      {!data.matchups?.length && <p className="muted">Prompts and answers were not recorded for this game (it finished before history was added).</p>}
      {rounds.map((r) => (
        <section key={r}>
          <h3>Round {r}{r === data.rounds && data.rounds > 1 ? ' (double points)' : ''}</h3>
          {data.matchups.filter((m) => m.round === r).map((m, i) => (
            <div key={i} className="history-matchup">
              <p className="prompt">{m.prompt_text}</p>
              {m.status === 'void' && <p className="muted small">Nobody answered.</p>}
              <div className="answers">
                {['A', 'B'].map((slot) => {
                  const other = slot === 'A' ? 'B' : 'A'
                  return (
                    <div key={slot} className={`answer-card ${m.points[slot] > m.points[other] ? 'winner' : ''} ${m.authors[slot] === me ? 'mine' : ''}`}>
                      <p className="answer-text">{m.answers[slot] || <em className="muted">no answer</em>}</p>
                      <p className="author">{m.nicknames[slot]}{m.authors[slot] === me ? ' (you)' : ''}</p>
                      <p className="votes">{m.votes[slot]} vote{m.votes[slot] === 1 ? '' : 's'} - <span className="points">+{m.points[slot].toLocaleString()}</span></p>
                    </div>
                  )
                })}
              </div>
              {m.sweep && <p className="sweep small">Clean sweep</p>}
            </div>
          ))}
        </section>
      ))}
    </div>
  )
}
