import { createClient } from "@supabase/supabase-js"
import type { Session } from "@supabase/supabase-js"
import { ArrowLeft, ArrowRight, Inbox, List, LogOut, RefreshCw, Search } from "lucide-react"
import { useEffect, useState } from "react"
import type { FormEvent, ReactNode } from "react"
import { createRoot } from "react-dom/client"
import { Button } from "./button"
import { Badge as StatusBadge } from "./components/ui/badge"
import "./style.css"

const { VITE_SUPABASE_URL: authUrl, VITE_SUPABASE_PUBLISHABLE_KEY: authKey,
  VITE_LOCAL_ADMIN_EMAIL: localEmail } = import.meta.env
const auth = authUrl && authKey ? createClient(authUrl, authKey, {
  auth: { storage: window.sessionStorage, detectSessionInUrl: false },
}) : null
const localAlias = authUrl && ["localhost", "127.0.0.1", "[::1]"].includes(new URL(authUrl).hostname)

type Ticket = {
  id: string
  customer_email: string
  subject: string
  status: "open" | "answered" | "escalated"
  updated_at: string
}
type TicketDetail = Ticket & {
  proposed_action: string | null
  messages: { id: string; direction: "in" | "out"; from_address: string; body: string; created_at: string }[]
}
const eventStatuses = ["processing", "processed", "skipped", "failed"] as const
type EventStatus = typeof eventStatuses[number]
type SupportEvent = {
  id: string
  ticket_id: string | null
  status: EventStatus
  attempts: number
  created_at: string
  action: string | null
  reason: string | null
}
type TicketPage = { items: Ticket[]; has_next: boolean }

const labels = {
  open: "Open", answered: "Replied", escalated: "Handed off",
  processing: "Processing", processed: "Processed", skipped: "Skipped", failed: "Failed",
}
type Status = keyof typeof labels

function Badge({ status }: { status: Status }) {
  return <StatusBadge className={`badge ${status}`}>{labels[status]}</StatusBadge>
}

function DateLabel({ value }: { value: string }) {
  return <time dateTime={value}>{new Date(value).toLocaleString(undefined, {
    dateStyle: "medium", timeStyle: "short",
  })}</time>
}

function useRecords<T>(path: string | null, token: string, revision: number) {
  const [result, setResult] = useState<{ path: string; data?: T; error?: string }>()
  useEffect(() => {
    if (!path) return
    const controller = new AbortController()
    fetch(`/api/dashboard/${path}`, {
      headers: { Authorization: `Bearer ${token}` },
      signal: controller.signal,
      cache: "no-store",
    }).then(async response => {
      if (response.status === 403) throw new Error("This account does not have Operator access.")
      if (response.status === 401) throw new Error("Your session expired. Sign out and sign in again.")
      if (response.status === 404) throw new Error("This record could not be found.")
      if (!response.ok) throw new Error("Could not load records. Try refreshing.")
      return await response.json() as T
    }).then(data => {
      if (!controller.signal.aborted) setResult({ path, data })
    }).catch((error: unknown) => {
      if (!controller.signal.aborted) {
        setResult({ path, error: error instanceof Error ? error.message : "Could not load records." })
      }
    })
    return () => controller.abort()
  }, [path, token, revision])
  return result?.path === path ? result : undefined
}

function Results<T>({ result, children }: {
  result?: { data?: T; error?: string }
  children: (data: T) => ReactNode
}) {
  if (result?.error) return <p className="notice error" role="alert">{result.error}</p>
  if (result?.data === undefined) return <p className="notice" role="status">Loading…</p>
  return children(result.data)
}

function Login() {
  const [error, setError] = useState("")
  const [busy, setBusy] = useState(false)
  async function signIn(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!auth) return
    const form = new FormData(event.currentTarget)
    const login = String(form.get("login")).trim()
    setBusy(true)
    setError("")
    try {
      const { error } = await auth.auth.signInWithPassword({
        email: localAlias && localEmail && login === "admin" ? localEmail : login,
        password: String(form.get("password")),
      })
      if (error) setError("Sign-in failed. Check your credentials and try again.")
    } catch {
      setError("Could not connect to Supabase Auth.")
    } finally {
      setBusy(false)
    }
  }
  return <main className="login">
    <div className="brand"><Inbox size={22} /> Unqueued</div>
    <h1>Operator sign-in</h1>
    <form onSubmit={signIn}>
      <label htmlFor="login">{localAlias && localEmail ? "Email or local username" : "Email"}</label>
      <input id="login" name="login" autoComplete="username" required />
      <label htmlFor="password">Password</label>
      <input id="password" name="password" type="password" autoComplete="current-password" required />
      <Button disabled={busy || !auth} type="submit">{busy ? "Signing in…" : "Sign in"}</Button>
      {(error || !auth) && <p className="error" role="alert">{error || "Configure Supabase Auth to sign in."}</p>}
    </form>
  </main>
}

function TicketInspector({ id, token, revision, onClose }: {
  id: string; token: string; revision: number; onClose: () => void
}) {
  const result = useRecords<TicketDetail>(`tickets/${id}`, token, revision)
  return <aside className="inspector" aria-label="Ticket details">
    <div className="inspector-top"><Button variant="outline" onClick={onClose}>Close details</Button></div>
    <Results result={result}>{ticket => <>
      <Badge status={ticket.status} />
      <h2>{ticket.subject || "(No subject)"}</h2>
      <p className="muted">{ticket.customer_email}</p>
      {ticket.status === "answered" && <p className="muted">Unqueued sent a reply. It may have asked for clarification.</p>}
      {ticket.status === "escalated" && <p className="muted">Unqueued recorded a Handoff. Check Gmail for any follow-up.</p>}
      {ticket.proposed_action && <section className="proposed"><h3>Proposed action</h3><p>{ticket.proposed_action}</p></section>}
      <h3>Recorded messages</h3>
      <p className="muted">For the full conversation and human follow-up, use Gmail.</p>
      {ticket.messages.length === 0 && <p className="notice">No recorded messages.</p>}
      {ticket.messages.map(message => <article className="message" key={message.id}>
        <header><strong>{message.direction === "in" ? "Customer" : "Unqueued"}</strong><DateLabel value={message.created_at} /></header>
        <div className="muted">{message.from_address}</div>
        <p>{message.body}</p>
      </article>)}
    </>}</Results>
  </aside>
}

function Tickets({ token, revision, selected, select }: {
  token: string; revision: number; selected: string | null; select: (id: string | null) => void
}) {
  const [input, setInput] = useState("")
  const [search, setSearch] = useState("")
  const [handedOff, setHandedOff] = useState(false)
  const [page, setPage] = useState(1)
  const query = new URLSearchParams({ q: search, handed_off: String(handedOff), page: String(page) })
  const result = useRecords<TicketPage>(`tickets?${query}`, token, revision)
  return <div className="workspace">
    <div className="records">
      <form className="filters" onSubmit={event => { event.preventDefault(); setSearch(input); setPage(1) }}>
        <div className="search"><Search size={17} /><input aria-label="Search by subject or Customer email" placeholder="Search subject or email" value={input} maxLength={200} onChange={event => setInput(event.target.value)} /></div>
        <Button variant="outline" type="submit">Search</Button>
        <label className="check"><input type="checkbox" checked={handedOff} onChange={event => { setHandedOff(event.target.checked); setPage(1) }} /> Handed off</label>
      </form>
      <Results result={result}>{data => <>
        <div className="table-wrap"><table><thead><tr><th>Subject</th><th>Customer</th><th>Status</th><th>Updated</th></tr></thead>
          <tbody>{data.items.map(ticket => <tr key={ticket.id} data-selected={selected === ticket.id}>
            <td><button className="record-link" onClick={() => select(ticket.id)} aria-pressed={selected === ticket.id}>{ticket.subject || "(No subject)"}</button></td>
            <td>{ticket.customer_email}</td><td><Badge status={ticket.status} /></td><td><DateLabel value={ticket.updated_at} /></td>
          </tr>)}</tbody></table></div>
        {!data.items.length && <p className="notice">No matching Tickets.</p>}
        <div className="pagination">
          <Button variant="outline" disabled={page === 1} onClick={() => setPage(page - 1)}><ArrowLeft size={15} /> Previous</Button>
          <span>Page {page}</span>
          <Button variant="outline" disabled={!data.has_next} onClick={() => setPage(page + 1)}>Next <ArrowRight size={15} /></Button>
        </div>
      </>}</Results>
    </div>
    {selected && <TicketInspector key={selected} id={selected} token={token} revision={revision} onClose={() => select(null)} />}
  </div>
}

function Events({ token, revision, openTicket }: {
  token: string; revision: number; openTicket: (id: string) => void
}) {
  const [filter, setFilter] = useState("")
  const [selected, setSelected] = useState<string | null>(null)
  const result = useRecords<SupportEvent[]>(filter ? `events?status=${filter}` : "events", token, revision)
  return <>
    <div className="filters"><label htmlFor="event-status">Status</label>
      <select id="event-status" value={filter} onChange={event => { setFilter(event.target.value); setSelected(null) }}>
        <option value="">All statuses</option>
        {eventStatuses.map(status => <option key={status} value={status}>{labels[status]}</option>)}
      </select></div>
    <Results result={result}>{events => {
      const detail = events.find(event => event.id === selected)
      return <div className="workspace">
        <div className="records">
          <div className="table-wrap"><table><thead><tr><th>Event</th><th>Status</th><th>Attempts</th><th>Received</th></tr></thead>
            <tbody>{events.map(event => <tr key={event.id} data-selected={selected === event.id}>
              <td><button className="record-link" aria-pressed={selected === event.id} onClick={() => setSelected(event.id)}>Event {event.id}</button></td>
              <td><Badge status={event.status} /></td><td>{event.attempts}</td><td><DateLabel value={event.created_at} /></td>
            </tr>)}</tbody></table></div>
          {!events.length && <p className="notice">No matching Events.</p>}
        </div>
        {detail && <aside className="inspector" aria-label="Event details">
          <div className="inspector-top"><Button variant="outline" onClick={() => setSelected(null)}>Close details</Button></div>
          <Badge status={detail.status} /><h2>Event {detail.id}</h2>
          <dl><dt>Received</dt><dd><DateLabel value={detail.created_at} /></dd><dt>Attempts</dt><dd>{detail.attempts}</dd>
            {detail.action && <><dt>Outcome</dt><dd>{detail.action}</dd></>}
            {detail.reason && <><dt>Reason</dt><dd>{detail.reason}</dd></>}
          </dl>
          {detail.ticket_id && <Button onClick={() => openTicket(detail.ticket_id!)}>Open Ticket</Button>}
        </aside>}
      </div>
    }}</Results>
  </>
}

function Dashboard({ session }: { session: Session }) {
  const [view, setView] = useState<"tickets" | "events">("tickets")
  const [selectedTicket, selectTicket] = useState<string | null>(null)
  const [revision, setRevision] = useState(0)
  const [signOutError, setSignOutError] = useState(false)
  async function signOut() {
    try {
      const { error } = await auth!.auth.signOut({ scope: "local" })
      setSignOutError(Boolean(error))
    } catch {
      setSignOutError(true)
    }
  }
  return <>
    <header className="topbar">
      <div className="brand"><Inbox size={21} /> Unqueued</div>
      <Button variant="outline" onClick={() => void signOut()}><LogOut size={16} /> Sign out</Button>
    </header>
    <main className="dashboard">
      {signOutError && <p className="error" role="alert">Could not sign out. Try again.</p>}
      <nav aria-label="Dashboard views">
        <button aria-current={view === "tickets" ? "page" : undefined} onClick={() => setView("tickets")}><Inbox size={17} /> Tickets</button>
        <button aria-current={view === "events" ? "page" : undefined} onClick={() => setView("events")}><List size={17} /> Events</button>
      </nav>
      <div className="view-heading"><h1>{view === "tickets" ? "Tickets" : "Events"}</h1>
        <Button variant="outline" onClick={() => setRevision(current => current + 1)}><RefreshCw size={15} /> Refresh</Button>
      </div>
      {view === "tickets"
        ? <Tickets token={session.access_token} revision={revision} selected={selectedTicket} select={selectTicket} />
        : <Events token={session.access_token} revision={revision} openTicket={id => { selectTicket(id); setView("tickets") }} />}
    </main>
  </>
}

function App() {
  const [session, setSession] = useState<Session | null | undefined>(auth ? undefined : null)
  useEffect(() => {
    const listener = auth?.auth.onAuthStateChange((_event, nextSession) => setSession(nextSession))
    return () => listener?.data.subscription.unsubscribe()
  }, [])
  if (session === undefined) return <main className="login"><p role="status">Loading session…</p></main>
  return session ? <Dashboard key={session.user.id} session={session} /> : <Login />
}

createRoot(document.getElementById("root")!).render(<App />)
