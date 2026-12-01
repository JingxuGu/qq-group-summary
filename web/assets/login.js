const el = id => document.getElementById(id)
const fragment = new URLSearchParams(location.hash.slice(1))
const invite = fragment.get('invite')
const query = new URLSearchParams(location.search)
const next = fragment.get('next') || query.get('next')
const destination = ['summaries','messages','qq','account'].includes(next) ? next : 'summaries'
const register = location.pathname === '/register' || Boolean(invite)
const reset = !register && query.get('mode') === 'reset'
const newPassword = register || reset
if (invite) history.replaceState(null, '', '/register?next='+destination)

const heading = register ? 'Create an account' : reset ? 'Reset password' : 'Sign in'
document.title = heading+' · Folio'
el('heading').textContent = heading
el('submit').textContent = heading
el('to-register').href = '/register?next='+destination
el('to-login').href = '/login?next='+destination
el('to-reset').href = '/login?mode=reset&next='+destination
el('to-register').hidden = newPassword
el('to-reset').hidden = newPassword
el('to-login').hidden = !newPassword
el('code-field').hidden = el('code').disabled = !reset
el('code').required = reset
el('confirm-field').hidden = el('confirm').disabled = !newPassword
el('confirm').required = newPassword
if (newPassword) {
  el('password-label').textContent = 'New Folio password'
  el('password').minLength = 12
  el('password').autocomplete = 'new-password'
  el('auth-intro').textContent = reset
    ? 'Enter the recovery code saved from your Folio account settings and a new password of at least 12 characters.'
    : 'Choose a username with 3–32 letters, digits, dots, underscores or hyphens. Use at least 12 characters for your Folio password.'
}
el('confirm').oninput = el('password').oninput = () => el('confirm').setCustomValidity('')
el('login').onsubmit = async event => {
  event.preventDefault()
  if (newPassword && el('password').value !== el('confirm').value) {
    el('confirm').setCustomValidity('Passwords must match.')
    el('confirm').reportValidity()
    return
  }
  const button = el('submit')
  button.disabled = true
  try {
    const body = {username:el('username').value.trim(),password:el('password').value}
    if (invite) body.invite = invite
    if (reset) body.code = el('code').value.trim()
    const path = reset ? 'reset-password' : register ? 'register' : 'login'
    const response = await fetch('/account/'+path,{
      method:'POST',headers:{'Content-Type':'application/json','X-Folio-Request':'1'},body:JSON.stringify(body)})
    if (!response.ok) {
      const data = await response.json()
      throw new Error(typeof data.detail === 'string' ? data.detail : 'Check the fields and try again.')
    }
    location.replace(reset ? '/login?changed=1&next='+destination : '/ui#'+destination)
  } catch(error) {
    el('result').textContent = error.message
  } finally {
    button.disabled = false
  }
}
if (!newPassword && query.get('changed') === '1') el('result').textContent = 'Password reset. Sign in with your new password.'
