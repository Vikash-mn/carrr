(function () {
  const form = document.getElementById('admin-login');
  if (!form) return;
  const adminPath = document.body.dataset.adminPath;
  const siteKey = document.body.dataset.turnstileSiteKey;
  const captcha = form.querySelector('.cf-turnstile');

  if (siteKey) {
    captcha.dataset.sitekey = siteKey;
    const script = document.createElement('script');
    script.src = 'https://challenges.cloudflare.com/turnstile/v0/api.js';
    script.async = true;
    script.defer = true;
    document.head.append(script);
  } else {
    captcha.hidden = true;
  }

  API.request('/api/admin/me').then(() => {
    location.replace(`${adminPath}/dashboard`);
  }).catch(() => { });

  form.addEventListener('submit', async event => {
    event.preventDefault();
    const error = document.getElementById('login-error');
    error.hidden = true;
    const button = form.querySelector('button[type="submit"]');
    button.disabled = true;
    const captchaField = form.querySelector('[name="cf-turnstile-response"]');
    try {
      await API.request('/api/admin/login', {
        method: 'POST',
        body: JSON.stringify({
          username: form.elements.username.value.trim(),
          password: form.elements.password.value,
          captcha_token: captchaField ? captchaField.value : null,
        }),
      });
      location.replace(`${adminPath}/dashboard`);
    } catch (issue) {
      error.textContent = issue.message;
      error.hidden = false;
      if (siteKey && window.turnstile) window.turnstile.reset();
      button.disabled = false;
    }
  });
})();
