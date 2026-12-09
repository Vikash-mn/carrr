(function () {
  API.request('/api/site-settings').then(settings => {
    const about = document.getElementById('about-content');
    if (about && settings.about_text) { about.replaceChildren(); const paragraph = document.createElement('p'); paragraph.className = 'about-copy'; paragraph.textContent = settings.about_text; about.append(paragraph); }
    const contact = document.getElementById('contact-content');
    if (contact) {
      contact.replaceChildren();
      const addContact = (title, value, href) => {
        if (!value) return;
        const card = document.createElement('article'); card.className = 'contact-card'; const label = document.createElement('span'); label.className = 'eyebrow eyebrow-dark'; label.textContent = title;
        const link = document.createElement('a'); link.href = href; link.textContent = value; if (href.startsWith('http')) { link.target = '_blank'; link.rel = 'noopener noreferrer'; }
        card.append(label, link); contact.append(card);
      };
      addContact('PHONE', settings.phone, `tel:${settings.phone.replace(/[^+\d]/g, '')}`);
      addContact('WHATSAPP', settings.whatsapp_phone, `https://wa.me/${settings.whatsapp_phone.replace(/\D/g, '')}`);
      addContact('EMAIL', settings.email, `mailto:${settings.email}`);
      if (settings.address) { const card = document.createElement('article'); card.className = 'contact-card'; const label = document.createElement('span'); label.className = 'eyebrow eyebrow-dark'; label.textContent = 'ADDRESS'; const value = document.createElement('p'); value.textContent = settings.address; card.append(label, value); if (settings.maps_url) { const map = document.createElement('a'); map.href = settings.maps_url; map.target = '_blank'; map.rel = 'noopener noreferrer'; map.textContent = 'Open map ↗'; card.append(map); } contact.append(card); }
      if (!contact.children.length) { const text = document.createElement('p'); text.className = 'muted-copy'; text.textContent = 'Contact details will appear here once configured.'; contact.append(text); }
    }
    const faq = document.getElementById('faq-content');
    if (faq) {
      faq.replaceChildren();
      (settings.faq_items || []).forEach(item => { const details = document.createElement('details'); details.className = 'faq-item'; const summary = document.createElement('summary'); summary.textContent = item.question; const answer = document.createElement('p'); answer.textContent = item.answer; details.append(summary, answer); faq.append(details); });
      if (!faq.children.length) { const text = document.createElement('p'); text.className = 'muted-copy'; text.textContent = 'Approved rental questions and answers will appear here once configured.'; faq.append(text); }
    }
  }).catch(() => {});
})();
