const personalWorkspace = document.documentElement.dataset.surface === 'account'
if (personalWorkspace) {
  const originalFetch = window.fetch.bind(window)
  window.fetch = async (input, options = {}) => {
    const headers = new Headers(options.headers)
    if (options.method && options.method !== 'GET') headers.set('X-Folio-Request', '1')
    const res = await originalFetch(input, {...options, headers})
    if (res.status === 401 && !location.pathname.startsWith('/login')) location.replace('/login?next='+encodeURIComponent(location.hash.slice(1)))
    return res
  }
}
async function accountRequest(path, options = {}) {
  const response = await fetch('/account/' + path, {...options,headers:{'Content-Type':'application/json'}})
  const data = await response.json()
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Check the form and try again.')
  return data
}
function showKeyEditor(editing) {
  const input = document.getElementById('model-key')
  const hasKey = Boolean(document.getElementById('model-key-preview').value)
  input.value = ''
  input.disabled = hasKey && !editing
  document.getElementById('new-key-label').hidden = input.disabled
  document.getElementById('saved-key-label').hidden = !hasKey
  const toggle = document.getElementById('replace-key')
  toggle.hidden = !hasKey
  toggle.textContent = editing ? 'Cancel replacement' : 'Replace key'
  if (editing) input.focus()
}

let savedProvider = null
function fillModel(data) {
  savedProvider = data.provider
  const byId = id => document.getElementById(id)
  byId('model-provider').value = data.provider
  byId('model-url').value = data.base_url
  byId('model-name').value = data.model
  byId('model-key-preview').value = data.key_preview || (data.key_saved ? '**********' : '')
  showKeyEditor(false)
  byId('custom-fields').hidden = data.provider !== 'custom'
}
let profileUsername = ''
function fillProfile(data) {
  profileUsername = data.username
  document.getElementById('account-name').textContent = data.display_name ? data.display_name + ' · @' + data.username : '@' + data.username
  document.getElementById('profile-username').value = data.username
  document.getElementById('display-name').value = data.display_name || ''
  document.getElementById('save-profile').disabled = false
  document.getElementById('rename-auth').hidden = true
  document.getElementById('rename-password').disabled = true
  document.getElementById('rename-password').value = ''
}
async function loadAccountSettings() {
  try {
    const data = await accountRequest('me')
    fillProfile(data)
    document.getElementById('recovery-status').textContent = data.has_recovery ? 'A recovery code is active.' : 'No recovery code saved yet.'
    document.getElementById('invite-panel').hidden = !data.owner
    document.getElementById('local-admin').hidden = !data.owner
    document.getElementById('local-status').textContent = data.local_configured ? 'New API token saved for Local Qwen.' : 'Enter the project’s New API token to enable Local Qwen for users.'
    fillModel(data.settings)
  } catch (error) { document.getElementById('model-result').textContent = error.message }
}
if (personalWorkspace) {
  const byId = id => document.getElementById(id)
  byId('replace-key').onclick = () => showKeyEditor(byId('model-key').disabled)
  byId('model-provider').onchange = e => {byId('custom-fields').hidden = e.target.value !== 'custom'}
  byId('model-form').onsubmit = async event => {
    event.preventDefault()
    try {
      const data = await accountRequest('model',{method:'PUT',body:JSON.stringify({
        provider:byId('model-provider').value, base_url:byId('model-url').value,
        model:byId('model-name').value, api_key:byId('model-key').disabled ? '' : byId('model-key').value
      })})
      fillModel(data)
      byId('model-result').textContent = 'Saved for your next summary.'
    } catch(error) {byId('model-result').textContent = error.message}
  }
  byId('model-test').onclick = async event => {
    const button = event.currentTarget
    button.disabled = true
    byId('model-result').textContent = 'Testing the saved model…'
    try {await accountRequest('test',{method:'POST'});byId('model-result').textContent = 'Model responded successfully.'}
    catch(error) {
      const note = savedProvider === 'custom' ? ' If this API fails during summary generation, Folio will try local Qwen.' :
        ' If the local service is busy with a research workload, try again later.'
      byId('model-result').textContent = error.message + note
    }
    finally{button.disabled = false}
  }
  byId('local-form').onsubmit = async e => {
    e.preventDefault()
    try {await accountRequest('local-credential',{method:'PUT',body:JSON.stringify({api_key:byId('local-key').value})})
      byId('local-key').value=''
      byId('local-status').textContent='New API token verified and saved for Local Qwen.'
    } catch(error){byId('local-status').textContent=error.message}
  }
  byId('new-invite').onclick = async () => {
    try {const {invite} = await accountRequest('invite',{method:'POST'})
      byId('invite-result').textContent = location.origin + '/login#invite=' + invite}
    catch(error){byId('invite-result').textContent = error.message}
  }
  byId('profile-username').oninput = () => {
    const same = byId('profile-username').value.trim().toLowerCase() === profileUsername
    byId('rename-auth').hidden = byId('rename-password').disabled = same
    byId('rename-password').required = !same
  }
  byId('profile-form').onsubmit = async event => {
    event.preventDefault()
    const save = byId('save-profile')
    save.disabled = true
    try {
      const profile = await accountRequest('profile',{method:'PUT',body:JSON.stringify({
        username:byId('profile-username').value,display_name:byId('display-name').value,current:byId('rename-password').value
      })})
      fillProfile(profile)
      byId('profile-result').textContent = 'Profile saved.'
    } catch(error) { byId('profile-result').textContent = error.message }
    finally { save.disabled = false }
  }
  byId('recovery-form').onsubmit = async event => {
    event.preventDefault()
    const button = byId('recovery-form').querySelector('button')
    button.disabled = true
    try {
      const data = await accountRequest('recovery-code',{method:'POST',body:JSON.stringify({current:byId('recovery-password').value})})
      byId('recovery-password').value = ''
      byId('recovery-code').value = data.code
      byId('recovery-output').hidden = false
      byId('recovery-status').textContent = 'Store this code in a safe place. It is shown only here.'
    } catch(error) { byId('recovery-status').textContent = error.message }
    finally { button.disabled = false }
  }
  byId('recovery-form').closest('details').addEventListener('toggle',event => {
    if (!event.target.open) {
      byId('recovery-form').reset()
      byId('recovery-output').hidden = true
    }
  })
  byId('password-form').onsubmit = async event => {
    event.preventDefault()
    if (byId('confirm-new-password').value !== byId('new-password').value) {
      byId('password-result').textContent = 'New passwords must match.'
      return
    }
    const button = byId('password-form').querySelector('button')
    button.disabled = true
    try {
      await accountRequest('password',{method:'PUT',body:JSON.stringify({
        current:byId('current-password').value,new:byId('new-password').value
      })})
      byId('password-form').reset()
      byId('password-result').textContent='Password changed. Other sessions have been signed out.'
    } catch(error){byId('password-result').textContent=error.message}
    finally {button.disabled = false}
  }
  byId('sign-out').onclick = async () => {
    try { await accountRequest('logout',{method:'POST'}); location.replace('/login') }
    catch(error) { byId('sign-out-status').textContent = error.message }
  }
}
