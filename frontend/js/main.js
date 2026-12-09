(function () {
  const byId = id => document.getElementById(id);
  const createCard = car => {
    const article = document.createElement('article');
    article.className = 'car-card';
    const imageLink = document.createElement('a');
    imageLink.className = 'car-image';
    imageLink.href = `/cars/${encodeURIComponent(car.public_id)}`;
    const imagePath = car.primary_image || (car.images && car.images[0] && car.images[0].image_path);
    if (imagePath) {
      const image = document.createElement('img');
      image.src = imagePath; image.alt = `${car.brand} ${car.model}`; image.loading = 'lazy';
      image.onerror = () => { image.remove(); imageLink.classList.add('no-photo'); };
      imageLink.append(image);
    } else imageLink.classList.add('no-photo');
    const imageTag = document.createElement('span'); imageTag.className = 'car-image-tag'; imageTag.textContent = car.vehicle_category || 'SELF DRIVE'; imageLink.append(imageTag);
    const body = document.createElement('div'); body.className = 'car-card-body';
    const title = document.createElement('div'); title.className = 'car-card-title';
    const nameBlock = document.createElement('div');
    const brand = document.createElement('span'); brand.className = 'car-brand'; brand.textContent = car.brand || '';
    const name = document.createElement('h3'); name.textContent = car.name || `${car.brand} ${car.model}`;
    nameBlock.append(brand, name);
    const price = document.createElement('div'); price.className = 'car-price'; price.innerHTML = `<strong>${API.escapeHTML(API.money(car.price_per_day))}</strong><small> / day</small>`;
    title.append(nameBlock, price);
    const specs = document.createElement('div'); specs.className = 'car-specs';
    [[car.transmission, 'TRANSMISSION'], [car.fuel_type, 'FUEL'], [car.seating_capacity ? `${car.seating_capacity} seats` : '', 'SEATS']].filter(pair => pair[0]).forEach(([value, label]) => {
      const item = document.createElement('span'); item.innerHTML = `<small>${API.escapeHTML(label)}</small>${API.escapeHTML(value)}`; specs.append(item);
    });
    const footer = document.createElement('div'); footer.className = 'car-card-footer';
    const availability = document.createElement('span'); availability.className = 'availability-label';
    if (car.available_for_dates === true) availability.innerHTML = '<i></i> Available for dates';
    else if (car.available_for_dates === false || car.is_available === false) { availability.innerHTML = '<i class="unavailable-dot"></i> Unavailable'; availability.classList.add('unavailable'); }
    else availability.textContent = 'Check dates';
    if (car.available_for_dates === false && (car.expected_return_at || car.next_available_at)) {
      const next = new Intl.DateTimeFormat('en-IN', { dateStyle: 'medium', timeStyle: 'short', timeZone: window.businessTimezone || 'Asia/Kolkata' }).format(new Date(car.next_available_at || car.expected_return_at));
      const nextTime = document.createElement('small'); nextTime.className = 'availability-next-time'; nextTime.textContent = `Expected available ${next}`; footer.append(nextTime);
    }
    const detailLink = document.createElement('a'); detailLink.className = 'arrow-link'; detailLink.href = imageLink.href; detailLink.setAttribute('aria-label', `View ${car.name} details`); detailLink.textContent = '↗';
    footer.append(availability, detailLink); body.append(title, specs, footer); article.append(imageLink, body); return article;
  };
  window.createCarCard = createCard;

  document.querySelectorAll('.menu-toggle').forEach(button => button.addEventListener('click', () => {
    const nav = button.parentElement.querySelector('.site-nav');
    const open = button.getAttribute('aria-expanded') !== 'true';
    button.setAttribute('aria-expanded', String(open)); nav.classList.toggle('nav-open', open);
  }));
  if (document.body.dataset.trackingPage !== 'true') {
    document.querySelectorAll('.site-nav').forEach(nav => {
      if (nav.querySelector('[data-track-booking-link]')) return;
      const link = document.createElement('a');
      link.href = '/track-booking.html'; link.textContent = 'Track booking'; link.dataset.trackBookingLink = 'true';
      const cta = nav.querySelector('.button');
      nav.insertBefore(link, cta || null);
    });
  }
  document.querySelectorAll('[data-year]').forEach(node => { node.textContent = new Date().getFullYear(); });

  window.businessTimezone = 'Asia/Kolkata';
  window.siteSettingsReady = API.request('/api/site-settings').then(settings => {
    window.businessTimezone = settings.business_timezone || 'Asia/Kolkata';
    const brand = settings.brand_name.trim() || 'SELF DRIVE';
    document.querySelectorAll('[data-brand]').forEach(node => { node.textContent = brand; });
    const homeForm = byId('home-search');
    if (homeForm) {
      const minimum = API.inputInTimezone(new Date(Date.now() + 60000).toISOString());
      homeForm.elements.pickup.min = minimum;
      homeForm.elements.return.min = homeForm.elements.pickup.value || minimum;
    }
    if (settings.verified_advantages && settings.verified_advantages.length) {
      const list = byId('verified-advantages');
      if (list) {
        list.hidden = false;
        settings.verified_advantages.forEach((value, index) => {
          const item = document.createElement('div'); item.className = 'verified-item';
          const number = document.createElement('span'); number.textContent = String(index + 1).padStart(2, '0');
          const text = document.createElement('p'); text.textContent = value; item.append(number, text); list.append(item);
        });
      }
    }
  }).catch(() => { window.businessTimezone = 'Asia/Kolkata'; });

  const homeSearch = byId('home-search');
  if (homeSearch) {
    const min = API.inputInTimezone(new Date(Date.now() + 60000).toISOString());
    const pickupInput = homeSearch.elements.pickup;
    const returnInput = homeSearch.elements.return;
    pickupInput.min = min; returnInput.min = min;
    pickupInput.addEventListener('change', () => { returnInput.min = pickupInput.value; if (returnInput.value <= pickupInput.value) returnInput.value = ''; });
    homeSearch.addEventListener('submit', event => {
      event.preventDefault();
      if (!homeSearch.reportValidity()) return;
      if (returnInput.value <= pickupInput.value) { returnInput.setCustomValidity('Return must be after pickup.'); returnInput.reportValidity(); return; }
      returnInput.setCustomValidity('');
      const params = new URLSearchParams({ pickup: pickupInput.value, return: returnInput.value, location: homeSearch.elements.location.value });
      window.location.href = `/cars.html?${params.toString()}`;
    });
  }

  const featured = byId('featured-cars');
  if (featured) API.request('/api/cars?sort=recommended&page_size=3').then(result => {
    featured.replaceChildren();
    const cars = result.items;
    if (!cars.length) {
      const empty = document.createElement('div'); empty.className = 'empty-state';
      empty.innerHTML = '<span class="empty-wheel">◉</span><h3>The fleet is being prepared.</h3><p>Vehicles will appear here when they are added by the rental team.</p><a class="text-link dark-link" href="/cars.html">Browse the fleet <span>↗</span></a>';
      featured.append(empty); return;
    }
    cars.slice(0, 3).forEach(car => featured.append(createCard(car)));
  }).catch(error => {
    featured.innerHTML = `<div class="error-state"><strong>Vehicles could not be loaded.</strong><span>${API.escapeHTML(error.message)}</span><button class="button button-dark" type="button">Try again</button></div>`;
    featured.querySelector('button').addEventListener('click', () => window.location.reload());
  });

  const categoryLinks = byId('category-links');
  if (categoryLinks) API.request('/api/cars?page_size=1').then(result => {
    const categories = result.filters.categories || [];
    if (!categories.length) return;
    byId('popular-categories').hidden = false;
    categories.forEach((category, index) => {
      const link = document.createElement('a'); link.className = 'category-tile'; link.href = `/cars.html?category=${encodeURIComponent(category)}`;
      const number = document.createElement('span'); number.className = 'category-index'; number.textContent = String(index + 1).padStart(2, '0');
      const name = document.createElement('strong'); name.textContent = category;
      const arrow = document.createElement('span'); arrow.className = 'category-arrow'; arrow.textContent = '↗';
      link.append(number, name, arrow); categoryLinks.append(link);
    });
  }).catch(() => {});
})();
