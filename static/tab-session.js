(() => {
  const key = 'spaces.tab';
  const match = location.pathname.match(/^\/_tab\/([a-f0-9]{32})(\/.*)$/);
  const route = match ? match[2] : location.pathname;
  const newId = () => Array.from(crypto.getRandomValues(new Uint8Array(16)),
    byte => byte.toString(16).padStart(2, '0')).join('');
  let id = sessionStorage.getItem(key);
  if (!/^[a-f0-9]{32}$/.test(id)) {
    id = newId();
    sessionStorage.setItem(key, id);
  }

  function navigate(tabId) {
    location.replace('/_tab/' + tabId + route + location.search + location.hash);
  }

  if (!match || match[1] !== id) {
    document.documentElement.hidden = true;
    navigate(id);
    return;
  }

  const prefix = '/_tab/' + id;
  window.tabUrl = value => {
    const url = new URL(value, location.href);
    if (url.origin !== location.origin || url.pathname.startsWith('/_tab/') ||
        url.pathname.startsWith('/static/')) return value;
    return prefix + url.pathname + url.search + url.hash;
  };

  // A duplicated tab may inherit sessionStorage. Only one live document owns each ID.
  function claim() {
    if (!navigator.locks) return;
    navigator.locks.request(key + ':' + id, {ifAvailable: true}, lock => {
      if (!lock) {
        const fresh = newId();
        sessionStorage.setItem(key, fresh);
        document.documentElement.hidden = true;
        navigate(fresh);
        return;
      }
      return new Promise(resolve => window.addEventListener('pagehide', resolve, {once: true}));
    });
  }
  claim();
  window.addEventListener('pageshow', event => {
    if (event.persisted) location.reload();
  });

  function scopeForm(form) {
    const action = form.getAttribute('action');
    if (action) form.setAttribute('action', window.tabUrl(action));
  }
  document.addEventListener('DOMContentLoaded', () => {
    for (const form of document.forms) scopeForm(form);
  });
  document.addEventListener('submit', event => scopeForm(event.target), true);
  document.addEventListener('click', event => {
    const link = event.target.closest('a[href]');
    if (!link || link.target === '_blank' || event.ctrlKey || event.metaKey || event.shiftKey) return;
    const href = link.getAttribute('href');
    if (href && !href.startsWith('#')) link.setAttribute('href', window.tabUrl(href));
  }, true);
})();
