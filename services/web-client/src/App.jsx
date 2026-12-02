import { useEffect, useState } from 'react'
import { AccountPanel, Overlay } from './Account.jsx'
import {
  api, freshAccount, getAccount, getSession, playWithAccount, saveSession, sessionIsValid, signInAsGuest,
} from './api.js'
import { useRoomSocket } from './useRoomSocket.js'

const MODE_KEY = 'punchline.mode'

function loadMode() {
  try {
    return JSON.parse(sessionStorage.getItem(MODE_KEY))
  } catch {
    return null
  }
}

export default function App() {
  const [session, setSession] = useState(() => (sessionIsValid(getSession()) ? getSession() : null))
  const [mode, setMode] = useState(() => (session ? loadMode() : null)) // {kind: 'host'|'play', code}

  const enter = (next, s) => {
    sessionStorage.setItem(MODE_KEY, JSON.stringify(next))
    setSession(s)
    setMode(next)
  }
  const exit = () => {
    sessionStorage.removeItem(MODE_KEY)
    saveSession(null)
    setSession(null)
    setMode(null)
  }

  if (!session || !mode) return <Home onEnter={enter} />
  return mode.kind === 'host'
    ? <HostView code={mode.code} session={session} onExit={exit} />
    : <PlayerView code={mode.code} session={session} onExit={exit} />
}

// ------------------------------------------------------------------ home

function Home({ onEnter }) {
  const params = new URLSearchParams(location.search)
  const [nickname, setNickname] = useState('')
  const [code, setCode] = useState((params.get('room') || '').toUpperCase())
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [account, setAccount] = useState(() => getAccount())
  const [overlay, setOverlay] = useState(null)   // null | {view: 'leaderboard' | 'games' | 'game', gameId}

  useEffect(() => { freshAccount().then(setAccount) }, [])

  // Signed in: play as the account (games are saved). Otherwise: a guest with a nickname.
  const sessionFor = async (fallbackName) => {
    if (account) {
      const fresh = await freshAccount()
      if (!fresh) {
        setAccount(null)
        throw new Error('Your sign-in expired. Sign in again, or play as a guest.')
      }
      return playWithAccount(fresh)
    }
    return signInAsGuest(fallbackName)
  }

  const run = async (fn) => {
    setError('')
    setBusy(true)
    try {
      await fn()
    } catch (e) {
      setError(e.message)
    } finally {
      setBusy(false)
    }
  }

  const join = () => run(async () => {
    const s = await sessionFor(nickname.trim())
    const c = code.trim().toUpperCase()
    await api.join(c)
    onEnter({ kind: 'play', code: c }, s)
  })

  const host = () => run(async () => {
    const s = await sessionFor(nickname.trim() || 'Host')
    const room = await api.createRoom({})
    onEnter({ kind: 'host', code: room.room_code }, s)
  })

  return (
    <main className="page home">
      <header className="home-header">
        <div>
          <h1 className="logo">Punchline</h1>
          <p className="tagline">Two answers. One prompt. Everyone votes.</p>
        </div>
        <button className="secondary leaderboard-btn" onClick={() => setOverlay({ view: 'leaderboard' })}>Leaderboard</button>
      </header>
      <div className="home-grid">
        <div className="card">
          {account
            ? <p className="playing-as">Playing as <strong>{account.username}</strong></p>
            : <label>Your name
                <input value={nickname} maxLength={16} placeholder="e.g. Sam" onChange={(e) => setNickname(e.target.value)} />
              </label>}
          <label>Room code
            <input value={code} maxLength={4} placeholder="ABCD" className="code-input"
                   onChange={(e) => setCode(e.target.value.toUpperCase().replace(/[^A-Z]/g, ''))} />
          </label>
          <button className="primary" disabled={busy || (!account && !nickname.trim()) || code.length !== 4} onClick={join}>
            Join game
          </button>
          <div className="divider">or</div>
          <button className="secondary" disabled={busy} onClick={host}>Host a new game on this screen</button>
          {error && <p className="error">{error}</p>}
        </div>
        <AccountPanel account={account} onChange={setAccount} onOpen={setOverlay} />
      </div>
      <Overlay overlay={overlay} account={account} onClose={() => setOverlay(null)} onOpen={setOverlay} />
    </main>
  )
}

// ------------------------------------------------------------------ shared pieces

function useNow(intervalMs = 250) {
  const [now, setNow] = useState(Date.now())
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), intervalMs)
    return () => clearInterval(t)
  }, [intervalMs])
  return now
}

function Countdown({ deadline, label }) {
  const now = useNow()
  if (!deadline) return null
  const left = Math.max(0, Math.ceil((new Date(deadline).getTime() - now) / 1000))
  const clock = <div className={`countdown ${left <= 5 ? 'urgent' : ''}`}>{left}</div>
  if (!label) return clock
  return (
    <div className="timer">
      <span className="timer-label">{label}</span>
      {clock}
    </div>
  )
}

// What the host's timer is counting down to in each timed phase.
function hostTimerLabel(state) {
  switch (state.phase) {
    case 'ANSWERING': return 'Time to answer'
    case 'VOTING': return 'Time to vote'
    case 'MATCHUP_RESULT': return 'Next up in'
    case 'ROUND_END': return state.round < state.rounds ? 'Next round in' : 'Final results in'
    default: return null
  }
}

function Leaderboard({ standings, title = 'Leaderboard', highlight }) {
  if (!standings?.length) return null
  return (
    <div className="leaderboard">
      <h3>{title}</h3>
      <ol>
        {standings.map((s) => (
          <li key={s.player_id} className={s.player_id === highlight ? 'me' : ''}>
            <span className="rank">{s.rank}</span>
            <span className="name">{s.nickname}{s.is_ai && <span className="bot">BOT</span>}</span>
            <span className="score">{s.score.toLocaleString()}</span>
          </li>
        ))}
      </ol>
    </div>
  )
}

function ResultCard({ result, big }) {
  if (!result) return <p className="muted">Counting votes...</p>
  const { votes = {}, points = {}, nicknames = {}, status, sweep, answers } = result
  if (status === 'void') return <p className="muted">Nobody answered that one.</p>
  return (
    <div className={`result ${big ? 'big' : ''}`}>
      {result.prompt_text && <p className="prompt">{result.prompt_text}</p>}
      {status === 'forfeit' && <p className="muted">Only one answer came in, so it wins the whole pot.</p>}
      <div className="answers">
        {['A', 'B'].map((slot) => (
          <div key={slot} className={`answer-card ${points[slot] > points[slot === 'A' ? 'B' : 'A'] ? 'winner' : ''}`}>
            {answers?.[slot] && <p className="answer-text">{answers[slot]}</p>}
            <p className="author">{nicknames[slot] || '?'}</p>
            <p className="votes">{votes[slot] ?? 0} vote{votes[slot] === 1 ? '' : 's'}</p>
            <p className="points">+{(points[slot] ?? 0).toLocaleString()}</p>
          </div>
        ))}
      </div>
      {sweep && <p className="sweep">CLEAN SWEEP!</p>}
    </div>
  )
}

function Status({ state, onExit }) {
  return (
    <div className="status-bar">
      <span className={`dot ${state.connected ? 'on' : ''}`} />
      <span>{state.connected ? 'Live' : state.closedReason || 'Reconnecting...'}</span>
      <button className="link" onClick={onExit}>Leave</button>
    </div>
  )
}

// ------------------------------------------------------------------ host screen (projector)

function HostView({ code, session, onExit }) {
  const [state] = useRoomSocket(code, session.token, 'host')
  const [error, setError] = useState('')
  const act = async (fn) => {
    setError('')
    try {
      await fn()
    } catch (e) {
      setError(e.message)
    }
  }
  const players = state.players.filter((p) => !p.left)
  const leave = async () => {
    if (['LOBBY', 'GAME_OVER'].includes(state.phase)) {
      if (!window.confirm('Close this room for everyone?')) return
      try { await api.close(code) } catch { /* already closed */ }
    }
    onExit()
  }
  const joinUrl = `${location.origin}/?room=${code}`
  const { phase } = state

  return (
    <main className="page host">
      <Status state={state} onExit={leave} />
      <header className="host-header">
        <div>
          <div className="muted">Join at <strong>{location.host}</strong> with code</div>
          <div className="room-code">{code}</div>
        </div>
        {phase !== 'LOBBY' && phase !== 'GAME_OVER' && (
          <div className="round-info">Round {state.round} of {state.rounds}{state.multiplier > 1 && ' - double points!'}</div>
        )}
        <Countdown deadline={hostTimerLabel(state) ? state.deadline : null} label={hostTimerLabel(state)} />
      </header>

      {phase === 'LOBBY' && (
        <section className="card">
          <h2>{players.length} player{players.length === 1 ? '' : 's'} in the room
            {state.audienceCount > 0 && <span className="muted"> + {state.audienceCount} in the audience</span>}</h2>
          <ul className="player-chips">
            {players.map((p) => (
              <li key={p.id}>{p.nickname}{p.is_ai && <span className="bot">BOT</span>}
                <button className="link" title="Remove" onClick={() => act(() => api.kick(code, p.id))}>x</button>
              </li>
            ))}
          </ul>
          <div className="settings-row">
            <label>Rounds
              <select value={state.settings.rounds ?? 3}
                      onChange={(e) => act(() => api.updateSettings(code, { rounds: Number(e.target.value) }))}>
                {[1, 2, 3, 4, 5].map((n) => <option key={n} value={n}>{n}</option>)}
              </select>
            </label>
            <label>AI players
              <select value={state.settings.ai_fill ?? 'off'}
                      onChange={(e) => act(() => api.updateSettings(code, { ai_fill: e.target.value }))}>
                <option value="off">Off</option>
                <option value="minimum">Fill to 3 players</option>
                <option value="full">Fill to 8 players</option>
              </select>
            </label>
            <label className="check">
              <input type="checkbox" checked={!!state.settings.family_friendly}
                     onChange={(e) => act(() => api.updateSettings(code, { family_friendly: e.target.checked }))} />
              Family friendly
            </label>
          </div>
          <div className="actions">
            <button className="secondary" onClick={() => act(() => api.addAi(code))}>Add an AI player</button>
            <button className="primary" onClick={() => act(() => api.start(code))}>Start game</button>
          </div>
          <p className="muted small">Players join at {joinUrl}. Up to 8 players; everyone after that joins the audience and votes.</p>
        </section>
      )}

      {(phase === 'STARTING' || phase === 'ANSWERING') && (
        <section className="card center">
          <h2>Answer the prompts on your phones!</h2>
          <Progress value={state.answerProgress.answered} total={state.answerProgress.total} label="answers in" />
        </section>
      )}

      {phase === 'ANSWERS_IN' && <section className="card center"><h2>All answers are in. Get ready to vote!</h2></section>}

      {phase === 'VOTING' && state.voting && (
        <section className="card center">
          <p className="muted">Matchup {state.voting.index + 1} of {state.voting.count}</p>
          <p className="prompt big">{state.voting.prompt_text}</p>
          <div className="answers">
            {['A', 'B'].map((slot) => (
              <div key={slot} className="answer-card"><p className="answer-text">{state.voting.answers[slot]}</p></div>
            ))}
          </div>
          <Progress value={state.voteProgress.voted} total={state.voteProgress.eligible} label="votes" />
        </section>
      )}

      {phase === 'TALLYING' && <section className="card center"><h2>Counting votes...</h2></section>}

      {phase === 'MATCHUP_RESULT' && (
        <section className="card center">
          <ResultCard result={state.result ? { ...state.result, answers: state.voting?.answers } : null} big />
        </section>
      )}

      {phase === 'ROUND_END' && <section className="card"><Leaderboard standings={state.standings} title={`After round ${state.round}`} /></section>}

      {phase === 'GAME_OVER' && (
        <section className="card center">
          <h2>Game over!</h2>
          <Leaderboard standings={state.standings} title="Final standings" />
          <button className="primary" onClick={() => act(() => api.rematch(code))}>Rematch</button>
        </section>
      )}

      {phase === 'CLOSED' && <section className="card center"><h2>This room has closed.</h2></section>}

      {!['LOBBY', 'GAME_OVER', 'TALLYING', 'CLOSED'].includes(phase) && (
        <div className="actions"><button className="secondary" onClick={() => act(() => api.skip(code))}>Skip timer</button></div>
      )}
      {error && <p className="error">{error}</p>}
    </main>
  )
}

function Progress({ value, total, label }) {
  const pct = total ? Math.round((value / total) * 100) : 0
  return (
    <div className="progress">
      <div className="bar"><div style={{ width: `${pct}%` }} /></div>
      <p>{value} of {total} {label}</p>
    </div>
  )
}

// ------------------------------------------------------------------ phone (players and audience)

function PlayerView({ code, session, onExit }) {
  const [state, dispatch] = useRoomSocket(code, session.token, 'player')
  const { phase, role } = state
  const meId = state.me?.id
  const leave = async () => {
    try { await api.leave(code) } catch { /* not in the room any more */ }
    onExit()
  }

  return (
    <main className="page phone">
      <Status state={state} onExit={leave} />
      <header className="phone-header">
        <span className="room-tag">{code}</span>
        <span>{state.me?.nickname || session.nickname}{role === 'audience' && <span className="badge">audience</span>}</span>
        <Countdown deadline={['ANSWERING', 'VOTING'].includes(phase) ? state.deadline : null} />
      </header>

      {phase === 'CONNECTING' && <p className="muted center">Connecting...</p>}
      {phase === 'LOBBY' && (
        <section className="card center">
          <h2>You're in!</h2>
          <p className="muted">{role === 'audience' ? 'You are in the audience: you will vote on every matchup.' : 'Watch the big screen. The host will start the game soon.'}</p>
        </section>
      )}
      {(phase === 'STARTING' || phase === 'ANSWERING') && (
        role === 'player'
          ? <AnswerForm code={code} state={state} dispatch={dispatch} />
          : <section className="card center"><h2>Players are writing answers...</h2><p className="muted">Get ready to vote.</p></section>
      )}
      {phase === 'ANSWERS_IN' && <section className="card center"><h2>Answers are in!</h2><p className="muted">Voting starts now.</p></section>}
      {phase === 'VOTING' && state.voting && <VoteForm code={code} state={state} dispatch={dispatch} />}
      {phase === 'TALLYING' && <section className="card center"><h2>Counting votes...</h2></section>}
      {phase === 'MATCHUP_RESULT' && (
        <section className="card center"><ResultCard result={state.result ? { ...state.result, answers: state.voting?.answers } : null} /></section>
      )}
      {(phase === 'ROUND_END' || phase === 'GAME_OVER') && (
        <section className="card">
          {phase === 'GAME_OVER' && <h2 className="center">Game over!</h2>}
          <Leaderboard standings={state.standings} highlight={meId} title={phase === 'GAME_OVER' ? 'Final standings' : `After round ${state.round}`} />
        </section>
      )}
      {phase === 'CLOSED' && <section className="card center"><h2>This room has closed.</h2></section>}
      {phase === 'REMOVED' && (
        <section className="card center">
          <h2>You were removed from this room</h2>
          <p className="muted">The host removed you, so you can't rejoin this room. You can join or host another game.</p>
          <button className="primary" onClick={onExit}>Back to the home screen</button>
        </section>
      )}
    </main>
  )
}

function AnswerForm({ code, state, dispatch }) {
  const [drafts, setDrafts] = useState({})
  const [errors, setErrors] = useState({})
  const pending = state.myPrompts.filter((p) => !p.answered && !state.answered[p.matchup_id])

  const submit = async (p) => {
    const text = (drafts[p.matchup_id] || '').trim()
    if (!text) return
    try {
      await api.answer(code, p.matchup_id, text)
      dispatch({ type: 'local', patch: { answered: { ...state.answered, [p.matchup_id]: true } } })
    } catch (e) {
      if (e.code === 'ALREADY_ANSWERED') dispatch({ type: 'local', patch: { answered: { ...state.answered, [p.matchup_id]: true } } })
      setErrors({ ...errors, [p.matchup_id]: e.message })
    }
  }

  if (!state.myPrompts.length) return <section className="card center"><p className="muted">Getting your prompts...</p></section>
  if (!pending.length) return <section className="card center"><h2>Done!</h2><p className="muted">Waiting for everyone else.</p></section>
  const p = pending[0]
  return (
    <section className="card">
      <p className="muted small">Prompt {state.myPrompts.length - pending.length + 1} of {state.myPrompts.length}</p>
      <p className="prompt">{p.prompt_text}</p>
      <textarea maxLength={80} rows={3} autoFocus value={drafts[p.matchup_id] || ''} placeholder="Your funniest answer"
                onChange={(e) => setDrafts({ ...drafts, [p.matchup_id]: e.target.value })}
                onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); submit(p) } }} />
      <div className="row">
        <span className="muted small">{(drafts[p.matchup_id] || '').length}/80</span>
        <button className="primary" disabled={!(drafts[p.matchup_id] || '').trim()} onClick={() => submit(p)}>Submit</button>
      </div>
      {errors[p.matchup_id] && <p className="error">{errors[p.matchup_id]}</p>}
    </section>
  )
}

function VoteForm({ code, state, dispatch }) {
  const [error, setError] = useState('')
  const v = state.voting
  const vote = async (slot) => {
    setError('')
    try {
      await api.vote(code, v.matchup_id, slot)
      dispatch({ type: 'local', patch: { myVote: slot } })
    } catch (e) {
      if (e.code === 'ALREADY_VOTED') dispatch({ type: 'local', patch: { myVote: slot } })
      else setError(e.message)
    }
  }
  return (
    <section className="card">
      <p className="prompt">{v.prompt_text}</p>
      {!v.can_vote && <p className="muted center">This one is yours. Sit back and watch!</p>}
      <div className="vote-buttons">
        {['A', 'B'].map((slot) => (
          <button key={slot} className={`vote ${state.myVote === slot ? 'chosen' : ''}`}
                  disabled={!v.can_vote || !!state.myVote} onClick={() => vote(slot)}>
            {v.answers[slot]}
          </button>
        ))}
      </div>
      {state.myVote && <p className="muted center">Vote in!</p>}
      {error && <p className="error">{error}</p>}
    </section>
  )
}
