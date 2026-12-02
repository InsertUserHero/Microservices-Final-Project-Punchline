import { useEffect, useReducer, useRef } from 'react'

// One websocket per room. The server sends a snapshot on every (re)connect, so a
// phone that sleeps mid-game recovers by reconnecting.

export const initialState = {
  connected: false,
  closedReason: null,
  phase: 'CONNECTING',
  round: 0,
  rounds: 3,
  multiplier: 1,
  players: [],
  audienceCount: 0,
  hostId: null,
  settings: {},
  deadline: null,
  role: null,
  me: null,
  myPrompts: [],
  answered: {},
  answerProgress: { answered: 0, total: 0 },
  voting: null,
  myVote: null,
  voteProgress: { voted: 0, eligible: 0 },
  result: null,
  standings: [],
  gameOver: null,
  seq: 0,
}

function upsertPlayer(players, p) {
  const rest = players.filter((x) => x.id !== p.id)
  return [...rest, { id: p.id, nickname: p.nickname, is_ai: p.is_ai, left: false }]
}

export function reducer(state, action) {
  if (action.type === 'local') return { ...state, ...action.patch }
  if (action.type === 'connected') {
    const next = { ...state, connected: action.value, closedReason: action.reason ?? null }
    return action.code === 4409 ? { ...next, phase: 'REMOVED' } : next
  }
  const msg = action.message
  const d = msg.data || {}
  if (msg.seq != null && msg.type !== 'snapshot') {
    if (msg.seq <= state.seq) return state // stale or repeated
    state = { ...state, seq: msg.seq }
  }
  switch (msg.type) {
    case 'snapshot': {
      const cm = d.current_matchup
      return {
        ...state,
        seq: msg.seq ?? 0,
        phase: d.phase,
        round: d.round,
        rounds: d.rounds,
        multiplier: d.multiplier,
        players: d.players,
        audienceCount: d.audience_count,
        hostId: d.host_id,
        settings: d.settings,
        deadline: d.deadline,
        role: d.your_role,
        me: { id: d.your_id, nickname: d.your_nickname },
        myPrompts: d.your_prompts || [],
        answered: Object.fromEntries((d.your_prompts || []).filter((p) => p.answered).map((p) => [p.matchup_id, true])),
        answerProgress: d.answer_progress || state.answerProgress,
        voting: cm && d.phase === 'VOTING' ? { ...cm, deadline: d.deadline } : null,
        result: cm?.result ? { ...cm.result, prompt_text: cm.prompt_text } : null,
        standings: d.standings || [],
        gameOver: d.phase === 'GAME_OVER' ? { standings: d.standings } : null,
      }
    }
    case 'player_joined':
      return d.role === 'player'
        ? { ...state, players: upsertPlayer(state.players, d) }
        : { ...state, audienceCount: state.audienceCount + 1 }
    case 'player_left':
      return d.role === 'player'
        ? { ...state, players: state.players.map((p) => (p.id === d.player_id ? { ...p, left: true } : p))
            .filter((p) => !(state.phase === 'LOBBY' && p.id === d.player_id)) }
        : { ...state, audienceCount: Math.max(0, state.audienceCount - 1) }
    case 'settings_changed':
      return { ...state, settings: d.settings }
    case 'game_started':
      return { ...state, phase: 'STARTING', players: d.players, standings: [], gameOver: null, result: null }
    case 'round_started':
      return { ...state, phase: 'ANSWERING', round: d.round, rounds: d.rounds, multiplier: d.multiplier,
        deadline: d.answer_deadline, myPrompts: [], answered: {}, result: null, voting: null }
    case 'your_prompts':
      return { ...state, myPrompts: d.prompts, deadline: d.deadline || state.deadline }
    case 'answer_progress':
      return { ...state, answerProgress: { answered: d.answered, total: d.total } }
    case 'answering_closed':
      return { ...state, phase: 'ANSWERS_IN' }
    case 'voting_opened':
      return { ...state, phase: 'VOTING', voting: d, deadline: d.deadline, myVote: null, result: null,
        voteProgress: { voted: 0, eligible: 0 } }
    case 'vote_progress':
      return { ...state, voteProgress: d }
    case 'voting_closed':
      return { ...state, phase: 'TALLYING' }
    case 'matchup_result':
      return { ...state, phase: 'MATCHUP_RESULT', result: { ...d, prompt_text: state.voting?.prompt_text } }
    case 'leaderboard':
      return { ...state, phase: 'MATCHUP_RESULT', standings: d.standings, deadline: d.deadline }
    case 'round_ended':
      return { ...state, phase: 'ROUND_END', standings: d.standings, deadline: d.deadline ?? null, result: null, voting: null }
    case 'game_over':
      return { ...state, phase: 'GAME_OVER', standings: d.standings, gameOver: d, deadline: null, result: null, voting: null }
    case 'room_closed':
      return { ...state, phase: 'CLOSED' }
    case 'kicked':
      return { ...state, phase: 'REMOVED' }
    default:
      return state
  }
}

const FATAL = {
  4401: 'Your session expired. Join again.',
  4403: 'Join the room first.',
  4404: 'That room does not exist.',
  4409: 'The host removed you from this room.',
  4410: 'The room has closed.',
}

// `view` is 'host' (the projector screen) or 'player' (a phone). It matters when one signed-in
// account is both the host and a player: each screen then gets the right role.
export function useRoomSocket(code, token, view) {
  const [state, dispatch] = useReducer(reducer, initialState)
  const retry = useRef(0)

  useEffect(() => {
    if (!code || !token) return undefined
    let ws
    let stopped = false
    let timer

    const connect = () => {
      const proto = location.protocol === 'https:' ? 'wss' : 'ws'
      const viewParam = view ? `&view=${view}` : ''
      ws = new WebSocket(`${proto}://${location.host}/ws/rooms/${code}?token=${encodeURIComponent(token)}${viewParam}`)
      ws.onopen = () => {
        retry.current = 0
        dispatch({ type: 'connected', value: true })
      }
      ws.onmessage = (e) => {
        const message = JSON.parse(e.data)
        if (message.type === 'ping') {
          ws.send(JSON.stringify({ type: 'pong' }))
          return
        }
        dispatch({ type: 'message', message })
      }
      ws.onclose = (e) => {
        dispatch({ type: 'connected', value: false, reason: FATAL[e.code], code: e.code })
        if (stopped || FATAL[e.code]) return
        const delay = Math.min(1000 * 2 ** retry.current, 10000)
        retry.current += 1
        timer = setTimeout(connect, delay)
      }
    }
    connect()
    return () => {
      stopped = true
      clearTimeout(timer)
      ws?.close()
    }
  }, [code, token, view])

  return [state, dispatch]
}
