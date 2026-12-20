import { createClient } from "@supabase/supabase-js"
import type { Session } from "@supabase/supabase-js"
import { Activity, ArrowLeft, ArrowRight, ArrowUpRight, ChevronRight, Inbox, LogOut, RefreshCw, Search, SlidersHorizontal, UserRound } from "lucide-react"
import { useEffect, useRef, useState } from "react"
import type { FormEvent, ReactNode } from "react"
import { createRoot } from "react-dom/client"
import "@fontsource-variable/dm-sans"
import { Button } from "./button"
import "./style.css"

const authUrl = import.meta.env.VITE_SUPABASE_URL
const gmailMailbox = import.meta.env.VITE_GMAIL_MAILBOX?.trim()
const gmailAccountPath = gmailMailbox ? `u/${encodeURIComponent(gmailMailbox)}/` : ""
const authKey = import.meta.env.VITE_SUPABASE_PUBLISHABLE_KEY
const auth = authUrl && authKey ? createClient(authUrl, authKey, {
  auth: { storage: window.sessionStorage, detectSessionInUrl: false },
}) : null

type Ticket = {
  id: string
  customer_email: string
  subject: string
  status: "open" | "answered" | "escalated"
  updated_at: string
}
type TicketDetail = Ticket & {
  gmail_thread_id: string | null
  handoff_reason: string | null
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
  failure_explanation?: string
}
type TicketPage = { items: Ticket[]; has_next: boolean; counts: Record<"all" | "answered" | "escalated", number> }
type EventPage = { items: SupportEvent[]; has_next: boolean }

const labels = {
  open: "Open", answered: "Replied", escalated: "Handed off",
  processing: "Processing", processed: "Processed", skipped: "Skipped", failed: "Failed",
}
type Status = keyof typeof labels

function Badge({ status }: { status: Status }) {
  return <span className={`badge ${status}`}>{labels[status]}</span>
}

function Brand() {
  return <div className="brand"><span className="brand-mark"><Inbox size={20} /></span>Unqueued</div>
}

function InspectorBar({ destination, onClose }: { destination: string; onClose: () => void }) {
  return <div className="inspector-top">
    <Button variant="outline" onClick={onClose}><ArrowLeft size={16} /> Back to {destination}</Button>
  </div>
}

function FilterDisclosure({ active, children }: { active: boolean; children: ReactNode }) {
  return <details className="filter-disclosure" onBlur={event => {
    if (!event.currentTarget.contains(event.relatedTarget)) event.currentTarget.open = false
  }} onKeyDown={event => {
    if (event.key !== "Escape" || !event.currentTarget.open) return
    event.preventDefault()
    event.currentTarget.open = false
    event.currentTarget.querySelector("summary")?.focus()
  }}>
    <summary className="control control-outline"><SlidersHorizontal size={16} /> Filters{active && <span className="filter-active">Active</span>}</summary>
    <div className="filter-panel">{children}</div>
  </details>
}

function DateLabel({ value }: { value: string }) {
  return <time dateTime={value}>{new Date(value).toLocaleString(undefined, {
    dateStyle: "medium", timeStyle: "short",
  })}</time>
}

function Refresh({ updatedAt, pending, error, onRefresh }: {
  updatedAt?: string; pending?: boolean; error?: string; onRefresh: () => void
}) {
  return <div className="refresh">
    {updatedAt && <span className="muted">Last updated <DateLabel value={updatedAt} /></span>}
    <Button variant="outline" disabled={pending} onClick={onRefresh} className={pending ? "is-refreshing" : undefined}>
      <RefreshCw size={15} /> {pending ? "Refreshing" : error ? "Retry" : "Refresh"}
    </Button>
  </div>
}

function Pagination({ page, hasNext, onPage }: {
  page: number; hasNext: boolean; onPage: (page: number) => void
}) {
  return <div className="pagination">
    <Button variant="outline" disabled={page === 1} onClick={() => onPage(page - 1)}><ArrowLeft size={15} /> Previous</Button>
    <span>Page {page}</span>
    <Button variant="outline" disabled={!hasNext} onClick={() => onPage(page + 1)}>Next <ArrowRight size={15} /></Button>
  </div>
}

type RecordResult<T> = {
  path: string
  data?: T
  error?: string
  updatedAt?: string
  pending?: boolean
}

function useRecords<T>(path: string | null, token: string, revision: number) {
  const [result, setResult] = useState<RecordResult<T>>()
  useEffect(() => {
    if (!path) return
    const controller = new AbortController()
    setResult(previous => ({
      ...(previous?.path === path ? previous : undefined),
      path, pending: true, error: undefined,
    }))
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
      if (!controller.signal.aborted) setResult({ path, data, updatedAt: new Date().toISOString() })
    }).catch((error: unknown) => {
      if (!controller.signal.aborted) {
        setResult(previous => ({
          ...(previous?.path === path ? previous : undefined),
          path, pending: false,
          error: error instanceof Error ? error.message : "Could not load records.",
        }))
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
  return <>
    {result?.error && <p className="notice error" role="alert">{result.error}</p>}
    {result?.data !== undefined ? children(result.data) : !result?.error &&
      <p className="notice" role="status">Loading records.</p>}
  </>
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
        email: login,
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
    <Brand />
    <h1>Operator sign-in</h1>
    <form onSubmit={signIn}>
      <label htmlFor="login">Email</label>
      <input id="login" name="login" inputMode="email" autoComplete="username" required />
      <label htmlFor="password">Password</label>
      <input id="password" name="password" type="password" autoComplete="current-password" required />
      <Button disabled={busy || !auth} type="submit">{busy ? "Signing in…" : "Sign in"}</Button>
      {(error || !auth) && <p className="error" role="alert">{error || "Configure Supabase Auth to sign in."}</p>}
    </form>
  </main>
}

function TicketInspector({ result, outsidePage, onClose }: {
  result?: RecordResult<TicketDetail>; outsidePage?: boolean; onClose: () => void
}) {
  return <aside className="inspector" aria-label="Ticket details">
    <InspectorBar destination="Tickets" onClose={onClose} />
    {outsidePage && <p className="muted">Selected Ticket outside this page</p>}
    <Results result={result}>{ticket => <>
      <h2>{ticket.subject || "(No subject)"}</h2>
      <p className="muted">{ticket.customer_email || "Customer email unavailable"}</p>
      <Badge status={ticket.status} />
      {ticket.gmail_thread_id && <p className="gmail">
        <a href={`https://mail.google.com/mail/${gmailAccountPath}#all/${encodeURIComponent(ticket.gmail_thread_id)}`}
          target="_blank" rel="noopener noreferrer">Open in Gmail <ArrowUpRight size={15} /></a>
        <span className="muted">Use the Client mailbox to open this thread. If needed, open the link in a browser profile signed in to that mailbox.</span>
      </p>}
      {ticket.status === "answered" && <p className="muted">Unqueued sent a reply. It may have asked for clarification.</p>}
      {ticket.status === "escalated" && <p className="muted">Unqueued recorded a Handoff. Check Gmail for any follow-up.</p>}
      {ticket.handoff_reason && <section className="proposed"><h3>Handoff reason</h3><p>{ticket.handoff_reason}</p></section>}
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

const ticketStatuses = ["open", "answered", "escalated"] as const
type TicketFilters = { search: string; status: Ticket["status"] | ""; from: string; through: string }
type EventView = { status: EventStatus | ""; from: string; through: string; page: number; selected: string | null }
type WorkspaceState = {
  view: "tickets" | "events"
  filters: TicketFilters
  page: number
  selected: string | null
  scroll: number
  events?: EventView
}

const initialEvents: EventView = { status: "", from: "", through: "", page: 1, selected: null }
const emptyFilters: TicketFilters = { search: "", status: "", from: "", through: "" }
const initialWorkspace: WorkspaceState = { view: "tickets", filters: emptyFilters, page: 1, selected: null, scroll: 0 }

function localDateBoundary(value: string, dayOffset = 0) {
  const date = new Date(`${value}T00:00:00`)
  if (dayOffset) {
    date.setDate(date.getDate() + dayOffset)
    date.setHours(0, 0, 0, 0)
  }
  return date.toISOString()
}

function buildTicketQuery(filters: TicketFilters, page: number) {
  const query = new URLSearchParams({ q: filters.search, include_counts: "true", page: String(page) })
  if (filters.status) query.set("status", filters.status)
  if (filters.from) query.set("updated_from", localDateBoundary(filters.from))
  if (filters.through) query.set("updated_before", localDateBoundary(filters.through, 1))
  return query
}

function Tickets({ token, state, navigate }: {
  token: string; state: WorkspaceState; navigate: (state: WorkspaceState) => void
}) {
  const { filters, page, selected, scroll } = state
  const [input, setInput] = useState(filters.search)
  const [revision, setRevision] = useState(0)
  const [lastSuccess, setLastSuccess] = useState<{ path: string; time: string }>()
  const restoreScroll = useRef(true)
  const listPath = `tickets?${buildTicketQuery(filters, page)}`
  const detail = useRef<HTMLDivElement>(null)
  const returnFocus = useRef<HTMLButtonElement | null>(null)
  const result = useRecords<TicketPage>(listPath, token, revision)
  const counts = result?.data?.counts
  const detailResult = useRecords<TicketDetail>(selected ? `tickets/${selected}` : null, token, revision)
  const activeTicket = detailResult?.data
  const outsidePage = activeTicket && result?.data && !result.data.items.some(ticket => ticket.id === selected)
  const refreshing = result?.pending || detailResult?.pending
  const refreshError = result?.error || detailResult?.error

  useEffect(() => {
    const time = result?.updatedAt
    if (time && !refreshing && !refreshError && (!selected || activeTicket)) {
      setLastSuccess({ path: listPath, time })
    }
  }, [activeTicket, listPath, refreshError, refreshing, result?.updatedAt, selected])

  useEffect(() => setInput(filters.search), [filters.search])
  useEffect(() => {
    restoreScroll.current = true
  }, [selected, scroll, listPath])
  useEffect(() => {
    if (selected) {
      window.scrollTo(0, 0)
      detail.current?.focus({ preventScroll: true })
    } else {
      returnFocus.current?.focus({ preventScroll: true })
      returnFocus.current = null
    }
  }, [selected])
  useEffect(() => {
    if (!result?.data) return
    if (!selected && restoreScroll.current) {
      restoreScroll.current = false
      window.scrollTo(0, scroll)
    }
  }, [result?.data, scroll, selected])

  function applyFilters(next: TicketFilters) {
    navigate({ ...state, filters: next, page: 1, selected: null, scroll: 0 })
  }

  return <>
    <div className="view-heading" data-detail={Boolean(selected)}>
      <h1>{selected ? "Ticket details" : "Tickets"}</h1>
      <Refresh updatedAt={lastSuccess?.path === listPath ? lastSuccess.time : undefined}
        pending={refreshing} error={refreshError} onRefresh={() => setRevision(current => current + 1)} />
    </div>
    <div className="workspace ticket-workspace" data-detail={Boolean(selected)}>
      <div className="records" aria-label="Tickets">
        <div className="list-controls">
        <div className="ticket-counts" role="group" aria-label="Filter by Ticket status">
          {(["all", "answered", "escalated"] as const).map(status => {
            const value = status === "all" ? "" : status
            return <button type="button" key={status} aria-pressed={filters.status === value}
              onClick={() => applyFilters({ ...filters, status: value })}>
              <span>{status === "all" ? "All Tickets" : labels[status]}</span>
              {counts && <strong>{counts[status].toLocaleString()}</strong>}
            </button>
          })}
        </div>
        <form className="filters ticket-filters" onSubmit={event => { event.preventDefault(); applyFilters({ ...filters, search: input.trim() }) }}>
          <div className="search-row">
            <div className="search"><Search size={17} /><input type="search" aria-label="Search by subject or Customer email" placeholder="Search subject or email" value={input} maxLength={200} onChange={event => setInput(event.target.value)} /></div>
            <Button variant="outline" type="submit" className="search-submit"><Search size={17} /><span>Search</span></Button>
          </div>
          <FilterDisclosure active={Boolean(filters.status || filters.from || filters.through)}>
          <label>Status <select value={filters.status} onChange={event => applyFilters({ ...filters, status: event.target.value as TicketFilters["status"] })}>
            <option value="">All statuses</option>
            {ticketStatuses.map(status => <option key={status} value={status}>{labels[status]}</option>)}
          </select></label>
          <label>Updated from <input type="date" value={filters.from} onChange={event => applyFilters({ ...filters, from: event.target.value })} /></label>
          <label>Through <input type="date" value={filters.through} onChange={event => applyFilters({ ...filters, through: event.target.value })} /></label>
          <Button variant="outline" type="button" onClick={() => { setInput(""); applyFilters(emptyFilters) }}>Clear filters</Button>
          </FilterDisclosure>
        </form>
        </div>
      <section className="record-surface" aria-label="Ticket results">
      <Results result={result}>{data => <>
        <div className="table-wrap"><table><thead><tr><th>Subject</th><th>Customer</th><th>Status</th><th>Updated</th></tr></thead>
          <tbody>{data.items.map(ticket => <tr key={ticket.id} data-selected={selected === ticket.id}>
            <td><button className="record-link" onClick={event => {
              returnFocus.current = event.currentTarget
              navigate({ ...state, selected: ticket.id, scroll: window.scrollY })
            }} aria-pressed={selected === ticket.id}><span>{ticket.subject || "(No subject)"}<small className="mobile-customer">{ticket.customer_email}</small></span><ChevronRight className="row-chevron" size={15} /></button></td>
            <td className="customer-column">{ticket.customer_email}</td><td><Badge status={ticket.status} /></td><td><DateLabel value={ticket.updated_at} /></td>
          </tr>)}</tbody></table></div>
        {!data.items.length && <p className="notice">No matching Tickets.</p>}
        <Pagination page={page} hasNext={data.has_next}
          onPage={page => navigate({ ...state, page, selected: null, scroll: 0 })} />
      </>}</Results>
      </section>
    </div>
    {selected && <div className="ticket-detail" ref={detail} tabIndex={-1}>
      <TicketInspector key={selected} result={detailResult} outsidePage={outsidePage}
        onClose={() => navigate({ ...state, selected: null })} />
    </div>}
  </div></>
}

function Events({ token, state, navigate, openTicket }: {
  token: string; state: EventView; navigate: (state: EventView) => void; openTicket: (id: string) => void
}) {
  const { status, from, through, page, selected } = state
  const [revision, setRevision] = useState(0)
  const inspector = useRef<HTMLElement>(null)
  const records = useRef<HTMLDivElement>(null)
  const returnFocus = useRef<HTMLButtonElement | null>(null)
  const listScroll = useRef(0)
  const query = new URLSearchParams({ page: String(page) })
  if (status) query.set("status", status)
  if (from) query.set("created_from", localDateBoundary(from))
  if (through) query.set("created_before", localDateBoundary(through, 1))
  const result = useRecords<EventPage>(`events?${query}`, token, revision)
  const detail = result?.data?.items.find(event => event.id === selected)
  const detailId = detail?.id

  useEffect(() => {
    if (detailId) {
      window.scrollTo(0, 0)
      inspector.current?.focus({ preventScroll: true })
    }
    else if (returnFocus.current) {
      returnFocus.current.focus({ preventScroll: true })
      window.scrollTo(0, listScroll.current)
      returnFocus.current = null
    }
  }, [detailId])

  function applyFilters(filters: Partial<Pick<EventView, "status" | "from" | "through">>) {
    navigate({ ...state, ...filters, page: 1, selected: null })
  }

  function closeDetails() {
    returnFocus.current = records.current?.querySelector('button[aria-pressed="true"]') ?? null
    navigate({ ...state, selected: null })
  }

  return <>
    <div className="view-heading" data-detail={Boolean(detail)}>
      <h1>{detail ? "Event details" : "Events"}</h1>
      <Refresh updatedAt={result?.updatedAt} pending={result?.pending} error={result?.error}
        onRefresh={() => setRevision(current => current + 1)} />
    </div>
    {!detail && <div className="filters event-filters">
      <Button variant="outline" aria-pressed={status === "failed"} onClick={() => applyFilters({ status: "failed" })}>Failed</Button>
      <FilterDisclosure active={Boolean(status || from || through)}>
      <label>Status <select value={status} onChange={event => applyFilters({ status: event.target.value as EventView["status"] })}>
        <option value="">All statuses</option>
        {eventStatuses.map(value => <option key={value} value={value}>{labels[value]}</option>)}
      </select></label>
      <label>Recorded from <input type="date" value={from} onChange={event => applyFilters({ from: event.target.value })} /></label>
      <label>Through <input type="date" value={through} onChange={event => applyFilters({ through: event.target.value })} /></label>
      <Button variant="outline" onClick={() => navigate(initialEvents)}>Clear filters</Button>
      </FilterDisclosure>
    </div>}
    <Results result={result}>{data => <div className="workspace event-workspace" data-detail={Boolean(detail)}>
      <div className="records record-surface" ref={records}>
        <div className="table-wrap"><table><thead><tr><th>Event</th><th>Status</th><th>Attempts</th><th>First recorded</th></tr></thead>
          <tbody>{data.items.map(event => <tr key={event.id} data-selected={selected === event.id}>
            <td><button className="record-link" aria-pressed={selected === event.id} onClick={() => {
              listScroll.current = window.scrollY
              navigate({ ...state, selected: event.id })
            }}><span>Event {event.id}</span><ChevronRight className="row-chevron" size={15} /></button></td>
            <td><Badge status={event.status} /></td><td>{event.attempts}</td><td><DateLabel value={event.created_at} /></td>
          </tr>)}</tbody></table></div>
        {!data.items.length && <p className="notice">No matching Events.</p>}
        <Pagination page={page} hasNext={data.has_next} onPage={page => navigate({ ...state, page, selected: null })} />
      </div>
      {detail && <aside className="inspector event-detail" aria-label="Event details" ref={inspector} tabIndex={-1}>
        <InspectorBar destination="Events" onClose={closeDetails} />
        <Badge status={detail.status} /><h2>Event {detail.id}</h2>
        <dl><dt>First recorded</dt><dd><DateLabel value={detail.created_at} /></dd><dt>Attempts</dt><dd>{detail.attempts}</dd>
          {detail.action && <><dt>Outcome</dt><dd>{detail.action}</dd></>}
          {detail.reason && <><dt>Reason</dt><dd>{detail.reason}</dd></>}
          {detail.failure_explanation && <><dt>Failure</dt><dd>{detail.failure_explanation}</dd></>}
        </dl>
        {detail.ticket_id && <Button onClick={() => openTicket(detail.ticket_id!)}>Open Ticket</Button>}
      </aside>}
    </div>}</Results>
  </>
}

function Dashboard({ session }: { session: Session }) {
  const operator = session.user.id
  const storageKey = `unqueued.workspace.${operator}`
  const [workspace, setWorkspace] = useState<WorkspaceState>(() => {
    const saved = window.history.state?.unqueued
    if (saved?.operator === operator) return saved.workspace
    const stored = sessionStorage.getItem(storageKey)
    return stored ? JSON.parse(stored) as WorkspaceState : initialWorkspace
  })
  const { view } = workspace
  useEffect(() => {
    const previous = window.history.scrollRestoration
    window.history.scrollRestoration = "manual"
    const restore = (event: PopStateEvent) => {
      const saved = event.state?.unqueued
      setWorkspace(saved?.operator === operator ? saved.workspace : initialWorkspace)
    }
    window.addEventListener("popstate", restore)
    return () => {
      window.removeEventListener("popstate", restore)
      window.history.scrollRestoration = previous
    }
  }, [operator])
  useEffect(() => {
    sessionStorage.setItem(storageKey, JSON.stringify(workspace))
    window.history.replaceState({ ...window.history.state, unqueued: { operator, workspace } }, "")
    const saveListPosition = () => {
      if (workspace.view !== "tickets" || workspace.selected) return
      const snapshot = { ...workspace, scroll: window.scrollY }
      sessionStorage.setItem(storageKey, JSON.stringify(snapshot))
      window.history.replaceState({ ...window.history.state, unqueued: { operator, workspace: snapshot } }, "")
    }
    window.addEventListener("pagehide", saveListPosition)
    return () => window.removeEventListener("pagehide", saveListPosition)
  }, [operator, storageKey, workspace])

  function navigate(next: WorkspaceState) {
    const scroll = workspace.view === "tickets" && !workspace.selected ? window.scrollY : workspace.scroll
    window.history.replaceState({
      ...window.history.state,
      unqueued: { operator, workspace: { ...workspace, scroll } },
    }, "")
    if (next.view === "events") next = { ...next, scroll }
    window.history.pushState({ ...window.history.state, unqueued: { operator, workspace: next } }, "")
    setWorkspace(next)
  }
  const [signOutError, setSignOutError] = useState(false)
  async function signOut() {
    try {
      const { error } = await auth!.auth.signOut({ scope: "local" })
      setSignOutError(Boolean(error))
      if (!error) {
        sessionStorage.removeItem(storageKey)
        window.history.replaceState({ ...window.history.state, unqueued: undefined }, "")
      }
    } catch {
      setSignOutError(true)
    }
  }
  return <div className="dashboard-shell">
    <header className="app-header">
      <div className="header-inner">
      <Brand />
      <nav aria-label="Dashboard views">
        <button aria-current={view === "tickets" ? "page" : undefined} onClick={() => view !== "tickets" && navigate({ ...workspace, view: "tickets" })}><Inbox size={17} /> Tickets</button>
        <button aria-current={view === "events" ? "page" : undefined} onClick={() => view !== "events" && navigate({ ...workspace, view: "events" })}><Activity size={17} /> Events</button>
      </nav>
      <div className="account">
        <div className="account-identity"><span className="avatar"><UserRound size={16} /></span>
          <div><strong>Operator</strong><span className="muted">{session.user.email || "Signed in"}</span></div>
        </div>
        <Button variant="outline" onClick={() => void signOut()}><LogOut size={16} /> Sign out</Button>
      </div>
      </div>
    </header>
    <main className="dashboard">
      {signOutError && <p className="error" role="alert">Could not sign out. Try again.</p>}
      {view === "tickets"
        ? <Tickets token={session.access_token} state={workspace} navigate={navigate} />
        : <Events token={session.access_token} state={workspace.events ?? initialEvents}
            navigate={events => navigate({ ...workspace, events })}
            openTicket={id => navigate({ ...workspace, view: "tickets", selected: id })} />
      }
    </main>
  </div>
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
