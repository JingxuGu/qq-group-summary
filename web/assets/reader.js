function renderResearch(container, notes) {
  if (!notes?.length) return
  const aside = document.createElement('aside')
  aside.className = 'technical-notes'
  aside.append(textNode('h4','Research background'))
  for (const note of notes) {
    aside.append(textNode('strong',note.term))
    if (!note.url) {
      aside.append(textNode('p',note.status === 'unavailable' ? 'Lookup unavailable.' : 'No supporting source found.'))
      continue
    }
    aside.append(textNode('p',note.explanation))
    const link = textNode('a',note.title)
    link.href = note.url
    link.target = '_blank'
    link.rel = 'noopener noreferrer'
    link.className = 'research-reference'
    aside.append(link)
  }
  container.append(aside)
}

function summaryConversation(locate, openComposer) {
  const form = $('followup-form'), input = $('followup-question'), send = $('followup-send')
  const list = $('followup-turns'), status = $('followup-status'), tool = $('quote-action')
  const drafts = new Map(), pending = new Set()
  let active = null, turns = [], sources = new Map(), candidate = null, preferenceTicket = 0

  function draft() {
    if (!drafts.has(active)) drafts.set(active, {text:'', selection:null, retry:null})
    return drafts.get(active)
  }
  function passage(ref) {
    if (ref.kind === 'summary') return {label:'Summary', text:ref.text}
    const source = sources.get(ref.id)
    return {label:source?.sender_name || 'QQ message',
            text:source ? Array.from(source.text).slice(ref.start,ref.end).join('') : 'Original message no longer available'}
  }
  function quoteCard(ref, composing) {
    const {label,text} = passage(ref)
    const box = document.createElement('blockquote')
    box.className = 'passage'
    box.append(textNode('small',label), textNode('span',text))
    if (composing) {
      const clear = textNode('button','×')
      clear.type = 'button'
      clear.setAttribute('aria-label','Remove quotation')
      clear.disabled = pending.has(active)
      clear.onclick = () => { draft().selection = null; updateDraft(); input.focus() }
      box.append(clear)
    } else if (ref.kind === 'message' && sources.has(ref.id)) {
      const link = textNode('button','↗')
      link.type = 'button'
      link.setAttribute('aria-label','Go to quoted message')
      link.onclick = () => locate(sources.get(ref.id),ref)
      box.append(link)
    }
    return box
  }
  function updateDraft() {
    const slot = $('quoted-passage'), ref = active !== null && draft().selection
    slot.replaceChildren()
    if (ref) slot.append(quoteCard(ref,true))
    send.disabled = active === null || pending.has(active) || !input.value.trim()
  }
  function render() {
    list.replaceChildren()
    const items = pending.has(active) ? [...turns,{question:draft().text,selection:draft().selection}] : turns
    for (const turn of items) {
      const row = document.createElement('article'), user = document.createElement('div')
      row.className = 'dialogue-turn'
      user.className = 'user-message'
      if (turn.selection) user.append(quoteCard(turn.selection,false))
      user.append(textNode('p',turn.question))
      row.append(user)
      const response = document.createElement('div')
      response.className = 'assistant-message'
      response.append(textNode('small',turn.basis === 'preference' ? 'Group preference saved' : 'Folio'))
      response.append(textNode('p',turn.basis === 'preference' && !turn.answer ? 'Preference cleared.' :
        turn.answer ?? 'Thinking…'))
      for (const ref of turn.citations || []) {
        const source = sources.get(ref.id)
        const button = textNode('button', source ? passage({...ref,kind:'message'}).text : 'Original message no longer available')
        button.className = 'source-link'
        button.disabled = !source
        if (source) {
          button.textContent = source.sender_name + ' · “' + button.textContent + '” ↗'
          button.onclick = () => locate(source,ref)
        }
        response.append(button)
      }
      if (turn.basis === 'summary') response.append(textNode('small','Based on the saved summary'))
      row.append(response)
      list.append(row)
    }
    input.disabled = pending.has(active)
    updateDraft()
  }
  async function loadPreference(group) {
    const ticket = ++preferenceTicket
    $('current-preference').textContent = 'Loading…'
    try {
      const response = await fetch('/api/v1/groups/'+encodeURIComponent(group)+'/preference',{cache:'no-store'})
      if (!response.ok) throw new Error()
      const data = await response.json()
      if (ticket === preferenceTicket) $('current-preference').textContent =
        (data.instructions || 'No preference saved yet.') + (data.research ? ' · Online research enabled' : '')
    } catch {
      if (ticket === preferenceTicket) $('current-preference').textContent = 'Could not load preference.'
    }
  }
  let group = null
  function show(detail) {
    ++preferenceTicket
    active = detail?.id ?? null
    group = detail?.qq_group_id
    candidate = null
    tool.hidden = true
    $('summary-conversation').hidden = form.hidden = active === null
    turns = detail?.conversation || []
    sources = new Map((detail?.messages || []).map(m => [m.id,m]))
    status.textContent = ''
    input.value = active === null ? '' : draft().text
    $('preference-info').open = false
    render()
    if (active !== null) loadPreference(group)
  }

  function trackSelection() {
    candidate = null
    tool.hidden = true
    const sel = window.getSelection()
    if (active === null || pending.has(active) || !sel.rangeCount || sel.isCollapsed) return
    const range = sel.getRangeAt(0)
    const element = range.commonAncestorContainer.nodeType === Node.ELEMENT_NODE ?
      range.commonAncestorContainer : range.commonAncestorContainer.parentElement
    const bubble = element.closest('#reading-chat .chat-line p')
    const summary = element.closest('#reading-content')
    if (!bubble && !summary) return
    const text = range.toString()
    if (!text.trim()) return
    const length = Array.from(text).length
    if (bubble) {
      const before = range.cloneRange()
      before.selectNodeContents(bubble)
      before.setEnd(range.startContainer,range.startOffset)
      const start = Array.from(before.toString()).length
      const id = Number(bubble.closest('.chat-line').id.replace('source-message-',''))
      if (!sources.has(id)) return
      candidate = {kind:'message',id,start,end:start+length}
    } else {
      candidate = {kind:'summary',text}
    }
    const bounds = range.getBoundingClientRect()
    const region = element.closest('.reader-scroll,.spread-chat').getBoundingClientRect()
    if (bounds.bottom < region.top || bounds.top > region.bottom) return
    tool.textContent = length > 1200 ? 'Select up to 1,200 characters' : 'Quote in chat ↗'
    tool.disabled = length > 1200
    tool.hidden = false
    const x = Math.max(8,Math.min(innerWidth-tool.offsetWidth-8,bounds.left))
    const y = bounds.top >= region.top+tool.offsetHeight+6 ? bounds.top-tool.offsetHeight-6 : Math.min(innerHeight-tool.offsetHeight-8,bounds.bottom+5)
    tool.style.left = x+'px'
    tool.style.top = Math.max(4,y)+'px'
  }
  document.addEventListener('selectionchange',trackSelection)
  $('reading-dialog').addEventListener('scroll',trackSelection,true)
  window.addEventListener('resize',trackSelection)
  tool.onpointerdown = e => e.preventDefault()
  tool.onclick = () => {
    if (!candidate || tool.disabled || pending.has(active)) return
    draft().selection = candidate
    window.getSelection().removeAllRanges()
    candidate = null
    tool.hidden = true
    openComposer()
    updateDraft()
    input.focus({preventScroll:true})
  }
  input.oninput = () => {draft().text = input.value; updateDraft()}
  input.onkeydown = e => {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && e.keyCode !== 229) {
      e.preventDefault()
      if (!send.disabled) form.requestSubmit()
    }
  }
  form.onsubmit = async event => {
    event.preventDefault()
    const id = active, question = input.value.trim()
    if (id === null || !question || pending.has(id)) return
    const state = draft(), previous = turns.at(-1)?.turn || 0
    state.text = input.value
    const signature = JSON.stringify([question,state.selection,previous])
    if (state.retry?.signature !== signature) {
      const key = Array.from(crypto.getRandomValues(new Uint8Array(16)),n=>n.toString(16).padStart(2,'0')).join('')
      state.retry = {signature,key}
    }
    const body = {question,selection:state.selection,previous_turn:previous,request_id:state.retry.key}
    pending.add(id)
    status.textContent = ''
    render()
    list.lastElementChild?.scrollIntoView({block:'nearest'})
    const url = '/api/v1/summaries/'+id
    let feedback = ''
    try {
      const response = await fetch(url+'/conversation',{
        method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})
      if (response.status === 409) {
        const fresh = await fetch(url+'?sources=true',{cache:'no-store'})
        if (!fresh.ok) throw new Error()
        const detail = await fresh.json()
        if (active === id) { turns = detail.conversation; loadPreference(group) }
        feedback = 'The chat or group preference changed. Review it and send again.'
      } else if (response.status === 422) {
        feedback = 'This quotation is unavailable. Remove it or select it again.'
      } else {
        if (!response.ok) throw new Error()
        const turn = await response.json()
        drafts.delete(id)
        if (active === id) {
          if (!turns.some(t => t.turn === turn.turn)) turns.push(turn)
          input.value = ''
          if (turn.basis === 'preference') loadPreference(group)
        }
      }
    } catch {
      feedback = 'Could not send. Your message is ready to retry.'
    } finally {
      pending.delete(id)
      if (active === id) {
        render()
        status.textContent = feedback
        list.lastElementChild?.scrollIntoView({block:'nearest'})
        input.focus({preventScroll:true})
      }
    }
  }
  return {show}
}

function createReadingDesk() {
  const dialog = $('reading-dialog')
  const pageSize = 16
  let groupId = '', mode = '', generation = 0, detailGeneration = 0
  let groups = [], order = null, currentId = null
  let readWrites = []
  const shelves = ['unread', 'read']
  const cursor = {}, first = {}
  const followup = summaryConversation((message, ref) => {
    const line = $('source-message-' + message.id)
    if (!line) return
    const previous = $('reading-chat').querySelector('mark')
    if (previous) previous.replaceWith(document.createTextNode(previous.textContent))
    $('reading-chat').querySelector('.located')?.classList.remove('located')
    selectPane('chat')
    const bubble = line.querySelector('p')
    let target = line.querySelector('.message-photo') || line
    if (bubble) {
      const text = Array.from(message.text)
      const mark = textNode('mark',text.slice(ref.start,ref.end).join(''))
      bubble.replaceChildren(text.slice(0,ref.start).join(''),mark,text.slice(ref.end).join(''))
      target = mark
    }
    line.classList.add('located')
    line.focus({preventScroll:true})
    target.scrollIntoView({block:'center',behavior:matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth'})
  }, () => selectPane('summary'))
  const endpoint = '/api/v1/summaries'

  async function request(url, options) {
    const response = await fetch(url, {cache: 'no-store', ...options})
    if (!response.ok) throw new Error('Request failed')
    return response.json()
  }
  function query(shelf) {
    const params = new URLSearchParams({is_read: String(shelf === 'read')})
    if (mode) params.set('summary_mode', mode)
    if (groupId) params.set('group_id', groupId)
    return params
  }
  function renderGroups() {
    const list = $('reading-groups')
    const combined = {qq_group_id: '', name: 'All groups', total: groups.reduce((n,g) => n + g.total, 0)}
    list.replaceChildren()
    for (const group of [combined, ...groups]) {
      const button = document.createElement('button')
      button.type = 'button'
      button.setAttribute('aria-pressed', String(group.qq_group_id === groupId))
      const count = textNode('small', group.total)
      count.setAttribute('aria-label', group.total + ' summaries')
      button.append(textNode('span', group.name), count)
      button.onclick = () => {
        groupId = group.qq_group_id
        $('scope-title').textContent = group.name
        renderGroups()
        loadShelves()
      }
      list.append(button)
    }
    $('summary-clear').hidden = combined.total === 0
  }
  function stamp(item) {
    return item ? item.id + '-' + item.message_count : ''
  }
  function localCredit(provider, model, fallback, subject) {
    if (provider !== 'local-qwen') return ''
    const name = model || 'Qwen'
    return subject + ' by locally deployed ' + name + (fallback ? ' · Configured API failed' : '')
  }
  function renderErrors(errors = []) {
    const box = $('generation-errors')
    box.replaceChildren()
    box.hidden = !errors.length
    for (const error of errors) {
      const row = document.createElement('p')
      const stage = error.stage === 'routing' ? 'Topic matching delayed' : 'Summary delayed'
      row.append(textNode('strong', error.group_name + ' · ' + stage), ' ' + error.reason)
      box.append(row)
    }
    if (errors.length) box.append(textNode('small','Pending messages are saved. Folio will retry automatically.'))
  }
  function rowFor(item) {
    const button = document.createElement('button')
    button.className = 'summary-entry'
    button.dataset.id = item.id
    button.dataset.stamp = stamp(item)
    button.type = 'button'
    button.setAttribute('aria-haspopup', 'dialog')
    const label = textNode('span', modeLabels[item.summary_mode])
    label.className = 'entry-mode ' + item.summary_mode
    const content = document.createElement('span')
    content.className = 'entry-text'
    const preview = item.summary.updates?.at(-1)?.text || summarySections(item.summary)[0]?.[1][0] || 'No highlights in this batch.'
    content.append(textNode('strong', item.summary.topic_title || item.group_name), textNode('span', preview))
    if (item.summary.topic_title) content.append(textNode('small', item.group_name))
    const latest = item.summary.updates?.at(-1)
    const credit = (latest && localCredit(latest.provider,latest.model,latest.used_fallback,'Update')) ||
      localCredit(item.provider,item.model,item.summary.used_fallback,'Summary')
    if (credit) content.append(textNode('small',credit))
    const time = textNode('time', formatTime(item.ended_at))
    time.dateTime = item.ended_at
    button.append(label, content, time)
    button.onclick = () => openSummary(item.id, button)
    return button
  }
  async function loadPage(shelf, revision, append = false) {
    const list = $(shelf + '-list'), more = $(shelf + '-more')
    more.disabled = true
    const params = query(shelf)
    params.set('limit', pageSize + 1)
    if (append && cursor[shelf]) params.set('before_id', cursor[shelf])
    try {
      const {items,generation_errors} = await request(endpoint + '?' + params)
      if (revision !== generation) return
      if (shelf === 'unread' && !append) renderErrors(generation_errors)
      if (!append) {
        first[shelf] = stamp(items[0])
        list.replaceChildren()
      }
      for (const item of items.slice(0, pageSize)) {
        list.append(rowFor(item))
        cursor[shelf] = item.id
      }
      if (!list.childElementCount) empty(list, 'No ' + shelf + ' summaries here.')
      more.hidden = items.length <= pageSize
      more.textContent = 'Load more ' + shelf
    } catch {
      if (revision !== generation) return
      if (!append) empty(list, 'Could not load these summaries.')
      more.textContent = 'Retry'
      more.hidden = false
    } finally {
      if (revision === generation) more.disabled = false
    }
  }
  function loadShelves() {
    const revision = ++generation
    $('new-briefs').hidden = true
    renderErrors()
    return Promise.all(shelves.map(shelf => {
      first[shelf] = null
      cursor[shelf] = null
      $(shelf + '-more').hidden = true
      empty($(shelf + '-list'), 'Loading…')
      return loadPage(shelf, revision)
    }))
  }
  let groupRequest = 0
  async function refresh() {
    const ticket = ++groupRequest
    $('reader-status').textContent = ''
    try {
      const data = await request(endpoint + '/groups')
      if (ticket !== groupRequest) return
      groups = data.items
      if (!groups.some(g => g.qq_group_id === groupId)) groupId = ''
      $('scope-title').textContent = groups.find(g => g.qq_group_id === groupId)?.name || 'All groups'
      renderGroups()
    } catch {
      if (ticket !== groupRequest) return
      const retry = textNode('button', 'Retry group list')
      retry.onclick = refresh
      $('reader-status').replaceChildren('Could not load groups. ', retry)
    }
    await loadShelves()
  }

  function renderDetail(detail) {
    const content = $('reading-content'), chat = $('reading-chat')
    content.replaceChildren()
    const credit = localCredit(detail.provider,detail.model,detail.summary.used_fallback,'Summary')
    if (credit) content.append(textNode('small',credit))
    for (const [label, lines] of summarySections(detail.summary)) {
      if (label !== 'Overview') content.append(textNode('h4', label))
      for (const line of lines) {
        const paragraph = textNode('p', line)
        if (label === 'Resources' && /^https?:\/\/[^\s]+$/i.test(line)) {
          const link = textNode('a', line)
          link.href = line
          link.target = '_blank'
          link.rel = 'noopener noreferrer'
          paragraph.replaceChildren(link)
        }
        content.append(paragraph)
      }
    }
    if (detail.summary.technical_notes?.length) {
      const aside = document.createElement('aside')
      aside.className = 'technical-notes'
      aside.append(textNode('h4', 'Technical context'))
      for (const note of detail.summary.technical_notes) {
        aside.append(textNode('strong', note.term), textNode('p', note.explanation))
      }
      content.append(aside)
    }
    renderResearch(content, detail.summary.research_notes)
    for (const update of detail.summary.updates || []) {
      content.append(textNode('h4', 'Update · ' + formatTime(update.at)))
      const credit = localCredit(update.provider,update.model,update.used_fallback,'Update')
      if (credit) content.append(textNode('small',credit))
      content.append(textNode('p', update.text))
      renderResearch(content,update.research_notes)
    }
    if (!content.childElementCount) empty(content, 'No highlights in this batch.')
    chat.replaceChildren()
    let previousDay = ''
    for (const message of detail.messages) {
      const day = summaryDayKey(message.sent_at)
      if (day !== previousDay) {
        const stamp = textNode('li', formatSummaryDay(message.sent_at))
        stamp.className = 'chat-date'
        chat.append(stamp)
        previousDay = day
      }
      const line = document.createElement('li')
      line.id = 'source-message-' + message.id
      line.tabIndex = -1
      line.className = message.outgoing ? 'chat-line outgoing' : 'chat-line'
      const name = message.sender_name || message.sender_id
      const avatar = textNode('span', Array.from(name.trim())[0] || '·')
      const color = Array.from(message.sender_id).reduce((n, c) => (n * 31 + c.codePointAt(0)) % 6, 0)
      avatar.className = 'chat-avatar color-' + color
      avatar.setAttribute('aria-hidden', 'true')
      if (/^[1-9][0-9]{4,11}$/.test(message.sender_id)) {
        const photo = new Image(100,100)
        photo.alt = ''
        photo.loading = 'lazy'
        photo.decoding = 'async'
        photo.referrerPolicy = 'no-referrer'
        photo.onerror = () => photo.remove()
        photo.src = 'https://q1.qlogo.cn/g?b=qq&nk=' + message.sender_id + '&s=100'
        avatar.append(photo)
      }
      const body = document.createElement('div')
      const meta = document.createElement('div')
      meta.className = 'chat-meta'
      const time = textNode('time', new Date(message.sent_at).toLocaleTimeString([], {hour:'2-digit',minute:'2-digit'}))
      time.dateTime = message.sent_at
      meta.append(textNode('strong', name), time)
      body.append(meta)
      const imageOnly = message.image_count > 0 &&
        (!message.text?.trim() || message.text.trim().split(/\s+/).join('') === '[图片]'.repeat(message.image_count))
      if (!imageOnly) body.append(textNode('p', message.text || '[Unsupported message]'))
      for (let i = 0; i < (message.image_count || 0); i++) {
        const link = document.createElement('a')
        link.className = 'message-photo'
        link.href = endpoint + '/' + detail.id + '/messages/' + message.id + '/images/' + i
        link.target = '_blank'
        link.rel = 'noopener noreferrer'
        link.setAttribute('aria-label', 'Open original image ' + (i+1))
        const photo = new Image()
        photo.alt = 'Image from ' + name
        photo.loading = 'lazy'
        photo.decoding = 'async'
        photo.onerror = () => { link.textContent = 'Image unavailable · Open original ↗' }
        photo.src = link.href
        link.append(photo)
        body.append(link)
      }
      line.append(avatar, body)
      chat.append(line)
    }
    const kept = detail.messages.length
    $('source-note').textContent = kept === 0 ? 'The source messages are no longer available.' :
      kept < detail.message_count ? kept + ' of ' + detail.message_count + ' original messages are still available.' : ''
  }
  function selectPane(pane) {
    dialog.dataset.pane = pane
    for (const button of dialog.querySelectorAll('[data-pane]')) {
      button.setAttribute('aria-pressed', String(button.dataset.pane === pane))
    }
  }
  function updateNavigation() {
    const index = order?.indexOf(currentId) ?? -1
    $('reading-next').disabled = index <= 0
    $('reading-prev').disabled = index < 0 || index >= order.length - 1
  }
  function move(offset) {
    const index = order?.indexOf(currentId) ?? -1
    const id = index < 0 ? null : order[index + offset]
    if (id != null) openSummary(id)
  }
  $('reading-next').onclick = () => move(-1)
  $('reading-prev').onclick = () => move(1)
  async function openSummary(id, button) {
    const ticket = ++detailGeneration
    if (!dialog.open) order = null
    currentId = id
    updateNavigation()
    followup.show(null)
    $('reading-title').textContent = 'Loading…'
    $('reading-meta').textContent = ''
    $('reading-content').textContent = 'Loading…'
    $('reading-chat').replaceChildren()
    $('detail-status').textContent = $('source-note').textContent = ''
    if (!dialog.open) {
      selectPane('summary')
      const origin = button.getBoundingClientRect()
      dialog.showModal()
      if (!matchMedia('(prefers-reduced-motion: reduce)').matches) {
        const box = dialog.getBoundingClientRect()
        dialog.animate([
          {transformOrigin:'0 0', transform:'translate(' + (origin.left-box.left) + 'px,' + (origin.top-box.top) + 'px) scale(' + origin.width/box.width + ',' + origin.height/box.height + ')', opacity:0.35},
          {transformOrigin:'0 0', transform:'none', opacity:1}
        ], {duration:330, easing:'cubic-bezier(.2,.78,.2,1)'})
      }
    }
    for (const pane of dialog.querySelectorAll('.reader-scroll,.spread-chat')) pane.scrollTop = 0
    try {
      const params = new URLSearchParams({sources:'true'})
      if (!order) {
        params.set('navigation','true')
        if (groupId) params.set('group_id',groupId)
        if (mode) params.set('summary_mode',mode)
      }
      const detail = await request(endpoint + '/' + id + '?' + params)
      if (ticket !== detailGeneration || !dialog.open) return
      if (detail.reading_order) order = detail.reading_order
      updateNavigation()
      $('reading-title').textContent = detail.summary.topic_title || detail.group_name
      $('reading-meta').textContent = [detail.group_name, modeLabels[detail.summary.mode || detail.summary_mode || 'detailed'],
        formatTime(detail.ended_at), detail.message_count + ' messages'].join(' · ')
      renderDetail(detail)
      followup.show(detail)
      if (!detail.read_at) {
        const write = request(endpoint + '/' + id + '/read?expected_count=' + detail.message_count, {method:'PUT'})
        readWrites.push(write)
        try { await write }
        catch {
          if (ticket === detailGeneration) $('detail-status').textContent = 'Could not save your read status. Reopen to retry.'
        }
      }
    } catch {
      if (ticket !== detailGeneration || !dialog.open) return
      const retry = textNode('button', 'Retry')
      retry.onclick = () => openSummary(id, button)
      $('reading-content').replaceChildren('Could not load this summary. ', retry)
    }
  }
  $('reading-close').onclick = () => dialog.close()
  dialog.addEventListener('close', async () => {
    if (dialog.open) return
    ++detailGeneration
    followup.show(null)
    const lastId = currentId, writes = readWrites
    order = currentId = null
    readWrites = []
    updateNavigation()
    $('reading-chat').replaceChildren()
    $('reading-content').replaceChildren()
    const closed = detailGeneration
    if (writes.length) {
      await Promise.allSettled(writes)
      if (closed !== detailGeneration || $('view-summaries').hidden) return
      await loadShelves()
    }
    if (closed === detailGeneration && !$('view-summaries').hidden) {
      const row = document.querySelector('.summary-entry[data-id="' + lastId + '"]')
      const target = row?.closest('details')?.open ? row : (row?.closest('details') || $('unread-section')).querySelector('summary')
      target.focus({preventScroll:true})
    }
  })
  for (const button of dialog.querySelectorAll('[data-pane]')) button.onclick = () => selectPane(button.dataset.pane)
  for (const shelf of shelves) $(shelf + '-more').onclick = () => loadPage(shelf, generation, Boolean(cursor[shelf]))
  for (const button of document.querySelectorAll('[data-mode]')) {
    button.onclick = () => {
      mode = button.dataset.mode
      for (const other of document.querySelectorAll('[data-mode]')) other.setAttribute('aria-pressed', String(other === button))
      loadShelves()
    }
  }
  $('new-briefs').onclick = refresh
  setInterval(async () => {
    if (document.hidden || $('view-summaries').hidden || dialog.open || first.unread == null) return
    const revision = generation
    const params = query('unread')
    params.set('limit', '1')
    params.set('compact', 'true')
    try {
      const {items,generation_errors} = await request(endpoint + '?' + params)
      if (generation !== revision) return
      renderErrors(generation_errors)
      if (stamp(items[0]) !== first.unread) $('new-briefs').hidden = false
    } catch { /* Keep the open page readable while offline. */ }
  }, 60000)
  return {refresh, leave() {
    ++generation
    ++groupRequest
    if (dialog.open) dialog.close()
  }}
}
