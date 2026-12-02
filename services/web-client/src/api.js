// REST calls. Each browser tab keeps its own guest session in sessionStorage, so
// several tabs on one computer can play as different people.

const SESSION_KEY = 'punchline.session'

export class ApiError extends Error {
  constructor(message, code, status) {
    super(message)
    this.code = code
    this.status = status
  }
}

export function getSession() {
  try {
    return JSON.parse(sessionStorage.getItem(SESSION_KEY))
  } catch {
    return null
  }
}

export function saveSession(session) {
  if (session) sessionStorage.setItem(SESSION_KEY, JSON.stringify(session))
  else sessionStorage.removeItem(SESSION_KEY)
}

async function call(method, path, body) {
  return raw(method, path, body, getSession()?.token)
}

async function raw(method, path, body, token) {
  const headers = { 'Content-Type': 'application/json' }
  if (token) headers.Authorization = `Bearer ${token}`
  const res = await fetch(path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) })
  const data = res.status === 204 ? null : await res.json().catch(() => null)
  if (!res.ok) {
    throw new ApiError(data?.error?.message || `Request failed (${res.status})`, data?.error?.code, res.status)
  }
  return data
}

export async function signInAsGuest(nickname) {
  const r = await call('POST', '/api/auth/guest', { nickname })
  const expiresAt = Date.now() + (r.expires_in - 60) * 1000
  const session = { token: r.access_token, userId: r.user_id, nickname, expiresAt }
  saveSession(session)
  return session
}

export function sessionIsValid(session) {
  return Boolean(session?.token && session.expiresAt > Date.now())
}

export const api = {
  createRoom: (settings) => call('POST', '/api/rooms', settings),
  join: (code) => call('POST', `/api/rooms/${code}/join`),
  leave: (code) => call('POST', `/api/rooms/${code}/leave`),
  close: (code) => call('POST', `/api/rooms/${code}/close`),
  start: (code) => call('POST', `/api/rooms/${code}/start`),
  rematch: (code) => call('POST', `/api/rooms/${code}/rematch`),
  skip: (code) => call('POST', `/api/rooms/${code}/skip`),
  kick: (code, playerId) => call('POST', `/api/rooms/${code}/kick/${playerId}`),
  addAi: (code) => call('POST', `/api/rooms/${code}/ai-players`, {}),
  updateSettings: (code, patch) => call('PATCH', `/api/rooms/${code}/settings`, patch),
  answer: (code, matchupId, text) =>
    call('POST', '/api/input/answers', { room_code: code, matchup_id: matchupId, text }),
  vote: (code, matchupId, slot) =>
    call('POST', '/api/input/votes', { room_code: code, matchup_id: matchupId, answer_slot: slot }),
}

// ---------------------------------------------------------------- accounts
// A signed-in account is remembered in localStorage (shared by every tab), unlike the
// per-tab guest session. Joining or hosting while signed in plays under the account,
// so games count towards its history and the all-time leaderboard.

const ACCOUNT_KEY = 'punchline.account'
const REFRESH_LIFETIME_MS = 6.5 * 24 * 3600 * 1000   // refresh tokens last 7 days

export function getAccount() {
  try {
    return JSON.parse(localStorage.getItem(ACCOUNT_KEY))
  } catch {
    return null
  }
}

function saveAccount(account) {
  if (account) localStorage.setItem(ACCOUNT_KEY, JSON.stringify(account))
  else localStorage.removeItem(ACCOUNT_KEY)
}

function accountFrom(r) {
  return {
    token: r.access_token,
    refreshToken: r.refresh_token,
    userId: r.user.id,
    username: r.user.username,
    expiresAt: Date.now() + (r.expires_in - 60) * 1000,
    refreshExpiresAt: Date.now() + REFRESH_LIFETIME_MS,
  }
}

export async function registerAccount(username, password) {
  const account = accountFrom(await raw('POST', '/api/auth/register', { username, password }))
  saveAccount(account)
  return account
}

export async function loginAccount(username, password) {
  const account = accountFrom(await raw('POST', '/api/auth/login', { username, password }))
  saveAccount(account)
  return account
}

export function signOutAccount() {
  saveAccount(null)
}

// The stored account with a valid access token (refreshed if needed), or null.
export async function freshAccount() {
  const account = getAccount()
  if (!account) return null
  if (account.expiresAt > Date.now()) return account
  if (account.refreshExpiresAt < Date.now()) {
    saveAccount(null)
    return null
  }
  try {
    const r = await raw('POST', '/api/auth/refresh', { refresh_token: account.refreshToken })
    const next = { ...account, token: r.access_token, expiresAt: Date.now() + (r.expires_in - 60) * 1000 }
    saveAccount(next)
    return next
  } catch {
    saveAccount(null)
    return null
  }
}

// Use the account as this tab's game session.
export function playWithAccount(account) {
  const session = { token: account.token, userId: account.userId, nickname: account.username, expiresAt: account.expiresAt }
  saveSession(session)
  return session
}

export const accountApi = {
  myGames: (account) => raw('GET', '/api/rooms/history/me?limit=30', undefined, account.token),
  game: (account, gameId) => raw('GET', `/api/rooms/history/${gameId}`, undefined, account.token),
  leaderboard: () => raw('GET', '/api/leaderboard/alltime?registered_only=true&limit=50'),
}
