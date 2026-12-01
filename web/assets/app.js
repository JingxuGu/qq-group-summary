const $ = (id) => document.getElementById(id)
const modeLabels = { brief: 'Brief', detailed: 'Detailed' }
let qqGroupsLoaded = false

function formatTime(value) {
  if (!value) return 'No messages yet'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return 'Time unavailable'
  return new Intl.DateTimeFormat('en-GB', { year: 'numeric', month: 'short', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false }).format(date)
}
function summaryDayKey(value) { const date = new Date(value); return Number.isNaN(date.getTime()) ? 'unknown' : `${date.getFullYear()}-${date.getMonth()}-${date.getDate()}` }
function formatSummaryDay(value) { const date = new Date(value); if (Number.isNaN(date.getTime())) return 'Date unavailable'; return new Intl.DateTimeFormat('en-GB', { weekday: 'long', day: '2-digit', month: 'long', year: 'numeric' }).format(date) }
function empty(container, text) { container.replaceChildren(); const node = document.createElement('p'); node.className = 'empty-state'; node.textContent = text; container.append(node) }

async function loadMessageGroupHistory(card, group, query) {
  const thread = card.querySelector('.message-thread')
  const footer = card.querySelector('footer')
  thread.replaceChildren()
  footer.textContent = 'Loading saved history…'
  try {
    const params = new URLSearchParams({ group_id: group.qq_group_id, limit: '200', offset: '0' })
    if (query) params.set('q', query)
    const response = await fetch(`/api/v1/messages?${params}`, { cache: 'no-store' })
    if (!response.ok) throw new Error(`Could not load ${group.name}`)
    const history = await response.json()
    for (const item of history.items) {
      const row = document.createElement('li'); row.className = 'message-entry'
      const rail = document.createElement('time'); rail.dateTime = item.sent_at; rail.textContent = formatTime(item.sent_at)
      const content = document.createElement('div'); content.className = 'message-entry-content'
      const meta = document.createElement('div'); meta.className = 'message-entry-meta'
      const sender = document.createElement('strong'); sender.textContent = item.sender_name
      const state = document.createElement('span'); state.textContent = item.summary_batch_id ? 'Summarized' : item.is_noise ? 'Filtered' : 'Pending'; state.className = `message-state ${state.textContent.toLowerCase()}`
      const body = document.createElement('p'); body.textContent = item.text || item.attachment_title || `[${item.message_type}]`
      meta.append(sender, state); content.append(meta, body); row.append(rail, content); thread.append(row)
    }
    footer.textContent = history.total > history.items.length ? `Showing the newest ${history.items.length} of ${history.total} messages` : `Complete saved history · ${history.total} messages`
    card.dataset.loaded = 'true'
  } catch (error) {
    footer.textContent = `${error.message}. Close and reopen this group to try again.`
  }
}

function renderMessageGroup(group, query) {
  const card = $('message-group-template').content.firstElementChild.cloneNode(true)
  card.querySelector('h2').textContent = group.name; card.querySelector('.message-group-count strong').textContent = group.message_count
  card.querySelector('.message-scroll').setAttribute('aria-label', `${group.name} message history`)
  card.querySelector('.message-group-summary').setAttribute('aria-label', `${group.name}, ${group.message_count} messages`)
  card.addEventListener('toggle', async () => {
    card.querySelector('.message-toggle-label').textContent = card.open ? 'Close log' : 'Open log'
    if (card.open && card.dataset.loaded !== 'true') await loadMessageGroupHistory(card, group, query)
  })
  return card
}
async function loadMessages() {
  const board = $('message-groups'); const q = $('message-query').value.trim(); empty(board, 'Loading message history…')
  try {
    const groupParams = new URLSearchParams(); if (q) groupParams.set('q', q)
    const groupResponse = await fetch(`/api/v1/messages/groups?${groupParams}`, { cache: 'no-store' }); if (!groupResponse.ok) throw new Error('Could not load message groups')
    const groups = (await groupResponse.json()).items || []
    board.replaceChildren(); const total = groups.reduce((sum, group) => sum + group.message_count, 0); $('message-count').textContent = `${total} ${total === 1 ? 'message' : 'messages'}`
    if (!groups.length) return empty(board, q ? 'No messages match this search.' : 'No saved messages yet. Select a group and let new messages arrive.')
    groups.forEach((group) => board.append(renderMessageGroup(group, q)))
  } catch (error) { $('message-count').textContent = 'Unavailable'; empty(board, error.message) }
}

function filterQQGroups() {
  const query = $('qq-group-query').value.trim().toLocaleLowerCase()
  const rows = [...document.querySelectorAll('.qq-group-option')]
  let visible = 0
  rows.forEach((row) => {
    const matches = !query || row.dataset.search.includes(query)
    row.hidden = !matches
    if (matches) visible += 1
  })
  $('qq-group-count').textContent = query ? `${visible} of ${rows.length} groups` : `${rows.length} ${rows.length === 1 ? 'group' : 'groups'}`
  $('qq-group-search-empty').hidden = !query || visible > 0 || rows.length === 0
}

function renderQQGroups(groups) {
  const list = $('qq-group-list'); list.replaceChildren(); $('qq-group-search-empty').hidden = true
  if (!groups.length) { $('qq-group-count').textContent = '0 groups'; return empty(list, 'No groups found yet. Keep Koishi connected while the group list synchronizes.') }
  groups.forEach((group) => {
    const row = $('qq-group-template').content.firstElementChild.cloneNode(true)
    const enabled = row.querySelector('.group-enabled')
    const mode = row.querySelector('.group-mode')
    mode.value = group.summary_mode || 'brief'
    mode.disabled = !group.enabled
    row.dataset.groupId = group.qq_group_id; row.dataset.search = `${group.name} ${group.qq_group_id}`.toLocaleLowerCase(); enabled.checked = group.enabled
    row.classList.toggle('selected', group.enabled); row.classList.toggle('recent', Boolean(group.last_message_at))
    row.querySelector('.group-choice strong').textContent = group.name
    row.querySelector('.group-choice small').textContent = `QQ group ${group.qq_group_id}`
    row.querySelector('time').textContent = group.last_message_at ? `Latest message ${formatTime(group.last_message_at)}` : 'No message observed yet'
    enabled.addEventListener('change', () => { mode.disabled = !enabled.checked; row.classList.toggle('selected', enabled.checked) })
    list.append(row)
  })
  filterQQGroups()
}
async function loadQQGroups() {
  const response = await qqFetch('/api/v1/qq/groups', { cache: 'no-store' }); if (!response.ok) throw new Error('Could not load QQ groups')
  const {items} = await response.json()
  renderQQGroups(items)
  qqGroupsLoaded = items.length > 0
  $('qq-groups-form').querySelector('[type=submit]').disabled = !qqGroupsLoaded
}
function renderQQLogin(login, connected) {
  const ticket = $('qq-qr-ticket'); const signal = $('qq-signal'); const image = $('qq-qr-image'); const button = $('qq-connect')
  signal.hidden = !connected && Boolean(login.qr_code); ticket.hidden = connected || !login.qr_code
  if (login.qr_code) image.src = login.qr_code; else image.removeAttribute('src')
  button.hidden = connected; button.textContent = login.qr_code ? 'Refresh login QR' : 'Show login QR'
  $('qq-login-message').textContent = connected ? 'Connection stays active on this server.' : login.error || (login.qr_code ? 'Open QQ on your phone and scan this code.' : '')
}
async function loadQQLogin(refresh = false) {
  const response = await qqFetch('/api/v1/qq/login' + (refresh ? '/refresh' : ''), { method: refresh ? 'POST' : 'GET', cache: 'no-store' })
  const data = await response.json(); if (!response.ok) throw new Error(data.detail || 'Could not start QQ login')
  return data
}
async function loadQQStatus() {
  const response = await qqFetch('/api/v1/qq/status', {cache: 'no-store'})
  if (!response.ok) throw new Error('Could not load connection status')
  const data = await response.json()
  let login = { available: false, logged_in: false, qr_code: '', error: '' }
  try { login = await loadQQLogin() } catch (error) { login.error = error.message }
  const connected = Boolean(data.connected || login.logged_in)
  $('qq-signal').classList.toggle('connected', connected); $('qq-title').textContent = connected ? `${data.nickname || 'Your QQ account'} is connected` : 'Ready to connect'; $('qq-description').textContent = connected ? 'Choose the groups to include in your reading feed.' : 'Scan once with the QQ mobile app. This server will stay online and collect messages only from groups you choose.'; $('qq-groups-form').hidden = !connected
  renderQQLogin(login, connected)
  if (connected && !qqGroupsLoaded) await loadQQGroups(); if (!connected) qqGroupsLoaded = false
}

$('summary-clear').addEventListener('click', () => $('summary-clear-dialog').showModal())
$('summary-clear-cancel').addEventListener('click', () => $('summary-clear-dialog').close())
$('summary-clear-confirm').addEventListener('click', async (event) => { const button = event.currentTarget; button.disabled = true; button.textContent = 'Clearing…'; try { const response = await fetch('/api/v1/summaries', { method: 'DELETE' }); const data = await response.json(); if (!response.ok) throw new Error(data.detail || 'Could not clear the archive'); $('summary-clear-dialog').close(); $('summary-run-message').textContent = data.archived ? `${data.archived} ${data.archived === 1 ? 'summary' : 'summaries'} cleared.` : 'The summary archive is already empty.'; await loadFeed() } catch (error) { $('summary-run-message').textContent = error.message; $('summary-clear-dialog').close() } finally { button.disabled = false; button.textContent = 'Clear archive' } })
$('summary-run').addEventListener('click', async (event) => { const button = event.currentTarget; const message = $('summary-run-message'); button.disabled = true; button.textContent = 'Summarizing…'; message.textContent = 'Processing pending messages'; try { const response = await fetch('/api/v1/summaries/run', { method: 'POST' }); const data = await response.json(); if (!response.ok) throw new Error(data.detail || 'Could not generate summaries'); message.textContent = data.created ? `${data.created} ${data.created === 1 ? 'summary' : 'summaries'} processed.` : 'Nothing new to summarize.'; await loadFeed() } catch (error) { message.textContent = error.message; await loadFeed() } finally { button.disabled = false; button.textContent = 'Summarize now' } })
$('qq-groups-form').addEventListener('submit', async (event) => { event.preventDefault(); const button = event.submitter; button.disabled = true; $('qq-groups-message').textContent = 'Saving…'; const groups = [...document.querySelectorAll('.qq-group-option')].filter((row) => row.querySelector('.group-enabled').checked).map((row) => ({ qq_group_id: row.dataset.groupId, summary_mode: row.querySelector('.group-mode').value })); try { const response = await qqFetch('/api/v1/qq/groups', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ groups }) }); const data = await response.json(); if (!response.ok) throw new Error(data.detail || 'Could not save group choices'); $('qq-groups-message').textContent = `${data.selected} ${data.selected === 1 ? 'group' : 'groups'} selected.` } catch (error) { $('qq-groups-message').textContent = error.message } finally { button.disabled = false } })
$('qq-refresh').addEventListener('click', async () => { qqGroupsLoaded = false; await refreshQQ() })
$('qq-connect').addEventListener('click', async (event) => { const button = event.currentTarget; button.disabled = true; $('qq-login-message').textContent = 'Preparing a secure login code…'; try { const login = await loadQQLogin(true); renderQQLogin(login, false) } catch (error) { $('qq-login-message').textContent = error.message } finally { button.disabled = false } })

const readerOnly = document.documentElement.dataset.surface === 'reader'
const textNode = (tag, value) => {
  const element = document.createElement(tag)
  element.textContent = value
  return element
}

function summarySections(data) {
  const overview = data.overview || ''
  const resources = data.resources || []
  function addsNoticeDetail(notice) {
    if (notice.update_text || !notice.title || !overview.includes(notice.title)) return true
    let text = notice.original_text || ''
    for (const resource of resources) {
      if (/^https?:\/\/\S+$/i.test(resource)) text = text.replace(resource, '')
    }
    return Boolean(text.trim() && text.trim() !== notice.title.trim())
  }
  const sections = [
    ['Overview', data.overview], ['Q&A', data.qa_summary],
    ...(data.notifications || []).filter(addsNoticeDetail).map(notice => [notice.title,
      [notice.original_text, notice.update_text && 'Update: ' + notice.update_text]]),
    ['Member views', (data.member_views || []).filter(item => item?.view?.trim()).map(item => [item.member, item.view].filter(Boolean).join(' · '))],
    ['Disagreements', data.disagreements], ['Consensus', data.consensus],
    ['Open questions', data.unresolved_questions], ['Worth noting', data.noteworthy],
    ['Plans', data.plans], ['Resources', data.resources], ['Topics', (data.knowledge_tags || []).filter(tag => !overview.includes(tag))],
  ]
  const placeholder = /^(?:无|暂无|未提及|不适用|暂无(?:问答|分歧|共识|未决问题|待办|补充)(?:内容)?|none|n\/a)[。.!！]?$/i
  return sections.map(([label, value]) => [label, (Array.isArray(value) ? value : [value])
    .filter(line => typeof line === 'string').map(line => line.trim())
    .filter(line => line && (label === 'Overview' || !placeholder.test(line)))])
    .filter(([, values]) => values.length)
}

const desk = createReadingDesk()
const loadFeed = () => desk.refresh()

// The personal link carries the key in its fragment; remove it before navigation.
const keySlot = 'folio.qq.management'
if (readerOnly && location.hash.startsWith('#qq/access=')) {
  const key = location.hash.slice('#qq/access='.length)
  if (/^[A-Za-z0-9_-]{24,64}$/.test(key)) sessionStorage.setItem(keySlot, key)
  history.replaceState(null, '', location.pathname + location.search + '#qq')
}

function showAccessForm() {
  const locked = readerOnly && !sessionStorage.getItem(keySlot)
  $('qq-access-form').hidden = !locked
  $('qq-account-card').hidden = locked
  if (locked) $('qq-groups-form').hidden = true
  return locked
}

async function qqFetch(url, options = {}) {
  if (!readerOnly) return fetch(url, options)
  const headers = new Headers(options.headers)
  headers.set('X-Folio-Access', sessionStorage.getItem(keySlot) || '')
  const response = await fetch(url, {...options, headers})
  if (response.status === 401) {
    sessionStorage.removeItem(keySlot)
    qqGroupsLoaded = false
    $('qq-access-error').textContent = 'Enter the management code to continue.'
    showAccessForm()
    throw new Error('Management code required')
  }
  return response
}

$('qq-access-form').addEventListener('submit', event => {
  event.preventDefault()
  sessionStorage.setItem(keySlot, $('qq-access-code').value.trim())
  $('qq-access-code').value = ''
  $('qq-access-error').textContent = ''
  refreshQQ()
})

let checkingQQ = false
async function refreshQQ() {
  if (checkingQQ || $('view-qq').hidden || showAccessForm()) return
  checkingQQ = true
  try { await loadQQStatus() }
  catch { $('qq-login-message').textContent = 'Could not load the QQ connection. Try again shortly.' }
  finally { checkingQQ = false }
}

function navigate() {
  const view = location.hash.slice(1)
  if (document.documentElement.dataset.surface === 'guest' && ['summaries','messages','qq','account'].includes(view)) {
    location.replace('/login#next=' + view)
    return
  }
  if (readerOnly && view === 'summaries') {
    location.replace('https://10.48.9.41:18766/ui#summaries')
    return
  }
  const active = view === 'summaries' || view === 'qq' || (view === 'messages' && !readerOnly) || (view === 'account' && personalWorkspace) ? view : 'home'
  document.querySelectorAll('main > .view').forEach(section => {section.hidden = section.id !== 'view-' + active})
  document.querySelectorAll('nav a').forEach(link => {
    if (link.hash === '#' + active) link.setAttribute('aria-current', 'page')
    else link.removeAttribute('aria-current')
  })
  if (active !== 'summaries') desk.leave()
  if (active === 'account') loadAccountSettings()
  if (active === 'qq') refreshQQ()
  if (active === 'messages') loadMessages()
  if (active === 'summaries') loadFeed()
}

$('message-search').addEventListener('submit', event => {event.preventDefault(); loadMessages()})
$('qq-group-query').addEventListener('input', filterQQGroups)
window.addEventListener('hashchange', navigate)
setInterval(() => {if (!document.hidden) refreshQQ()}, 3000)
navigate()
