(function () {
  const request = async (path, options = {}) => {
    const headers = new Headers(options.headers || {});
    const isForm = options.body instanceof FormData;
    if (options.body && !isForm && !headers.has('Content-Type')) headers.set('Content-Type', 'application/json');
    let response;
    try {
      response = await fetch(path, { credentials: 'same-origin', ...options, headers });
    } catch (error) {
      if (error && error.name === 'AbortError') throw new Error('The request timed out. Please retry.');
      throw new Error('Could not reach the server. Check your connection and retry.');
    }
    if (response.status === 204) return null;
    const contentType = response.headers.get('content-type') || '';
    let raw;
    try { raw = await response.text(); }
    catch (_) { throw new Error('The server connection ended before the response was complete. Please retry.'); }
    let body = raw;
    if (raw && contentType.includes('application/json')) {
      try { body = JSON.parse(raw); }
      catch (_) { body = null; }
    }
    if (!response.ok) {
      const detail = typeof body === 'object' && body ? body.detail : null;
      const message = Array.isArray(detail)
        ? detail.map(item => item && item.msg).filter(Boolean).join(' · ')
        : typeof detail === 'string' ? detail : '';
      const fallback = {
        401: 'Your session is no longer valid. Sign in and try again.',
        403: 'You are not allowed to do that.',
        404: 'The requested item could not be found.',
        409: 'The request conflicts with current data. Refresh and try again.',
        422: 'Check the information and try again.',
        429: 'Too many requests. Please wait and try again.',
        503: 'The service is temporarily unavailable. Please retry shortly.',
      };
      const error = new Error(message || fallback[response.status] || `Request failed (${response.status}).`);
      error.status = response.status;
      throw error;
    }
    if (raw && contentType.includes('application/json') && body === null) throw new Error('The server returned an invalid response. Please retry.');
    return body;
  };

  const timezone = () => window.businessTimezone || 'Asia/Kolkata';
  const isoInTimezone = value => {
    if (!value) return '';
    const [datePart, timePart = '00:00'] = value.split('T');
    const [year, month, day] = datePart.split('-').map(Number);
    const [hour, minute] = timePart.split(':').map(Number);
    const desired = Date.UTC(year, month - 1, day, hour, minute);
    let guess = desired;
    const formatter = new Intl.DateTimeFormat('en-CA', { timeZone: timezone(), year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
    for (let i = 0; i < 4; i += 1) {
      const parts = Object.fromEntries(formatter.formatToParts(new Date(guess)).map(part => [part.type, part.value]));
      const shown = Date.UTC(Number(parts.year), Number(parts.month) - 1, Number(parts.day), Number(parts.hour), Number(parts.minute));
      guess += desired - shown;
    }
    return new Date(guess).toISOString();
  };
  const inputInTimezone = value => {
    if (!value) return '';
    const parts = Object.fromEntries(new Intl.DateTimeFormat('en-CA', { timeZone: timezone(), year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).formatToParts(new Date(value)).map(part => [part.type, part.value]));
    return `${parts.year}-${parts.month}-${parts.day}T${parts.hour}:${parts.minute}`;
  };
  const money = value => new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', maximumFractionDigits: 0 }).format(Number(value || 0));
  const escapeHTML = value => String(value ?? '').replace(/[&<>"']/g, char => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[char]));

  window.API = { request, isoInTimezone, inputInTimezone, money, escapeHTML };
})();
